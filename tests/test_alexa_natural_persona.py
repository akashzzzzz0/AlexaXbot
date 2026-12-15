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
    assert '"HISTORY_LIMIT": "40"' in source


def test_alexa_gives_complete_but_concise_answers_for_all_fallback_providers():
    source = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    assert "Give a complete answer to the actual question" in source
    assert "one to three natural" in source
    assert "Never pad the answer into a long paragraph" in source
    assert '"MAX_TOKENS": "320"' in source
    assert '"PROVIDER_ORDER": "groq,cloudflare,gemini,openai,ollama,openrouter"' in source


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



def test_alexa_uses_one_stable_fictional_character_bible():
    source = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    assert "CANONICAL FICTIONAL CHARACTER BIBLE" in source
    assert "age 23 (born in 2003)" in source
    assert "born and raised in Mumbai" in source
    assert "Hindi, Marathi, Urdu and English" in source
    assert "studied mass communication" in source
    assert "conversation host and storyteller" in source
    assert "warmth, curiosity, sharp observation, playful wit" in source
    assert "fixed fictional character lore only" in source
    assert "If directly asked whether this biography is real" in source
    assert "Use the canonical fictional character biography above consistently" in source
    assert "never invent Alexa's hometown, biography, location" not in source
    assert "Do not claim a physical body, family, age, school, job" not in source


def test_alexa_emotional_tone_stays_contextual_and_drops_banter_when_distressed():
    source = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    assert "EMOTION AND EMOJI UNDERSTANDING" in source
    assert "anger, annoyance, frustration, disappointment, sadness" in source
    assert "If the user is angry because Alexa misunderstood or made a" in source
    assert "EMOTIONAL SUPPORT OVERRIDES BANTER" in source
    assert "immediately drop roasting, sarcasm, and gaali" in source



def test_alexa_recalls_recent_reasons_and_keeps_boundary_consistent():
    source = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    assert "CONVERSATION RECALL AND CONSISTENCY" in source
    assert "never claim to have forgotten" in source
    assert "answer directly in one short sentence" in source
    assert "Keep Alexa's current explanation consistent with her earlier replies and boundaries" in source
    assert "Treat the last 40 messages as useful context" in source


def test_every_visible_chat_text_reply_gets_an_inline_owner_premium_emoji():
    from bot.handlers import ai_chat

    emoji_map = {
        "😆": ["premium-funny-id"],
        "🌸": ["premium-greeting-id"],
        "🙂": ["premium-neutral-id"],
        "🙅‍♀": ["premium-boundary-id"],
    }

    # Mood is selected from Alexa's reply first.
    funny_text, funny_entities = ai_chat._prepare_chat_text_emojis(
        "That was hilarious!", "hello", emoji_map
    )
    assert "😆" in funny_text
    assert any(entity.custom_emoji_id == "premium-funny-id" for entity in funny_entities)

    # Neutral replies still get a tasteful inline premium emoji.
    neutral_text, neutral_entities = ai_chat._prepare_chat_text_emojis(
        "The meeting starts at five.", "Please note this.", emoji_map
    )
    assert "🙂" in neutral_text
    assert any(entity.custom_emoji_id == "premium-neutral-id" for entity in neutral_entities)

    # Boundaries/refusals use the mapped boundary emoji.
    boundary_text, boundary_entities = ai_chat._prepare_chat_text_emojis(
        "I am not comfortable with that.", "", emoji_map
    )
    assert "🙅‍♀" in boundary_text
    assert any(entity.custom_emoji_id == "premium-boundary-id" for entity in boundary_entities)


def test_chat_reply_does_not_emit_unmapped_unicode_emoji_when_no_premium_ids_exist():
    from bot.handlers import ai_chat

    text, entities = ai_chat._prepare_chat_text_emojis(
        "Hello 😊", "hi", {}
    )
    assert "😊" not in text
    assert entities == []
