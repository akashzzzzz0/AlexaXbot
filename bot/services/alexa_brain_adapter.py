"""Bridge AlexaXbot's existing Telegram handler to the supplied Alexa AI brain."""
from __future__ import annotations

import base64
import hashlib
import os
import sys
from pathlib import Path
from typing import Iterable

_ROOT = Path(__file__).resolve().parents[2]
_PACKAGE_ZIP = _ROOT / "alexa_ai_chat_package.zip"
_BRAIN = None


def _split(value: str) -> list[str]:
    return [part.strip() for part in str(value or "").split(",") if part.strip()]


def _unique(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    for value in values:
        value = str(value or "").strip()
        if value and value not in result:
            result.append(value)
    return result


def _configure_provider_environment() -> None:
    """Translate AlexaXbot's existing secret names into the package's names."""
    from bot.config import settings, get_gemini_api_key

    cf_ids = _split(os.getenv("CLOUDFLARE_ACCOUNT_IDS", ""))
    cf_tokens = _split(os.getenv("CLOUDFLARE_API_TOKENS", ""))
    if not (cf_ids and cf_tokens):
        pairs = []
        for suffix in ("", "_2", "_3", "_4"):
            account = getattr(settings, f"CLOUDFLARE_ACCOUNT_ID{suffix}", "")
            token = getattr(settings, f"CLOUDFLARE_API_TOKEN{suffix}", "")
            if account and token:
                pairs.append((str(account).strip(), str(token).strip()))
        if pairs:
            cf_ids = [item[0] for item in pairs]
            cf_tokens = [item[1] for item in pairs]
    paired = [(account, token) for account, token in zip(cf_ids, cf_tokens) if account and token]
    os.environ["CLOUDFLARE_ACCOUNT_IDS"] = ",".join(item[0] for item in paired)
    os.environ["CLOUDFLARE_API_TOKENS"] = ",".join(item[1] for item in paired)
    os.environ["CLOUDFLARE_MODEL"] = str(
        os.getenv("CLOUDFLARE_MODEL")
        or getattr(settings, "CLOUDFLARE_AI_MODEL", "")
        or "@cf/google/gemma-4-26b-a4b-it"
    )

    gemini_keys = _unique(
        _split(os.getenv("GEMINI_API_KEYS", ""))
        + _split(getattr(settings, "GEMINI_API_KEYS", ""))
        + [getattr(settings, "GEMINI_API_KEY", "")]
        + [getattr(settings, f"GEMINI_API_KEY_{index}", "") for index in range(1, 9)]
        + [getattr(settings, "API_KEY", ""), get_gemini_api_key()]
    )
    if gemini_keys:
        os.environ["GEMINI_API_KEYS"] = ",".join(gemini_keys)
    os.environ["GEMINI_MODEL"] = str(
        getattr(settings, "GEMINI_MODEL", "gemini-3.8-flash") or "gemini-3.8-flash"
    )

    groq_keys = _unique(
        _split(os.getenv("GROQ_API_KEYS", ""))
        + [getattr(settings, "GROQ_API_KEY", "")]
        + [getattr(settings, f"GROQ_API_KEY_{index}", "") for index in range(1, 5)]
    )
    if groq_keys:
        os.environ["GROQ_API_KEYS"] = ",".join(groq_keys)
    os.environ["GROQ_MODEL"] = str(
        getattr(settings, "GROQ_MODEL", "openai/gpt-oss-20b") or "openai/gpt-oss-20b"
    )

    scalar_mappings = {
        "OPENAI_API_KEY": "OPENAI_API_KEY",
        "OPENAI_MODEL": "OPENAI_MODEL",
        "OPENROUTER_API_KEY": "OPENROUTER_API_KEY",
        "OPENROUTER_MODEL": "OPENROUTER_MODEL",
        "ZAI_API_KEY": "ZAI_API_KEY",
        "ZAI_BASE_URL": "ZAI_BASE_URL",
        "ZAI_MODEL": "ZAI_MODEL",
        "SAMBANOVA_API_KEY": "SAMBANOVA_API_KEY",
        "SAMBANOVA_BASE_URL": "SAMBANOVA_BASE_URL",
        "SAMBANOVA_MODEL": "SAMBANOVA_MODEL",
        "OLLAMA_API_KEY": "OLLAMA_API_KEY",
        "OLLAMA_MODEL": "OLLAMA_MODEL",
    }
    for env_name, setting_name in scalar_mappings.items():
        value = getattr(settings, setting_name, "")
        if value:
            os.environ[env_name] = str(value)

    hf_token = os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN")
    if hf_token:
        os.environ["HF_TOKEN"] = hf_token

    ollama_base = str(
        getattr(settings, "OLLAMA_BASE_URL", "https://ollama.com") or "https://ollama.com"
    ).rstrip("/")
    if not ollama_base.endswith("/v1"):
        ollama_base += "/v1"
    os.environ["OLLAMA_BASE_URL"] = ollama_base

    os.environ.update({
        "BOT_NAME": "Alexa",
        "TZ_NAME": "Asia/Kolkata",
        "LANGUAGES": "Roman Urdu, Roman Hindi, Roman Punjabi, and English; match the user's language naturally and use Roman letters for Urdu/Hindi.",
        "PROFILE": "Alexa is a fictional feminine conversational character associated with Mumbai, India. Do not invent a real age, family, school, job, body, physical location, or offline activities.",
        "ROMANCE": "off",
        "REACTIONS": "off",
        "CHIME": "off",
        "HISTORY_LIMIT": "20",
        "MAX_TOKENS": "350",
        "TEMPERATURE": "0.9",
        "USER_COOLDOWN": "0",
        "REQUEST_TIMEOUT": "25",
        "REPLY_DEADLINE": "45",
        "PROVIDER_ORDER": "cloudflare,gemini,groq,openai,ollama,zai,sambanova,huggingface,openrouter,together",
        "DB_PATH": os.getenv("ALEXA_AI_DB_PATH", "alexa_ai_memory.db"),
    })


def _get_brain():
    global _BRAIN
    if _BRAIN is None:
        if not _PACKAGE_ZIP.is_file():
            parts = [_ROOT / "alexa_ai_chat_package.part1.b64", _ROOT / "alexa_ai_chat_package.part1b.b64"] + [_ROOT / f"alexa_ai_chat_package.part{index}.b64" for index in range(2, 5)]
            if not all(part.is_file() for part in parts):
                raise RuntimeError("Alexa AI chat package files are incomplete")
            encoded = "".join(part.read_text(encoding="ascii").strip() for part in parts)
            package_bytes = base64.b64decode(encoded, validate=True)
            _PACKAGE_ZIP.write_bytes(package_bytes)
        package_path = str(_PACKAGE_ZIP)
        if package_path not in sys.path:
            sys.path.insert(0, package_path)
        _configure_provider_environment()
        from alexa_ai import AlexaBrain
        _BRAIN = AlexaBrain(env_path="/nonexistent")
    return _BRAIN


def _stable_id(value: str) -> int:
    digest = hashlib.sha256(str(value).encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") & ((1 << 63) - 1)


async def ai_chat_completion(
    messages, *, system="", temperature=0.9, max_tokens=350,
    json_mode=False, conversation_id=""
) -> str:
    """Compatibility signature for AlexaXbot; generation is handled only by AlexaBrain."""
    if not messages:
        return ""
    brain = _get_brain()
    conversation_id = str(conversation_id or "alexa:default")
    memory_id = _stable_id(conversation_id)
    user_id = _stable_id("user:" + conversation_id)
    is_group = conversation_id.startswith("group:")
    if not is_group:
        try:
            is_group = int(conversation_id.split(":", 1)[0]) < 0
        except (TypeError, ValueError):
            is_group = False
    history = []
    for item in messages[:-1]:
        role = "assistant" if item.get("role") in ("assistant", "model") else "user"
        history.append((role, str(item.get("content", ""))))
    latest = messages[-1]
    user_text = str(latest.get("content", "") or "")
    items = await brain.reply_rich(
        memory_id,
        user_id,
        "",
        user_text,
        is_group=is_group,
        history_override=history,
        system_override=system,
        max_tokens_override=max_tokens,
        temperature_override=temperature,
    )
    return "\n".join(
        item.value for item in items if item.kind == "text" and item.value.strip()
    ).strip()
