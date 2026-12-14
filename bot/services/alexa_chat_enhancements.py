"""Additive conversational layer for Alexa's existing provider-backed brain.

This module deliberately does not own provider routing or persistent database files.
Conversation meters and rolling summaries are process-local; the package's existing
chat memory remains the source of persisted conversation history.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo
import re
import time
from typing import Any

_ROBOT_PATTERNS = (
    re.compile(r"\bas an ai\b", re.I),
    re.compile(r"\bi am an ai\b|\bi'm an ai\b", re.I),
    re.compile(r"\blanguage model\b", re.I),
    re.compile(r"\bmain ek ai hoon\b|\bmain ai hoon\b", re.I),
    re.compile(r"\bmain madad kar sakti hoon\b", re.I),
    re.compile(r"\bkuch aur chahiye\??", re.I),
)
_IDENTITY_QUESTION = re.compile(
    r"\b(are you (an? )?(ai|bot|robot|chatbot)|what are you|"
    r"tum (ai|bot|robot) ho|kya tum (ai|bot))\b", re.I
)
_INSULT = re.compile(r"\b(stupid|bewakoof|idiot|pagal|nikal|bakwas)\b", re.I)
_PRAISE = re.compile(r"\b(great|good job|shabash|zabardast|thanks|shukriya|well done)\b", re.I)
_CARE = re.compile(r"\b(take care|khayal|care karta|care karti|proud of you)\b", re.I)


@dataclass
class EmotionState:
    mood: str = "neutral"
    pyaar: int = 50
    ghussa: int = 0
    bharosa: int = 50
    messages: int = 0
    summary: str = ""
    recent: list[str] = field(default_factory=list)
    last_updated: float = field(default_factory=time.time)


_STATES: dict[tuple[int, int], EmotionState] = {}


def _clamp(value: int) -> int:
    return max(0, min(100, int(value)))


def update_emotion(chat_id: int, user_id: int, text: str) -> EmotionState:
    """Apply conservative, deterministic mood deltas without another paid model call."""
    state = _STATES.setdefault((int(chat_id), int(user_id)), EmotionState())
    value = str(text or "")
    state.messages += 1
    elapsed_hours = max(0.0, time.time() - state.last_updated) / 3600.0
    state.ghussa = _clamp(state.ghussa - int(elapsed_hours * 5))
    state.last_updated = time.time()
    if _INSULT.search(value):
        state.ghussa = _clamp(state.ghussa + 12)
        state.bharosa = _clamp(state.bharosa - 3)
        state.mood = "naraz"
    elif _PRAISE.search(value) or _CARE.search(value):
        state.ghussa = _clamp(state.ghussa - 8)
        state.pyaar = _clamp(state.pyaar + 3)
        state.bharosa = _clamp(state.bharosa + 2)
        state.mood = "khush"
    elif re.search(r"\b(udaas|sad|dukhi|pareshan|tension)\b", value, re.I):
        state.mood = "udaas"
    elif re.search(r"\b(haha|lol|mazak|mazaak)\b", value, re.I):
        state.mood = "shararti"
    else:
        state.mood = "neutral"
    state.recent.append(value[:500])
    state.recent = state.recent[-30:]
    if state.messages % 15 == 0:
        # A compact rolling note; the actual transcript remains in the package memory.
        state.summary = "\\n".join(part.replace("\\n", " ") for part in state.recent[-3:])[:600]
    return state


def build_context(chat_id: int, user_id: int, text: str, now: datetime | None = None) -> str:
    state = update_emotion(chat_id, user_id, text)
    current = now or datetime.now(ZoneInfo("Asia/Kolkata"))
    night = 0 <= current.hour < 6
    note = (
        f"[Internal Alexa context: mood={state.mood}; warmth={state.pyaar}/100; "
        f"anger={state.ghussa}/100; trust={state.bharosa}/100. "
        f"Recent context summary: {state.summary or 'not yet available'}. "
        + ("It is late night; use a softer, quieter tone without claiming to sleep or have a body. " if night else "")
        + "Keep the reply concise, natural, emotionally aware, and in the user's language/script. "
        "Never pretend to have a body or offline experiences. Serious identity questions require an honest answer.]\n"
    )
    return note + str(text or "")


def is_identity_question(text: str) -> bool:
    return bool(_IDENTITY_QUESTION.search(str(text or "")))


def looks_robotic(text: str) -> bool:
    return any(pattern.search(str(text or "")) for pattern in _ROBOT_PATTERNS)


def split_message_items(items: list[Any]) -> list[Any]:
    """Expand model text containing the explicit ||| Telegram message separator."""
    from types import SimpleNamespace
    result = []
    for item in items or []:
        if getattr(item, "kind", None) != "text":
            result.append(item)
            continue
        parts = [part.strip() for part in str(getattr(item, "value", "")).split("|||") if part.strip()]
        result.extend(SimpleNamespace(kind="text", value=part) for part in parts)
    return result


def reset_state(chat_id: int, user_id: int) -> None:
    _STATES.pop((int(chat_id), int(user_id)), None)
