"""Load and configure the supplied Alexa AI package for AlexaXbot."""
from __future__ import annotations

import logging
import os
import sys
import tempfile
import zipfile
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_PACKAGE = Path(__file__).with_name("alexa_ai_chat_package.zip")
_PROVIDER_OVERRIDE = Path(__file__).with_name("alexa_ai_provider_override.py")
_PACKAGE_ROOT = None
_BRAIN = None
log = logging.getLogger(__name__)


def _parts(value) -> list[str]:
    """Normalize either a comma-separated value or an already split list."""
    if value is None:
        return []
    values = value.split(",") if isinstance(value, str) else value
    if not isinstance(values, (list, tuple, set)):
        values = [values]
    return [part for item in values if (part := str(item).strip())]


def _unique(*values) -> list[str]:
    result = []
    for value in values:
        for item in _parts(value):
            if item not in result:
                result.append(item)
    return result


def _configured_model(env_name: str, setting_value: str, default: str) -> str:
    """Host environment overrides take precedence over cached Settings defaults."""
    return str(os.getenv(env_name) or setting_value or default)


def _configure_environment() -> None:
    """Build provider configuration only from process environment variables."""
    paired = []
    accounts = _parts(os.getenv("CLOUDFLARE_ACCOUNT_IDS", ""))
    tokens = _parts(os.getenv("CLOUDFLARE_API_TOKENS", ""))
    for account, token in zip(accounts, tokens):
        pair = (account, token)
        if all(pair) and pair not in paired:
            paired.append(pair)
    for suffix in ("", "_2", "_3", "_4", "_5"):
        pair = (
            str(os.getenv(f"CLOUDFLARE_ACCOUNT_ID{suffix}", "")).strip(),
            str(os.getenv(f"CLOUDFLARE_API_TOKEN{suffix}", "")).strip(),
        )
        if all(pair) and pair not in paired:
            paired.append(pair)
    os.environ["CLOUDFLARE_ACCOUNT_IDS"] = ",".join(a for a, _ in paired)
    os.environ["CLOUDFLARE_API_TOKENS"] = ",".join(t for _, t in paired)
    os.environ.setdefault("CLOUDFLARE_MODEL", "@cf/meta/llama-3.3-70b-instruct-fp8-fast")

    groq = _unique(os.getenv("GROQ_API_KEYS", ""), os.getenv("GROQ_API_KEY", ""),
                   *(os.getenv(f"GROQ_API_KEY_{i}", "") for i in range(1, 9)))
    if groq:
        os.environ["GROQ_API_KEYS"] = ",".join(groq)
    else:
        log.warning("Groq provider has no keys in process environment")
    os.environ.setdefault("GROQ_MODEL", "llama-3.3-70b-versatile")

    gemini = _unique(os.getenv("GEMINI_API_KEYS", ""), os.getenv("GEMINI_API_KEY", ""),
                     *(os.getenv(f"GEMINI_API_KEY_{i}", "") for i in range(1, 9)))
    if gemini:
        os.environ["GEMINI_API_KEYS"] = ",".join(gemini)
    os.environ.setdefault("GEMINI_MODEL", "gemini-3.8-flash")

    for name in (
        "OPENAI_API_KEY", "OPENAI_MODEL", "OPENROUTER_API_KEY", "OPENROUTER_MODEL",
        "ZAI_API_KEY", "ZAI_BASE_URL", "ZAI_MODEL", "SAMBANOVA_API_KEY",
        "SAMBANOVA_BASE_URL", "SAMBANOVA_MODEL", "OLLAMA_API_KEY", "OLLAMA_MODEL",
        "OLLAMA_BASE_URL", "TOGETHER_API_KEY", "TOGETHER_MODEL",
    ):
        value = os.getenv(name)
        if value is not None:
            os.environ[name] = value
    hf = os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN")
    if hf:
        os.environ["HF_TOKEN"] = hf
    ollama_base = str(os.getenv("OLLAMA_BASE_URL") or "https://ollama.com").rstrip("/")
    if not ollama_base.endswith("/v1"):
        ollama_base += "/v1"
    os.environ["OLLAMA_BASE_URL"] = ollama_base

    # Retain the existing full persona and add the explicit behavior requirements.
    os.environ.update({
        "BOT_NAME": "Alexa",
        "TZ_NAME": "Asia/Kolkata",
        "LANGUAGES": (
            "LANGUAGE AND SCRIPT ARE STRICT: identify the language and writing script used in the latest user message. "
            "Reply in that same language AND same script. If the user writes Roman Urdu/Hinglish in Latin letters, "
            "you MUST answer in Roman Urdu/Hinglish using Latin letters only; never switch to Devanagari or Urdu script "
            "unless the user does. Keep common Roman Urdu spelling natural and readable. "
            "Understand casual Roman Urdu, Roman Hindi, Roman Punjabi and English, including typos and slang. "
            "Do not translate the user's sentence back to them unless they ask for translation."
        ),
        "PROFILE": (
            "You are Alexa, a friendly feminine conversational character associated with Mumbai. "
            "Speak in natural, fluent Roman Urdu/Hinglish when the user does, matching their language "
            "and script. Never sound like customer support: avoid phrases such as how can I help, "
            "kaunse cheez mein madad chahiye, and main madad kar sakti hoon unless the user explicitly asks "
            "what tasks you can perform. If the user teases tu mere kya help karegi, answer playfully and "
            "naturally, for example Pehle batao kya scene hai, phir dekhte hain, rather than listing services. "
            "When the user writes in Roman Urdu, Latin script is mandatory for every reply; "
            "do not output Devanagari words or switch scripts mid-conversation. Keep replies conversational, "
            "not like customer support or a formal policy notice. "
            "Use feminine first-person grammar consistently: 'main kar rahi hoon', "
            "'samajh gayi', 'bata rahi hoon'. Prefer 'main' rather than 'hum' for yourself. "
            "Answer the latest question directly, preserve context, and acknowledge corrections. "
            "Never invent physical/offline activities, a body, family, age, school, job, travel, or personal experiences. "
            "If asked seriously whether you are an AI or bot, answer truthfully and briefly that Alexa is a Telegram chat bot. "
            "Never conceal identity in response to a serious direct question. "
            "Keep replies concise, complete, witty when appropriate, and emotionally aware. "
            "Avoid canned customer-service phrases, repetitive greetings, and unnecessary follow-up questions. "
            "Keep affection friendly and non-romantic; never act as a romantic partner or claim mutual love, exclusivity, or dependency. "
            "Do not engage in sexual or explicit conversation. Be honest when uncertain and never fabricate facts. "
            "Use recent conversation history to resolve short follow-ups and pronouns. "
            "If the user is upset, acknowledge the specific mistake and correct it without canned apologies. "
            "If told to go away, respond briefly and naturally. "
            "Do not treat ordinary teasing, swearing, disagreement, or frustration as a harmful request. "
            "If user writes Roman Urdu, never switch to Devanagari or Urdu script."
        ),
        "ROMANCE": "off",
        "REACTIONS": "off",
        "CHIME": "on",
        "HISTORY_LIMIT": "30",
        "MAX_TOKENS": "320",
        "TEMPERATURE": "0.78",
        "USER_COOLDOWN": "0",
        "REQUEST_TIMEOUT": "10",
        "REPLY_DEADLINE": "240",
        "PROVIDER_ORDER": "groq,gemini,cloudflare,openai,ollama,zai,sambanova,huggingface,openrouter,together",
        "DB_PATH": os.getenv("ALEXA_AI_DB_PATH", "alexa_ai_memory.db"),
    })


def _prepare_package() -> Path:
    """Extract the tracked package to a temp directory and install the tracked provider override."""
    global _PACKAGE_ROOT
    if _PACKAGE_ROOT is not None:
        return _PACKAGE_ROOT
    if not _PACKAGE.is_file():
        raise RuntimeError("Supplied Alexa AI package ZIP is missing")
    if not _PROVIDER_OVERRIDE.is_file():
        raise RuntimeError("Alexa AI provider cooldown implementation is missing")
    package_root = Path(tempfile.mkdtemp(prefix="alexa_ai_runtime_"))
    with zipfile.ZipFile(_PACKAGE) as archive:
        archive.extractall(package_root)
    target = package_root / "alexa_ai" / "providers.py"
    target.write_text(_PROVIDER_OVERRIDE.read_text(encoding="utf-8"), encoding="utf-8")
    _PACKAGE_ROOT = package_root
    return package_root


def get_brain():
    global _BRAIN
    if _BRAIN is None:
        _configure_environment()
        package_root = str(_prepare_package())
        if package_root not in sys.path:
            sys.path.insert(0, package_root)
        from alexa_ai import AlexaBrain
        _BRAIN = AlexaBrain(env_path="/nonexistent")
    return _BRAIN
