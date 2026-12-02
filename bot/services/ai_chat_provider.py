"""Sequential Alexa chat providers with safe response parsing and fallback."""
import asyncio
import os
import re
import time
from datetime import timezone
from email.utils import parsedate_to_datetime

import httpx

from bot.config import get_gemini_api_key, settings
from bot.services.ollama_ai import get_ollama_api_key, ollama_chat


# Avoid hammering providers during quota/network outages. Each provider is
# retried automatically after its short cooldown; no persistent state is used.
_provider_retry_after: dict[str, float] = {}
_provider_rate_limited_until: dict[str, float] = {}
_provider_events: list[str] = []
_provider_chain_logged = False
_provider_state_loaded = False



def drain_provider_events() -> list[str]:
    events = list(_provider_events)
    _provider_events.clear()
    return events

_PROVIDER_429_COOLDOWN = 15.0
# HTTP 402 is a billing/credit condition, not a transient network error.
# Recheck periodically without repeatedly hitting an unpaid provider.
_PROVIDER_402_COOLDOWN = 3600.0
# Quota exhaustion is not a short request-window 429. Recheck periodically,
# while leaving every other provider in the chain available immediately.
_PROVIDER_QUOTA_RECHECK = 86400.0
_PROVIDER_BILLING_RECHECK = 3600.0
_PROVIDER_ERROR_COOLDOWN = 30.0
# Provider reset headers are untrusted input. Never let malformed units or a
# stale persisted value disable a provider for years.
_PROVIDER_MAX_COOLDOWN = 86400.0
_OPENROUTER_DAILY_QUOTA_RECHECK = 86400.0


