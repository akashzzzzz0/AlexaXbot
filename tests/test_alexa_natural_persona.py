from pathlib import Path


def test_alexa_persona_supports_light_flirting_with_clear_boundaries():
    source = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    assert '"ROMANCE": "on"' in source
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
