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

def test_fake_invalid_credential_fails_over_without_real_secrets():
    import asyncio
    import sys
    from pathlib import Path

    archive = Path("bot/services/alexa_ai_chat_package.zip").resolve()
    if str(archive) not in sys.path:
        sys.path.insert(0, str(archive))
    from alexa_ai.providers import Endpoint, ProviderPool

    bad = Endpoint("groq", 0, "https://groq.invalid/v1", "model", "FAKE_INVALID_KEY_FOR_TEST", 0, {})
    good = Endpoint("gemini", 0, "https://gemini.invalid/v1", "model", "FAKE_TEST_KEY_ONLY", 0, {})
    pool = ProviderPool([bad, good], ["groq", "gemini"], timeout=1)
    attempts = []

    async def fake_request(endpoint, messages, max_tokens, temperature):
        attempts.append(endpoint.key)
        return None if endpoint.key == "FAKE_INVALID_KEY_FOR_TEST" else "fallback-ok"

    pool._try = fake_request
    try:
        answer = asyncio.run(pool.chat([{"role": "user", "content": "test"}]))
        assert answer == "fallback-ok"
        assert attempts == ["FAKE_INVALID_KEY_FOR_TEST", "FAKE_TEST_KEY_ONLY"]
        assert all("FAKE_" in key for key in attempts)
    finally:
        asyncio.run(pool.client.aclose())


def test_robot_filter_does_not_override_serious_identity_answer():
    from bot.services.alexa_chat_enhancements import is_identity_question, looks_robotic
    assert is_identity_question("Are you a bot?")
    assert not is_identity_question("Hello, how are you?")
    assert looks_robotic("As an AI, I can help with that")

def test_emotion_meter_clamps_and_creates_compact_summary_every_15_messages():
    from bot.services.alexa_chat_enhancements import update_emotion
    state = None
    for index in range(15):
        state = update_emotion(9, 90, f"message-{index}")
    assert state.messages == 15
    assert state.summary
    assert len(state.recent) <= 30
    assert 0 <= state.pyaar <= 100
    assert 0 <= state.ghussa <= 100
    assert 0 <= state.bharosa <= 100


def test_telegram_adapter_routes_model_output_through_split_and_style_layer():
    from pathlib import Path
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert "build_context, is_identity_question, looks_robotic, split_message_items" in source
    assert "async def _reply_with_enhancements(" in source
    assert "return split_message_items(items or [])" in source
    assert "await asyncio.sleep(min(3.0, max(1.0, len(text_value) / 120)))" in source
    runtime = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    assert '"HISTORY_LIMIT": "30"' in runtime
    assert '"PROVIDER_ORDER": "groq,gemini,cloudflare,' in runtime