def _parse_retry_delay(value) -> float | None:
    """Parse Retry-After seconds/date or a reset duration such as 2m3.5s."""
    if value is None:
        return None
    raw = str(value).strip()
    if not raw:
        return None
    try:
        numeric = float(raw)
        # Some providers return absolute Unix reset timestamps rather than a
        # Retry-After duration. Millisecond timestamps are ~1e12; seconds are
        # ~1e9. Treat them as absolute times before using the duration value.
        if numeric >= 1_000_000_000_000:
            return max(0.0, numeric / 1000.0 - time.time())
        if numeric >= 1_000_000_000:
            return max(0.0, numeric - time.time())
        return max(0.0, numeric)
    except (TypeError, ValueError, OverflowError):
        pass
    try:
        retry_at = parsedate_to_datetime(raw)
        if retry_at.tzinfo is None:
            retry_at = retry_at.replace(tzinfo=timezone.utc)
        return max(0.0, retry_at.timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        pass
    match = re.fullmatch(
        r"\s*(?:(\d+(?:\.\d+)?)d)?\s*"
        r"(?:(\d+(?:\.\d+)?)h)?\s*"
        r"(?:(\d+(?:\.\d+)?)m)?\s*"
        r"(?:(\d+(?:\.\d+)?)s)?\s*",
        raw,
        re.IGNORECASE,
    )
    if not match or not any(part is not None for part in match.groups()):
        return None
    days, hours, minutes, seconds = (float(part or 0) for part in match.groups())
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def _is_groq_daily_token_quota_error(exc: Exception) -> bool:
    """Detect organization/model daily token quota errors (shared by API keys)."""
    response = getattr(exc, "response", None)
    details = str(getattr(response, "text", "") or "")
    try:
        payload = response.json()
        details += " " + str(payload)
    except (AttributeError, TypeError, ValueError):
        pass
    normalized = details.lower()
    return "tokens per day" in normalized or bool(re.search(r"\btpd\b", normalized))


def _mark_groq_keys_rate_limited(key_count: int, cooldown: float) -> None:
    """Apply an organization-level quota cooldown to every configured Groq key."""
    retry_at = time.monotonic() + cooldown
    for index in range(1, key_count + 1):
        name = f"groq_key_{index}"
        _provider_retry_after[name] = retry_at
        _provider_rate_limited_until[name] = retry_at


def _groq_daily_quota_cooldown(exc: Exception) -> float:
    """Prefer the provider reset header; otherwise avoid retrying a daily quota for 24h."""
    cooldown = _groq_rate_limit_cooldown(exc)
    if cooldown == _PROVIDER_429_COOLDOWN:
        return 86400.0
    return cooldown


def _groq_rate_limit_cooldown(exc: Exception) -> float:
    """Use Groq's actual reset headers; fall back safely when headers are absent."""
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", {}) or {}
    retry_after = _parse_retry_delay(headers.get("retry-after"))
    if retry_after is not None:
        return max(1.0, retry_after)

    exhausted_resets = []
    for remaining_header, reset_header in (
        ("x-ratelimit-remaining-requests", "x-ratelimit-reset-requests"),
        ("x-ratelimit-remaining-tokens", "x-ratelimit-reset-tokens"),
    ):
        if str(headers.get(remaining_header, "")).strip() == "0":
            delay = _parse_retry_delay(headers.get(reset_header))
            if delay is not None:
                exhausted_resets.append(delay)
    if exhausted_resets:
        return max(1.0, max(exhausted_resets))

    reset_delays = [
        delay for delay in (
            _parse_retry_delay(headers.get("x-ratelimit-reset-requests")),
            _parse_retry_delay(headers.get("x-ratelimit-reset-tokens")),
        ) if delay is not None
    ]
    if reset_delays:
        return max(1.0, max(reset_delays))
    return _PROVIDER_429_COOLDOWN


def _cloudflare_account_id() -> str:
    return (getattr(settings, "CLOUDFLARE_ACCOUNT_ID", "") or os.getenv("CLOUDFLARE_ACCOUNT_ID", "")).strip()


def _cloudflare_api_token() -> str:
    return (getattr(settings, "CLOUDFLARE_API_TOKEN", "") or os.getenv("CLOUDFLARE_API_TOKEN", "")).strip()


def _cloudflare_accounts() -> list[tuple[str, str]]:
    """Return configured Cloudflare accounts in priority order, without duplicates."""
    candidates = [(_cloudflare_account_id(), _cloudflare_api_token())]
    second_id = (getattr(settings, "CLOUDFLARE_ACCOUNT_ID_2", "") or os.getenv("CLOUDFLARE_ACCOUNT_ID_2", "")).strip()
    second_token = (getattr(settings, "CLOUDFLARE_API_TOKEN_2", "") or os.getenv("CLOUDFLARE_API_TOKEN_2", "")).strip()
    candidates.append((second_id, second_token))
    accounts = []
    seen = set()
    for account_id, api_token in candidates:
        if account_id and api_token and (account_id, api_token) not in seen:
            seen.add((account_id, api_token))
            accounts.append((account_id, api_token))
    return accounts


async def _cloudflare_chat(messages, *, system="", temperature=0.7, max_tokens=500, json_mode=False, account_id=None, api_token=None) -> str:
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
    # Give Cloudflare enough time to complete inference before the provider-chain timeout.
    timeout = httpx.Timeout(10.0, connect=5.0)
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


async def _gemini_chat(messages, *, system="", temperature=0.7, max_tokens=500, json_mode=False) -> str:
    api_key = _gemini_api_key()
    if not api_key:
        raise RuntimeError("gemini_not_configured")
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
    payload = {"contents": contents, "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens}}
    if system.strip():
        payload["systemInstruction"] = {"parts": [{"text": system.strip()}]}
    if json_mode:
        payload["generationConfig"]["responseMimeType"] = "application/json"
    timeout = httpx.Timeout(11.5, connect=5.0)
    url = "https://generativelanguage.googleapis.com/v1beta/models/" + model + ":generateContent"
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
            raise httpx.HTTPStatusError("Gemini HTTP " + str(response.status_code) + ": " + str(detail)[:220], request=response.request, response=response)
        data = response.json()
    candidates = data.get("candidates") or []
    parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
    answer = "".join(str(part.get("text", "")) for part in parts if isinstance(part, dict)).strip()
    if not answer:
        raise RuntimeError("gemini_empty_response")
    return answer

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
        "max_completion_tokens": max_tokens,
        "reasoning_effort": "low",
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}

    timeout = httpx.Timeout(14.0, connect=5.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(
            "https://api.groq.com/openai/v1/chat/completions",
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
    payload = {"model": model, "messages": chat_messages, "temperature": temperature, "max_tokens": max_tokens}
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
    payload = {"model": model, "messages": chat_messages, "temperature": temperature, "max_tokens": max_tokens}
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
    if status is not None:
        return f"{name}:HTTP_{status}:{detail}"
    return f"{name}:{type(exc).__name__}:{detail}"


class AIProvidersUnavailable(RuntimeError):
    """All configured chat providers are unavailable or waiting for quota reset."""


def _provider_cooldown_seconds(name: str, exc: Exception) -> float:
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    headers = getattr(response, "headers", {}) or {}
    details = str(getattr(response, "text", "") or str(exc)).lower()

    quota_text = any(
        word in details
        for word in ("quota", "rate limit", "resource exhausted", "limit exceeded", "too many requests")
    )
    if status == 402:
        # Billing/credit exhaustion is not a transient rate limit.
        return _PROVIDER_402_COOLDOWN

    # Some APIs report exhausted billing/quota as HTTP 429 rather than 402.
    # Do not retry these every minute; keep the rest of the chain unaffected.
    if any(marker in details for marker in (
        "no credits remaining", "insufficient_quota", "insufficient quota",
        "billing hard limit", "add credits to continue",
    )):
        return _PROVIDER_BILLING_RECHECK
    daily_quota_markers = (
        "daily free allocation", "daily quota", "exceeded your current quota",
        "free-models-per-day", "tokens per day", "requests per day",
    )
    if any(marker in details for marker in daily_quota_markers):
        # Prefer an explicit provider reset when available. Otherwise, a
        # daily account quota should not be probed every 15 minutes: that
        # only burns more requests without restoring the daily allocation.
        for header in (
            "retry-after", "x-ratelimit-reset",
            "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens",
        ):
            delay = _parse_retry_delay(headers.get(header))
            if delay is not None and delay > 0:
                return min(_PROVIDER_MAX_COOLDOWN, delay)
        return _PROVIDER_QUOTA_RECHECK

    if status == 429 or (status in {400, 403} and quota_text):
        if name.startswith("groq_key_") and _is_groq_daily_token_quota_error(exc):
            return min(_PROVIDER_MAX_COOLDOWN, _groq_daily_quota_cooldown(exc))
        # OpenRouter's free-models-per-day error is a daily account quota,
        # not a temporary request-window limit. Recheck periodically so a
        # malformed/missing reset header cannot create a multi-year cooldown.
        if name == "openrouter" and "free-models-per-day" in details:
            return _OPENROUTER_DAILY_QUOTA_RECHECK
        for header in ("retry-after", "x-ratelimit-reset", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens"):
            delay = _parse_retry_delay(headers.get(header))
            if delay is not None and delay > 0:
                return min(_PROVIDER_MAX_COOLDOWN, delay)
        # Bare 429s are usually short request/token-window limits. Retry
        # quickly; explicit provider reset headers always take precedence.
        return _PROVIDER_429_COOLDOWN

    return _PROVIDER_ERROR_COOLDOWN



async def _load_persisted_provider_cooldowns():
    """Restore provider cooldowns from the shared application database."""
    global _provider_state_loaded
    if _provider_state_loaded:
        return
    try:
        from sqlalchemy import text
        from bot.database.connection import engine
        async with engine.begin() as conn:
            await conn.execute(text("""
                CREATE TABLE IF NOT EXISTS alexa_ai_provider_cooldowns (
                    provider_name VARCHAR(80) PRIMARY KEY,
                    retry_at_epoch DOUBLE PRECISION NOT NULL
                )
            """))
            rows = (await conn.execute(text(
                "SELECT provider_name, retry_at_epoch FROM alexa_ai_provider_cooldowns"
            ))).all()
        now_epoch = time.time()
        now_mono = time.monotonic()
        stale_names = []
        for name, retry_epoch in rows:
            remaining = float(retry_epoch) - now_epoch
            if remaining > _PROVIDER_MAX_COOLDOWN:
                # Remove legacy/corrupt records created when epoch milliseconds
                # were previously mistaken for a seconds-based delay.
                stale_names.append(str(name))
                continue
            if remaining > 0:
                _provider_retry_after[str(name)] = now_mono + remaining
                _provider_rate_limited_until[str(name)] = now_mono + remaining
        if stale_names:
            async with engine.begin() as conn:
                for name in stale_names:
                    await conn.execute(text(
                        "DELETE FROM alexa_ai_provider_cooldowns WHERE provider_name = :name"
                    ), {"name": name})
            print("Alexa cleared invalid persisted provider cooldowns:", ",".join(stale_names))
        _provider_state_loaded = True
    except Exception as exc:
        # Do not prevent chat from working if persistence is temporarily unavailable.
        print("Alexa provider cooldown restore unavailable:", type(exc).__name__)


async def _persist_provider_cooldown(name: str, cooldown: float):
    """Persist wall-clock reset time so cooldown survives process restarts."""
    try:
        from sqlalchemy import text
        from bot.database.connection import engine
        retry_epoch = time.time() + max(1.0, float(cooldown))
        async with engine.begin() as conn:
            await conn.execute(text(
                "DELETE FROM alexa_ai_provider_cooldowns WHERE provider_name = :name"
            ), {"name": name})
            await conn.execute(text("""
                INSERT INTO alexa_ai_provider_cooldowns (provider_name, retry_at_epoch)
                VALUES (:name, :retry_at)
            """), {"name": name, "retry_at": retry_epoch})
    except Exception as exc:
        print("Alexa provider cooldown persistence unavailable:", type(exc).__name__)


async def _clear_persisted_provider_cooldown(name: str):
    try:
        from sqlalchemy import text
        from bot.database.connection import engine
        async with engine.begin() as conn:
            await conn.execute(text(
                "DELETE FROM alexa_ai_provider_cooldowns WHERE provider_name = :name"
            ), {"name": name})
    except Exception as exc:
        print("Alexa provider cooldown clear unavailable:", type(exc).__name__)


async def ai_chat_completion(messages, *, system="", temperature=0.7, max_tokens=500, json_mode=False, conversation_id=""):
    """Try all available primary providers, then reserve providers in the same turn."""
    # Keep the user's two five-provider groups explicit. Groq keys are
    # multiple credentials for one provider family and stay inside the
    # Primary group rather than shifting OpenAI/Ollama into Reserve.
    primary = []
    reserve = []
    cloudflare_accounts = _cloudflare_accounts()
    cloudflare_missing = not cloudflare_accounts
    for index, (account_id, api_token) in enumerate(cloudflare_accounts, start=1):
        provider_name = "cloudflare" if index == 1 else f"cloudflare_account_{index}"
        primary.append((provider_name, lambda *args, _account=account_id, _token=api_token, **kwargs: _cloudflare_chat(*args, account_id=_account, api_token=_token, **kwargs)))
    if _gemini_api_key():
        primary.append(("gemini", _gemini_chat))
    groq_keys = _groq_api_keys()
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
        _provider_chain_logged = True

    if not providers:
        raise AIProvidersUnavailable("no_chat_providers_configured")

    # Restore persisted quota/billing cooldowns once per process, then skip
    # unavailable providers while preserving the configured priority order.
    await _load_persisted_provider_cooldowns()
    now = time.monotonic()
    ordered_available = []
    cooling_down = []
    for name, provider in providers:
        retry_at = max(
            _provider_retry_after.get(name, 0.0),
            _provider_rate_limited_until.get(name, 0.0),
        )
        if retry_at > now:
            cooling_down.append((name, retry_at - now))
            continue
        if name in _provider_retry_after or name in _provider_rate_limited_until:
            _provider_retry_after.pop(name, None)
            _provider_rate_limited_until.pop(name, None)
        ordered_available.append((name, provider))

    if not ordered_available:
        summary = ", ".join(
            f"{name} ({max(1, int(seconds))}s)" for name, seconds in cooling_down
        )
        raise AIProvidersUnavailable(
            "all_chat_providers_cooling_down: " + summary[:700]
        )

    loop = asyncio.get_running_loop()

    def _attempt_timeout(provider_name):
        if provider_name == "openrouter":
            return 18.0
        if provider_name == "cloudflare" or provider_name.startswith("cloudflare_account_"):
            return 11.0
        if provider_name == "ollama":
            return 10.0
        return 8.0

    chain_budget = sum(_attempt_timeout(name) for name, _provider in ordered_available)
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
                timeout=min(_attempt_timeout(name), remaining),
            )
            if isinstance(answer, str) and answer.strip():
                had_cooldown = (
                    name in _provider_retry_after
                    or name in _provider_rate_limited_until
                )
                _provider_retry_after.pop(name, None)
                _provider_rate_limited_until.pop(name, None)
                if had_cooldown:
                    await _clear_persisted_provider_cooldown(name)
                return answer.strip()
            raise RuntimeError("empty_provider_response")
        except Exception as exc:
            cooldown = min(
                _PROVIDER_MAX_COOLDOWN,
                max(1.0, _provider_cooldown_seconds(name, exc)),
            )
            retry_at = time.monotonic() + cooldown

            # Groq's daily token quota is shared across keys in the same
            # account, so rotate none of those keys until the quota resets.
            if name.startswith("groq_key_") and _is_groq_daily_token_quota_error(exc):
                affected_names = [f"groq_key_{index}" for index in range(1, len(groq_keys) + 1)]
            else:
                affected_names = [name]

            for affected_name in affected_names:
                _provider_retry_after[affected_name] = retry_at
                _provider_rate_limited_until[affected_name] = retry_at
                await _persist_provider_cooldown(affected_name, cooldown)

            safe_error = _safe_provider_error(name, exc)
            failures.append(safe_error)
            print(
                "Alexa chat provider failed:",
                safe_error,
                f"(cooldown={int(cooldown)}s)",
            )

    raise AIProvidersUnavailable("all_chat_providers_failed: " + "; ".join(failures)[:900])
