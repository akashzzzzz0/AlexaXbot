"""Sequential Alexa chat providers with safe response parsing and fallback."""
import asyncio
import hashlib
import os
import re

import httpx

from bot.config import get_gemini_api_key, settings
from bot.services.ollama_ai import get_ollama_api_key, ollama_chat


# Provider failures are isolated to the current request. Every configured
# provider is retried on the next message; no cooldown state is kept.
_provider_events: list[str] = []
_provider_chain_logged = False
_provider_rotation_index = 0

# Cloudflare requests are distributed round-robin across distinct accounts.
# If the selected account fails, the remaining accounts are tried in that order.



def drain_provider_events() -> list[str]:
    events = list(_provider_events)
    _provider_events.clear()
    return events

def _cloudflare_account_id() -> str:
    return (getattr(settings, "CLOUDFLARE_ACCOUNT_ID", "") or os.getenv("CLOUDFLARE_ACCOUNT_ID", "")).strip()


def _cloudflare_api_token() -> str:
    return (getattr(settings, "CLOUDFLARE_API_TOKEN", "") or os.getenv("CLOUDFLARE_API_TOKEN", "")).strip()


_cloudflare_duplicate_account_logged = False


def _cloudflare_accounts() -> list[tuple[str, str]]:
    """Return one credential pair per distinct Cloudflare account ID."""
    candidates = [(_cloudflare_account_id(), _cloudflare_api_token())]
    second_id = (getattr(settings, "CLOUDFLARE_ACCOUNT_ID_2", "") or os.getenv("CLOUDFLARE_ACCOUNT_ID_2", "")).strip()
    second_token = (getattr(settings, "CLOUDFLARE_API_TOKEN_2", "") or os.getenv("CLOUDFLARE_API_TOKEN_2", "")).strip()
    candidates.append((second_id, second_token))
    third_id = (getattr(settings, "CLOUDFLARE_ACCOUNT_ID_3", "") or os.getenv("CLOUDFLARE_ACCOUNT_ID_3", "")).strip()
    third_token = (getattr(settings, "CLOUDFLARE_API_TOKEN_3", "") or os.getenv("CLOUDFLARE_API_TOKEN_3", "")).strip()
    candidates.append((third_id, third_token))
    fourth_id = (getattr(settings, "CLOUDFLARE_ACCOUNT_ID_4", "") or os.getenv("CLOUDFLARE_ACCOUNT_ID_4", "")).strip()
    fourth_token = (getattr(settings, "CLOUDFLARE_API_TOKEN_4", "") or os.getenv("CLOUDFLARE_API_TOKEN_4", "")).strip()
    candidates.append((fourth_id, fourth_token))
    accounts = []
    seen_account_ids = set()
    global _cloudflare_duplicate_account_logged
    for account_id, api_token in candidates:
        if not account_id or not api_token:
            continue
        # Cloudflare quotas belong to the account, not to an individual API token.
        # Different tokens for the same account must never be counted as separate
        # fallback providers or presented as independent daily allocations.
        account_key = account_id.casefold()
        if account_key in seen_account_ids:
            if not _cloudflare_duplicate_account_logged:
                print(
                    "Alexa Cloudflare configuration warning: duplicate account ID "
                    "detected; duplicate credential skipped because tokens for one account share one quota."
                )
                _cloudflare_duplicate_account_logged = True
            continue
        seen_account_ids.add(account_key)
        accounts.append((account_id, api_token))
    return accounts


def _cloudflare_account_fingerprint(account_id: str) -> str:
    """Return a non-reversible short label for safe account identity diagnostics."""
    return hashlib.sha256(account_id.casefold().encode("utf-8")).hexdigest()[:8]


