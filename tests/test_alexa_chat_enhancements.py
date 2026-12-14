from datetime import datetime
from zoneinfo import ZoneInfo
from types import SimpleNamespace

from bot.services.alexa_chat_enhancements import (
    EmotionState, _STATES, build_context, is_identity_question, looks_robotic,
    split_message_items, update_emotion,
)


def setup_function():
    _STATES.clear()


def test_scenario_positive_praise_increases_warmth_and_trust():
    state = update_emotion(1, 10, "Zabardast, good job!")
    assert state.mood == "khush"
    assert state.pyaar > 50 and state.bharosa > 50


def test_scenario_insult_increases_anger_and_reduces_trust():
    state = update_emotion(1, 10, "Tum bewakoof ho")
    assert state.mood == "naraz"
    assert state.ghussa > 0 and state.bharosa < 50


def test_scenario_sad_message_is_recognized_without_forced_cheerfulness():
    state = update_emotion(1, 10, "Aaj mood udaas hai")
    assert state.mood == "udaas"


def test_scenario_night_context_adds_soft_tone_without_physical_claims():
    now = datetime(2026, 12, 14, 2, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
    value = build_context(1, 10, "hello", now=now)
    assert "late night" in value
    assert "without claiming to sleep or have a body" in value


def test_scenario_identity_question_is_honest_and_robot_filter_exempts_identity():
    assert is_identity_question("Tum AI ho?")
    assert looks_robotic("As an AI, I can help")
    # Identity detection is separate so callers can bypass the style retry.
    assert is_identity_question("Are you a bot?")


def test_split_delimiter_produces_independent_telegram_text_items():
    parts = split_message_items([SimpleNamespace(kind="text", value="Pehla|||Doosra")])
    assert [item.value for item in parts] == ["Pehla", "Doosra"]


def test_split_keeps_non_text_rich_items_in_order():
    emoji = SimpleNamespace(kind="emoji", value="🌸")
    parts = split_message_items([
        SimpleNamespace(kind="text", value="A|||B"), emoji,
    ])
    assert [item.kind for item in parts] == ["text", "text", "emoji"]
    assert parts[-1] is emoji
