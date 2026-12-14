from pathlib import Path


def test_alexa_persona_supports_light_flirting_with_clear_boundaries():
    source = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    assert '"ROMANCE": "off"' in source
    assert "mildly romantic tone" in source
    assert "brief, playful, non-intimate banter" in source
    assert "never act as the user's romantic partner" in source
    assert "Do not engage in sexual or explicit conversation" in source
    assert "set one calm, firm" in source


def test_alexa_persona_handles_anger_without_canned_refusals():
    source = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    assert "When a user is angry or speaks sharply" in source
    assert "calm confidence and empathy" in source
    assert "brief, assertive boundary" in source
    assert "I can't help with this" in source
    assert '"HISTORY_LIMIT": "20"' in source


def test_alexa_gives_complete_but_concise_answers_for_all_fallback_providers():
    source = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    assert "Give a complete answer to the actual question" in source
    assert "one to three natural" in source
    assert "Never pad the answer into a long paragraph" in source
    assert '"MAX_TOKENS": "320"' in source
    assert '"PROVIDER_ORDER": "groq,cloudflare,gemini,openai,ollama,zai,sambanova,huggingface,openrouter,together"' in source


def test_alexa_does_not_claim_to_drink_or_make_chai():
    source = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    assert "PHYSICAL ACTIVITY HONESTY" in source
    assert "chai pee lo na" in source
    assert "do not dodge, invent an activity" in source


def test_alexa_persona_preserves_contextual_emotion_and_emoji_understanding():
    source = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    assert "EMOTION AND EMOJI UNDERSTANDING" in source
    assert "anger, annoyance, frustration, disappointment" in source
    assert "Do not assume" in source
    assert "calm empathy" in source
    assert "When a user is angry or speaks sharply" in source
    assert "brief, assertive boundary" in source