async def _cloudflare_chat(messages, *, system="", temperature=0.7, max_tokens=500, json_mode=False, account_id=None, api_token=None, timeout_seconds=10.0) -> str:
    """Call Cloudflare Workers AI using the selected account-scoped REST API."""
    account_id = str(account_id or _cloudflare_account_id()).strip()
    api_token = str(api_token or _cloudflare_api_token()).strip()
    if not account_id or not api_token:
        raise RuntimeError("cloudflare_not_configured")

    chat_messages = []
    if system.strip():
        chat_messages.append({"role": "system", "content": system.strip()})
    for item in messages:
        role = str(item.get("role", "user"))
        if role == "model":
            role = "assistant"
        if role not in {"system", "user", "assistant"}:
            continue
        content = str(item.get("content", item.get("text", ""))).strip()
        if content:
            chat_messages.append({"role": role, "content": content})
    if not chat_messages:
        raise ValueError("empty_prompt")

    model = (
        getattr(settings, "CLOUDFLARE_AI_MODEL", "")
        or os.getenv("CLOUDFLARE_AI_MODEL", "")
        or "@cf/zai-org/glm-4.7-flash"
    ).strip()
    # Use Cloudflare's OpenAI-compatible chat endpoint. Its response follows
    # the standard choices[].message.content shape used by the other adapters.
    payload = {
        "model": model,
        "messages": chat_messages,
        "temperature": temperature,
        "frequency_penalty": 0.15,
        "max_tokens": max_tokens,
        "stream": False,
        # GLM-4.7-Flash enables thinking by default. Disable it for chat
        # completions so the public assistant content is returned in content.
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    endpoint = (
        "https://api.cloudflare.com/client/v4/accounts/"
        + account_id
        + "/ai/v1/chat/completions"
    )
    # Account 1 gets a longer read window to tolerate occasional slow inference.
    # Account 2 keeps the standard timeout so it remains an independent fallback.
    timeout = httpx.Timeout(float(timeout_seconds), connect=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            endpoint,
            json=payload,
            headers={
                "Authorization": "Bearer " + api_token,
                "Content-Type": "application/json",
            },
        )
        if response.status_code >= 400:
            try:
                data = response.json()
                detail = data.get("errors") or data.get("error") or response.text[:300]
            except (ValueError, AttributeError):
                detail = response.text[:300]
            raise httpx.HTTPStatusError(
                "Cloudflare Workers AI HTTP "
                + str(response.status_code)
                + ": "
                + str(detail)[:220],
                request=response.request,
                response=response,
            )
        data = response.json()

    # Accept both the OpenAI-compatible response and the legacy Workers AI
    # envelope, including text-block content returned as an array.
    result = data.get("result") if isinstance(data.get("result"), dict) else data
    choices = result.get("choices") or []
    message = (choices[0].get("message") or {}) if choices else {}
    # Never expose reasoning_content: it is internal model reasoning, not a user reply.
    # Only accept the public assistant message content (or legacy text completion).
    content = (
        message.get("content")
        or (choices[0].get("text") if choices else "")
    )
    if isinstance(content, list):
        content = "".join(
            str(part.get("text", ""))
            for part in content
            if isinstance(part, dict) and part.get("type", "text") == "text"
        )
    answer = str(
        content
        or result.get("response")
        or result.get("output_text")
        or data.get("response")
        or ""
    ).strip()
    if not answer:
        # Log only response structure, never prompts, tokens, or raw body.
        result_keys = sorted(result.keys()) if isinstance(result, dict) else []
        choice_keys = sorted(choices[0].keys()) if choices and isinstance(choices[0], dict) else []
        raise RuntimeError(
            "cloudflare_empty_response:"
            + "top_keys=" + ",".join(sorted(data.keys()))
            + ";result_keys=" + ",".join(result_keys)
            + ";choice_keys=" + ",".join(choice_keys)
        )
    return answer


def _gemini_api_key() -> str:
    return get_gemini_api_key()


def _gemini_api_keys() -> list[str]:
    """Return configured Gemini API keys in stable order, without duplicates."""
    candidates = [
        getattr(settings, "GEMINI_API_KEYS", ""),
        os.getenv("GEMINI_API_KEYS", ""),
        getattr(settings, "GEMINI_API_KEY", ""),
        os.getenv("GEMINI_API_KEY", ""),
        getattr(settings, "GEMINI_API_KEY_1", ""),
        os.getenv("GEMINI_API_KEY_1", ""),
        getattr(settings, "GEMINI_API_KEY_2", ""),
        os.getenv("GEMINI_API_KEY_2", ""),
        getattr(settings, "GEMINI_API_KEY_3", ""),
        os.getenv("GEMINI_API_KEY_3", ""),
        getattr(settings, "GEMINI_API_KEY_4", ""),
        os.getenv("GEMINI_API_KEY_4", ""),
        getattr(settings, "GEMINI_API_KEY_5", ""),
        os.getenv("GEMINI_API_KEY_5", ""),
        getattr(settings, "GEMINI_API_KEY_6", ""),
        os.getenv("GEMINI_API_KEY_6", ""),
        getattr(settings, "GEMINI_API_KEY_7", ""),
        os.getenv("GEMINI_API_KEY_7", ""),
        getattr(settings, "GEMINI_API_KEY_8", ""),
        os.getenv("GEMINI_API_KEY_8", ""),
        get_gemini_api_key(),
    ]
    keys = []
    seen = set()
    for candidate in candidates:
        for raw_key in str(candidate or "").split(","):
            key = raw_key.strip()
            if key and key not in seen:
                seen.add(key)
                keys.append(key)
    return keys


def _gemini_api_key() -> str:
    keys = _gemini_api_keys()
    return keys[0] if keys else ""


_gemini_rotation_index = 0


async def _gemini_chat(messages, *, system="", temperature=0.7, max_tokens=500, json_mode=False) -> str:
    keys = _gemini_api_keys()
    if not keys:
        raise RuntimeError("gemini_not_configured")

    global _gemini_rotation_index
    offset = _gemini_rotation_index % len(keys)
    _gemini_rotation_index += 1
    ordered_keys = keys[offset:] + keys[:offset]
    contents = []
    for item in messages:
        role = str(item.get("role", "user"))
        if role == "assistant":
            role = "model"
        if role not in {"user", "model"}:
            continue
        content = str(item.get("content", item.get("text", ""))).strip()
        if content:
            contents.append({"role": role, "parts": [{"text": content}]})
    if not contents and system.strip():
        contents.append({"role": "user", "parts": [{"text": system.strip()}]})
    if not contents:
        raise ValueError("empty_prompt")

    model = (getattr(settings, "GEMINI_MODEL", "") or os.getenv("GEMINI_MODEL", "") or "gemini-3.8-flash").strip()
    model = model.removeprefix("models/")
    payload = {
        "contents": contents,
        "generationConfig": {
            "temperature": temperature,
            "frequencyPenalty": 0.15,
            "maxOutputTokens": max_tokens,
        },
        "safetySettings": [
            {"category": category, "threshold": "BLOCK_ONLY_HIGH"}
            for category in (
                "HARM_CATEGORY_HARASSMENT",
                "HARM_CATEGORY_HATE_SPEECH",
                "HARM_CATEGORY_SEXUALLY_EXPLICIT",
                "HARM_CATEGORY_DANGEROUS_CONTENT",
            )
        ],
    }
    if system.strip():
        payload["systemInstruction"] = {"parts": [{"text": system.strip()}]}
    if json_mode:
        payload["generationConfig"]["responseMimeType"] = "application/json"
    timeout = httpx.Timeout(11.5, connect=5.0)
    url = "https://generativelanguage.googleapis.com/v1beta/models/" + model + ":generateContent"
    failures = []
    for api_key in ordered_keys:
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    url,
                    json=payload,
                    headers={"x-goog-api-key": api_key},
                )
                if response.status_code >= 400:
                    try:
                        detail = response.json().get("error", {}).get("message", response.text[:300])
                    except (ValueError, AttributeError):
                        detail = response.text[:300]
                    raise httpx.HTTPStatusError(
                        "Gemini HTTP " + str(response.status_code) + ": " + str(detail)[:220],
                        request=response.request,
                        response=response,
                    )
                data = response.json()
            candidates = data.get("candidates") or []
            parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
            answer = "".join(str(part.get("text", "")) for part in parts if isinstance(part, dict)).strip()
            if not answer:
                raise RuntimeError("gemini_empty_response")
            return answer
        except Exception as exc:
            failures.append(exc)
    # Preserve the last provider error so the existing outer provider chain
    # records the failure and proceeds to Groq/OpenAI/reserve providers.
    raise failures[-1]


