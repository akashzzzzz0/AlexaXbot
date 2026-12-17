from pathlib import Path


def test_group_welcome_sends_occasional_custom_emoji_as_telegram_entity():
    source = Path("bot/handlers/welcome.py").read_text(encoding="utf-8")
    assert "if random.random() < 0.25:" in source
    assert "from bot.handlers.ai_chat import _custom_emoji_entities" in source
    assert "entities=emoji_entities" in source
    assert "reply_parameters=ReplyParameters(message_id=sent_welcome.message_id)" in source


def test_welcome_custom_emoji_uses_existing_owner_supplied_mapping():
    from bot.handlers.ai_chat import _CUSTOM_EMOJI_IDS, _custom_emoji_entities

    # 🌟 is part of the currently approved owner-supplied 50-ID mapping.
    entities = _custom_emoji_entities("🌟")
    assert len(entities) == 1
    assert entities[0].type == "custom_emoji"
    assert entities[0].custom_emoji_id in _CUSTOM_EMOJI_IDS["🌟"]