def _groq_api_keys() -> list[str]:
    """Return configured Groq keys in priority order, without duplicates."""
    candidates = (
        getattr(settings, "GROQ_API_KEY", ""),
        os.getenv("GROQ_API_KEY", ""),
        getattr(settings, "GROQ_API_KEY_1", ""),
        os.getenv("GROQ_API_KEY_1", ""),
        getattr(settings, "GROQ_API_KEY_2", ""),
        os.getenv("GROQ_API_KEY_2", ""),
        getattr(settings, "GROQ_API_KEY_3", ""),
        os.getenv("GROQ_API_KEY_3", ""),
        getattr(settings, "GROQ_API_KEY_4", ""),
        os.getenv("GROQ_API_KEY_4", ""),
    )
    keys = []
    seen = set()
    for candidate in candidates:
        key = str(candidate or "").strip()
        if key and key not in seen:
            seen.add(key)
            keys.append(key)
    return keys


def _groq_api_key() -> str:
    """Backward-compatible accessor for the first configured Groq key."""
    keys = _groq_api_keys()
    return keys[0] if keys else ""


# Keep Groq's retry payload comfortably below the observed 8,000 TPM ceiling.
# This is applied only after Groq explicitly rejects a request with HTTP 413.
_GROQ_RETRY_INPUT_BUDGET_BYTES = 18_000


def _groq_compact_chat_messages(chat_messages, *, max_input_bytes=_GROQ_RETRY_INPUT_BUDGET_BYTES):
    """Keep the system prompt and newest user turn; drop oldest context on retry."""
    def size(items):
        return sum(len(str(item.get("content", "")).encode("utf-8")) for item in items)

    if size(chat_messages) <= max_input_bytes:
        return list(chat_messages)

    system_messages = [item for item in chat_messages if item.get("role") == "system"]
    conversation = [item for item in chat_messages if item.get("role") != "system"]
    if not conversation:
        return list(chat_messages)

    kept = []
    remaining = max(0, max_input_bytes - size(system_messages))
    newest = dict(conversation[-1])
    newest_content = str(newest.get("content", ""))
    newest_bytes = newest_content.encode("utf-8")
    if len(newest_bytes) > remaining:
        # Preserve the end of the newest turn, where the user's actual request
        # appears after any contextual notes assembled by the chat handler.
        newest_content = newest_bytes[-remaining:].decode("utf-8", errors="ignore") if remaining else ""
        newest["content"] = newest_content
    kept.append(newest)
    remaining = max(0, remaining - len(newest_content.encode("utf-8")))

    # Retain as much recent dialogue as fits, without changing the saved memory.
    for item in reversed(conversation[:-1]):
        item_size = len(str(item.get("content", "")).encode("utf-8"))
        if item_size <= remaining:
            kept.append(item)
            remaining -= item_size

    return system_messages + list(reversed(kept))


async def _groq_chat(
    messages, *, system="", temperature=0.7, max_tokens=500, json_mode=False,
    api_key=None,
) -> str:
    api_key = str(api_key or "").strip()
    if not api_key:
        raise RuntimeError("groq_not_configured")

    chat_messages = []
    if system.strip():
        chat_messages.append({"role": "system", "content": system.strip()})
    for item in messages:
        role = str(item.get("role", "user"))
        if role == "model":
            role = "assistant"
        if role not in {"system", "user", "assistant"}:
            continue
        content = str(item.get("content", item.get("text", ""))).strip()
        if content:
            chat_messages.append({"role": role, "content": content})
    if not chat_messages:
        raise ValueError("empty_prompt")

    model = (
        getattr(settings, "GROQ_MODEL", "")
        or os.getenv("GROQ_MODEL", "")
        or "openai/gpt-oss-20b"
    ).strip()
    payload = {
        "model": model,
        "messages": chat_messages,
        "temperature": temperature,
        "frequency_penalty": 0.15,
        "max_completion_tokens": max_tokens,
        "reasoning_effort": "low",
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    timeout = httpx.Timeout(14.0, connect=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        response = await client.post(
            "https://api.groq.com/openai/v1/chat/completions",
            json=payload,
            headers=headers,
        )
        if response.status_code == 413:
            # Groq can reject a request that exceeds the model's per-minute
            # token ceiling. Retry once with a smaller Groq-only context window;
            # persisted conversation memory and every other provider stay intact.
            compacted_messages = _groq_compact_chat_messages(chat_messages)
            if compacted_messages != chat_messages:
                retry_payload = dict(payload)
                retry_payload["messages"] = compacted_messages
                response = await client.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    json=retry_payload,
                    headers=headers,
                )
        if response.status_code >= 400:
            try:
                detail = response.json().get("error", {}).get("message", response.text[:300])
            except (ValueError, AttributeError):
                detail = response.text[:300]
            raise httpx.HTTPStatusError(
                f"Groq chat HTTP {response.status_code}: {detail}",
                request=response.request,
                response=response,
            )
        data = response.json()

    choices = data.get("choices") or []
    answer = str((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
    if not answer:
        raise RuntimeError("groq_empty_response")
    return answer



def _xai_api_key() -> str:
    return (
        getattr(settings, "XAI_API_KEY", "")
        or os.getenv("XAI_API_KEY", "")
        or getattr(settings, "GROK_API_KEY", "")
        or os.getenv("GROK_API_KEY", "")
    ).strip()


async def _xai_chat(messages, *, system="", temperature=0.7, max_tokens=500, json_mode=False) -> str:
    api_key = _xai_api_key()
    if not api_key:
        raise RuntimeError("grok_not_configured")
    chat_messages = []
    if system.strip():
        chat_messages.append({"role": "system", "content": system.strip()})
    for item in messages:
        role = str(item.get("role", "user"))
        if role == "model":
            role = "assistant"
        if role not in {"system", "user", "assistant"}:
            continue
        content = str(item.get("content", item.get("text", ""))).strip()
        if content:
            chat_messages.append({"role": role, "content": content})
    if not chat_messages:
        raise ValueError("empty_prompt")
    model = (getattr(settings, "GROK_MODEL", "") or os.getenv("GROK_MODEL", "") or "grok-3-mini").strip()
    # The free-model router may select reasoning models. A 500-token cap can
    # be consumed entirely by hidden reasoning, leaving message.content empty.
    # Keep reasoning light and reserve a useful public-answer budget.
    payload = {
        "model": model,
        "messages": chat_messages,
        "temperature": temperature,
        "max_tokens": max(int(max_tokens), 1200),
        "reasoning_effort": "low",
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    timeout = httpx.Timeout(10.5, connect=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            "https://api.x.ai/v1/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        )
        if response.status_code >= 400:
            try:
                detail = response.json().get("error", {}).get("message", response.text[:300])
            except (ValueError, AttributeError):
                detail = response.text[:300]
            raise httpx.HTTPStatusError(
                f"Grok chat HTTP {response.status_code}: {detail}",
                request=response.request,
                response=response,
            )
        data = response.json()
    choices = data.get("choices") or []
    answer = str((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
    if not answer:
        raise RuntimeError("grok_empty_response")
    return answer


def _openai_api_key() -> str:
    return (
        getattr(settings, "OPENAI_API_KEY", "")
        or os.getenv("OPENAI_API_KEY", "")
    ).strip()


async def _openai_chat(
    messages, *, system="", temperature=0.7, max_tokens=500, json_mode=False
) -> str:
    api_key = _openai_api_key()
    if not api_key:
        raise RuntimeError("openai_not_configured")

    chat_messages = []
    if system.strip():
        chat_messages.append({"role": "system", "content": system.strip()})
    for item in messages:
        role = str(item.get("role", "user"))
        if role == "model":
            role = "assistant"
        if role not in {"system", "user", "assistant"}:
            continue
        content = str(item.get("content", item.get("text", ""))).strip()
        if content:
            chat_messages.append({"role": role, "content": content})
    if not chat_messages:
        raise ValueError("empty_prompt")

    payload = {
        "model": (getattr(settings, "OPENAI_MODEL", "") or os.getenv("OPENAI_MODEL", "") or "gpt-4.1-mini").strip(),
        "messages": chat_messages,
        "temperature": temperature,
        "frequency_penalty": 0.15,
        "max_tokens": max_tokens,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    timeout = httpx.Timeout(11.0, connect=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            "https://api.openai.com/v1/chat/completions",
            json=payload,
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
        )
        if response.status_code >= 400:
            try:
                detail = response.json().get("error", {}).get("message", response.text[:300])
            except (ValueError, AttributeError):
                detail = response.text[:300]
            raise httpx.HTTPStatusError(
                f"OpenAI chat HTTP {response.status_code}: {detail}",
                request=response.request,
                response=response,
            )
        data = response.json()

    choices = data.get("choices") or []
    answer = str((choices[0].get("message") or {}).get("content") or "").strip() if choices else ""
    if not answer:
        raise RuntimeError("openai_empty_response")
    return answer



def _openrouter_api_key() -> str:
    return (
        getattr(settings, "OPENROUTER_API_KEY", "")
        or os.getenv("OPENROUTER_API_KEY", "")
    ).strip()


def _chat_completion_answer(data, provider_name):
    """Extract user-facing text and surface OpenRouter's embedded 200-status errors."""
    choices = data.get("choices") or []
    top_error = data.get("error")
    if isinstance(top_error, dict):
        code = str(top_error.get("code") or "unknown")[:32]
        error_type = str((top_error.get("metadata") or {}).get("error_type") or "unknown")[:64]
        raise RuntimeError(f"{provider_name}_api_error:code={code};type={error_type}")
    for choice in choices:
        if not isinstance(choice, dict):
            continue
        choice_error = choice.get("error")
        if isinstance(choice_error, dict):
            code = str(choice_error.get("code") or "unknown")[:32]
            error_type = str((choice_error.get("metadata") or {}).get("error_type") or "unknown")[:64]
            raise RuntimeError(f"{provider_name}_api_error:code={code};type={error_type}")
        message = choice.get("message") or {}
        if not isinstance(message, dict):
            message = {}
        content = message.get("content")
        if isinstance(content, list):
            answer = "".join(
                str(part.get("text", part.get("content", "")))
                for part in content
                if isinstance(part, dict) and part.get("type", "text") in {"text", "output_text"}
            ).strip()
        else:
            answer = str(content or "").strip()
        answer = answer or str(choice.get("text") or "").strip()
        answer = answer or str(message.get("refusal") or "").strip()
        if answer:
            return answer
    for key in ("output_text", "response"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    first_choice = choices[0] if choices and isinstance(choices[0], dict) else {}
    first_message = first_choice.get("message") or {}
    if not isinstance(first_message, dict):
        first_message = {}
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    completion_details = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
    # Structural diagnostics only; never log prompts, credentials, reasoning text, or raw bodies.
    details = (
        "top_keys=" + ",".join(sorted(str(key) for key in data.keys()))
        + ";choice_count=" + str(len(choices))
        + ";choice_keys=" + ",".join(sorted(str(key) for key in first_choice.keys()))
        + ";message_keys=" + ",".join(sorted(str(key) for key in first_message.keys()))
        + ";finish_reason=" + str(first_choice.get("finish_reason") or "none")[:40]
        + ";native_finish_reason=" + str(first_choice.get("native_finish_reason") or "none")[:40]
        + ";model=" + str(data.get("model") or "unknown")[:80]
        + ";provider=" + str(data.get("provider") or "unknown")[:80]
        + ";completion_tokens=" + str(usage.get("completion_tokens", "unknown"))[:16]
        + ";reasoning_tokens=" + str(completion_details.get("reasoning_tokens", "unknown"))[:16]
    )
    raise RuntimeError(provider_name + "_empty_response:" + details)


async def _openrouter_chat(messages, *, system="", temperature=0.7, max_tokens=500, json_mode=False) -> str:
    api_key = _openrouter_api_key()
    if not api_key:
        raise RuntimeError("openrouter_not_configured")
    chat_messages = []
    if system.strip():
        chat_messages.append({"role": "system", "content": system.strip()})
    for item in messages:
        role = str(item.get("role", "user"))
        if role == "model":
            role = "assistant"
        if role not in {"system", "user", "assistant"}:
            continue
        content = str(item.get("content", item.get("text", ""))).strip()
        if content:
            chat_messages.append({"role": role, "content": content})
    if not chat_messages:
        raise ValueError("empty_prompt")
    model = (
        getattr(settings, "OPENROUTER_MODEL", "")
        or os.getenv("OPENROUTER_MODEL", "")
        or "openrouter/auto"
    ).strip()
    payload = {"model": model, "messages": chat_messages, "temperature": temperature, "frequency_penalty": 0.15, "max_tokens": max_tokens, "reasoning": {"effort": "low"}}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    site_url = (os.getenv("OPENROUTER_SITE_URL", "") or "").strip()
    app_name = (os.getenv("OPENROUTER_APP_NAME", "") or "Alexa Telegram Bot").strip()
    if site_url:
        headers["HTTP-Referer"] = site_url
    if app_name:
        headers["X-Title"] = app_name
    timeout = httpx.Timeout(18.0, connect=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post("https://openrouter.ai/api/v1/chat/completions", json=payload, headers=headers)
        if response.status_code >= 400:
            try:
                detail = response.json().get("error", {}).get("message", response.text[:300])
            except (ValueError, AttributeError):
                detail = response.text[:300]
            raise httpx.HTTPStatusError(
                f"OpenRouter HTTP {response.status_code}: {detail}",
                request=response.request,
                response=response,
            )
        data = response.json()
    return _chat_completion_answer(data, "openrouter")



def _env(name: str, default: str = "") -> str:
    return (getattr(settings, name, "") or os.getenv(name, "") or default).strip()


async def _openai_compatible_chat(
    provider_name, base_url, api_key, model, messages, *,
    system="", temperature=0.7, max_tokens=500, json_mode=False,
    extra_headers=None, timeout_seconds=9.0,
):
    """Shared OpenAI-compatible chat adapter for additional providers."""
    if not api_key:
        raise RuntimeError(provider_name + "_not_configured")
    chat_messages = []
    if system.strip():
        chat_messages.append({"role": "system", "content": system.strip()})
    for item in messages:
        role = str(item.get("role", "user"))
        if role == "model":
            role = "assistant"
        if role not in {"system", "user", "assistant"}:
            continue
        value = str(item.get("content", item.get("text", ""))).strip()
        if value:
            chat_messages.append({"role": role, "content": value})
    if not chat_messages:
        raise ValueError("empty_prompt")
    payload = {"model": model, "messages": chat_messages, "temperature": temperature, "frequency_penalty": 0.15, "max_tokens": max_tokens}
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    headers = {"Authorization": "Bearer " + api_key, "Content-Type": "application/json"}
    if extra_headers:
        headers.update(extra_headers)
    url = base_url.rstrip("/") + "/chat/completions"
    timeout = httpx.Timeout(timeout_seconds, connect=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(url, json=payload, headers=headers)
        if response.status_code >= 400:
            raise httpx.HTTPStatusError(
                provider_name + " HTTP " + str(response.status_code) + ": " + response.text[:220],
                request=response.request, response=response,
            )
        data = response.json()
    return _chat_completion_answer(data, provider_name)


async def _together_chat(messages, **kwargs):
    return await _openai_compatible_chat(
        "together", _env("TOGETHER_BASE_URL", "https://api.together.xyz/v1"),
        _env("TOGETHER_API_KEY"), _env("TOGETHER_MODEL", "meta-llama/Llama-3.3-70B-Instruct-Turbo"),
        messages, **kwargs,
    )


async def _huggingface_chat(messages, **kwargs):
    return await _openai_compatible_chat(
        "huggingface", _env("HF_BASE_URL", "https://router.huggingface.co/v1"),
        _env("HF_TOKEN"), _env("HF_MODEL", "Qwen/Qwen2.5-72B-Instruct"),
        messages, **kwargs,
    )


async def _sambanova_chat(messages, **kwargs):
    return await _openai_compatible_chat(
        "sambanova", _env("SAMBANOVA_BASE_URL", "https://api.sambanova.ai/v1"),
        _env("SAMBANOVA_API_KEY"), _env("SAMBANOVA_MODEL", "GLM-5.3"),
        messages, **kwargs,
    )


async def _zai_chat(messages, **kwargs):
    return await _openai_compatible_chat(
        "zai", _env("ZAI_BASE_URL", "https://api.z.ai/api/paas/v4"),
        _env("ZAI_API_KEY"), _env("ZAI_MODEL", "glm-4.7-flash"),
        messages, **kwargs,
    )


async def _fireworks_chat(messages, **kwargs):
    return await _openai_compatible_chat(
        "fireworks", _env("FIREWORKS_BASE_URL", "https://api.fireworks.ai/inference/v1"),
        _env("FIREWORKS_API_KEY"), _env("FIREWORKS_MODEL", "accounts/fireworks/models/llama-v3p3-70b-instruct"),
        messages, **kwargs,
    )


async def _deepseek_chat(messages, **kwargs):
    return await _openai_compatible_chat(
        "deepseek", _env("DEEPSEEK_BASE_URL", "https://api.deepseek.com"),
        _env("DEEPSEEK_API_KEY"), _env("DEEPSEEK_MODEL", "deepseek-chat"),
        messages, **kwargs,
    )


async def _perplexity_chat(messages, **kwargs):
    return await _openai_compatible_chat(
        "perplexity", _env("PERPLEXITY_BASE_URL", "https://api.perplexity.ai"),
        _env("PERPLEXITY_API_KEY"), _env("PERPLEXITY_MODEL", "sonar"),
        messages, **kwargs,
    )


async def _cohere_chat(messages, *, system="", temperature=0.7, max_tokens=500, json_mode=False):
    api_key = _env("COHERE_API_KEY")
    if not api_key:
        raise RuntimeError("cohere_not_configured")
    chat_messages = []
    for item in messages:
        role = str(item.get("role", "user"))
        role = {"assistant": "assistant", "model": "assistant", "user": "user"}.get(role)
        value = str(item.get("content", item.get("text", ""))).strip()
        if role and value:
            chat_messages.append({"role": role, "content": value})
    payload = {
        "model": _env("COHERE_MODEL", "command-a-03-2025"),
        "messages": chat_messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if system.strip():
        payload["preamble"] = system.strip()
    timeout = httpx.Timeout(9.0, connect=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            _env("COHERE_BASE_URL", "https://api.cohere.com/v2").rstrip("/") + "/chat",
            json=payload,
            headers={"Authorization": "Bearer " + api_key, "Content-Type": "application/json"},
        )
        if response.status_code >= 400:
            raise httpx.HTTPStatusError("Cohere HTTP " + str(response.status_code) + ": " + response.text[:220], request=response.request, response=response)
        data = response.json()
    answer = "".join(
        str(item.get("text", "")) for item in (data.get("message") or {}).get("content", [])
        if isinstance(item, dict) and item.get("type") == "text"
    ).strip()
    if not answer:
        raise RuntimeError("cohere_empty_response")
    return answer


def _safe_provider_error(name: str, exc: Exception) -> str:
    """Keep HTTP diagnostics useful without logging credentials or request URLs."""
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    # asyncio.TimeoutError often has an empty string; keep logging safe.
    detail_lines = str(exc).splitlines()
    detail = (detail_lines[0] if detail_lines else type(exc).__name__)[:220]
    detail = re.sub(r"(?i)(api[_-]?key|authorization|bearer)" + chr(92) + "s*[:=]" + chr(92) + "s*[^ ,;]+", "[REDACTED]", detail)
    detail = re.sub(r"AIza[0-9A-Za-z_-]{20,}", "[REDACTED]", detail)
    detail = re.sub(r"(?i)https?://\S+", "[URL]", detail)
    if status == 429:
        # Fail over immediately. Do not sleep or keep a cooldown; the provider
        # is eligible again on the next message. Log only its retry hint.
        retry_after = ""
        if response is not None:
            retry_after = str(response.headers.get("Retry-After", "")).strip()
        retry_after = re.sub(r"[^0-9A-Za-z:,+\-]", "", retry_after)[:40]
        detail += ";rate_limit=429;retry_after=" + (retry_after or "unspecified")
    if status is not None:
        return f"{name}:HTTP_{status}:{detail}"
    return f"{name}:{type(exc).__name__}:{detail}"

class AIProvidersUnavailable(RuntimeError):
    """All configured chat providers are unavailable or waiting for quota reset."""


def _provider_attempt_timeout(provider_name: str) -> float:
    """Outer timeout aligned with adapter HTTP limits and every key in a family."""
    if provider_name == "cloudflare" or provider_name.startswith("cloudflare_account_"):
        # Cloudflare adapter: 15s read + 5s connect, plus outer scheduling margin.
        return 22.0
    if provider_name == "gemini":
        # Gemini tries configured keys sequentially inside one adapter call.
        # Give each key its own full HTTP window instead of cutting the chain
        # off after the first key when earlier keys time out.
        return 19.0 * max(1, len(_gemini_api_keys()))
    if provider_name.startswith("groq_key_"):
        return 21.0  # 14s read + 5s connect + margin
    if provider_name == "openai":
        return 18.0  # 11s read + 5s connect + margin
    if provider_name == "ollama":
        return 72.0  # 60s read + 10s connect + margin
    if provider_name == "openrouter":
        return 25.0  # 18s read + 5s connect + margin
    # Z.ai, SambaNova, Hugging Face, Together and shared adapters:
    # 9s read + 5s connect + margin.
    return 16.0


async def ai_chat_completion(messages, *, system="", temperature=0.7, max_tokens=500, json_mode=False, conversation_id=""):
    """Try all available primary providers, then reserve providers in the same turn."""
    # Strict family priority: Cloudflare accounts first, then Groq, Gemini,
    # and the existing primary/reserve providers. Rotate the starting account
    # per request so successful traffic is shared instead of exhausting slot 1.
    primary = []
    reserve = []
    cloudflare_accounts = _cloudflare_accounts()
    cloudflare_missing = not cloudflare_accounts
    groq_keys = _groq_api_keys()

    # Rotate credentials only inside their own provider family. Rotating the
    # complete list can put a reserve provider ahead of healthy primary
    # providers and silently defeat the documented primary/reserve priority.
    global _provider_rotation_index
    rotation_offset = _provider_rotation_index
    if cloudflare_accounts:
        ordered_cloudflare_accounts = list(enumerate(cloudflare_accounts, start=1))
        cloudflare_offset = rotation_offset % len(ordered_cloudflare_accounts)
        ordered_cloudflare_accounts = (
            ordered_cloudflare_accounts[cloudflare_offset:]
            + ordered_cloudflare_accounts[:cloudflare_offset]
        )
    else:
        ordered_cloudflare_accounts = []
    if groq_keys:
        groq_offset = rotation_offset % len(groq_keys)
        groq_keys = groq_keys[groq_offset:] + groq_keys[:groq_offset]
    if cloudflare_accounts or groq_keys:
        _provider_rotation_index += 1

    for account_number, (account_id, api_token) in ordered_cloudflare_accounts:
        provider_name = "cloudflare" if account_number == 1 else f"cloudflare_account_{account_number}"
        account_timeout = 15.0
        primary.append((provider_name, lambda *args, _account=account_id, _token=api_token, _timeout=account_timeout, **kwargs: _cloudflare_chat(*args, account_id=_account, api_token=_token, timeout_seconds=_timeout, **kwargs)))

    gemini_keys = _gemini_api_keys()
    # Keep the legacy single-key accessor as a compatibility signal for
    # existing integrations/tests that patch or provide GEMINI_API_KEY only.
    if gemini_keys or _gemini_api_key():
        primary.append(("gemini", _gemini_chat))

    for index, api_key in enumerate(groq_keys, start=1):
        primary.append((f"groq_key_{index}", lambda *args, _key=api_key, **kwargs: _groq_chat(*args, api_key=_key, **kwargs)))

    if _openai_api_key():
        primary.append(("openai", _openai_chat))
    if get_ollama_api_key():
        primary.append(("ollama", ollama_chat))

    # The five configured Reserve providers are fixed independently from
    # optional adapters so they cannot be displaced by other API keys.
    if _env("ZAI_API_KEY"):
        reserve.append(("zai", _zai_chat))
    if _env("SAMBANOVA_API_KEY"):
        reserve.append(("sambanova", _sambanova_chat))
    if _env("HF_TOKEN"):
        reserve.append(("huggingface", _huggingface_chat))
    if _openrouter_api_key():
        reserve.append(("openrouter", _openrouter_chat))
    if _env("TOGETHER_API_KEY"):
        reserve.append(("together", _together_chat))

    providers = primary + reserve

    # Keep family priority fixed (Cloudflare -> Gemini -> Groq -> OpenAI ->
    # Ollama -> reserves). Only credential order within Cloudflare/Groq rotates.

    global _provider_chain_logged
    configured_names = [name for name, _provider in providers]
    if not _provider_chain_logged:
        print(
            "Alexa chat providers configured:",
            ", ".join(configured_names) if configured_names else "none",
        )
        print(
            "Alexa chat Primary group:",
            ", ".join(name for name, _provider in primary) if primary else "none",
        )
        print(
            "Alexa chat Reserve group:",
            ", ".join(name for name, _provider in reserve) if reserve else "none",
        )
        if cloudflare_missing:
            print("Alexa Cloudflare chat provider skipped: no complete account credentials configured")
        elif cloudflare_accounts:
            fingerprints = [
                f"account{index}={_cloudflare_account_fingerprint(account_id)}"
                for index, (account_id, _token) in enumerate(cloudflare_accounts, start=1)
            ]
            print("Alexa Cloudflare account fingerprints:", ", ".join(fingerprints))
        _provider_chain_logged = True

    if not providers:
        raise AIProvidersUnavailable("no_chat_providers_configured")

    # Always walk the configured chain in family priority order. A failed
    # provider/key is retried on the next message; no persistent cooldown blocks it.
    ordered_available = providers

    loop = asyncio.get_running_loop()

    chain_budget = sum(_provider_attempt_timeout(name) for name, _provider in ordered_available)
    deadline = loop.time() + max(30.0, chain_budget + 2.0)
    failures = []
    for name, provider in ordered_available:
        remaining = deadline - loop.time()
        if remaining <= 0:
            failures.append("provider_chain_deadline_reached")
            break
        try:
            answer = await asyncio.wait_for(
                provider(messages, system=system, temperature=temperature, max_tokens=max_tokens, json_mode=json_mode),
                timeout=min(_provider_attempt_timeout(name), remaining),
            )
            if isinstance(answer, str) and answer.strip():
                print("Alexa chat provider succeeded:", name)
                return answer.strip()
            raise RuntimeError("empty_provider_response")
        except Exception as exc:
            safe_error = _safe_provider_error(name, exc)
            failures.append(safe_error)
            print("Alexa chat provider failed:", safe_error)

    raise AIProvidersUnavailable("all_chat_providers_failed: " + "; ".join(failures)[:900])
