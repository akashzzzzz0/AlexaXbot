from pathlib import Path


def test_alexa_group_text_replies_are_anchored_to_the_triggering_message():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert "await message.reply(clean_text, entities=emoji_entities or None)" in source
    assert "reply_parameters=ReplyParameters(message_id=message.message_id)" in source


def test_alexa_custom_emoji_and_sticker_replies_keep_message_context():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert "from aiogram.types import Message, MessageEntity, ReplyParameters" in source
    assert source.count("reply_parameters=ReplyParameters(message_id=message.message_id)") >= 2



def test_mapped_premium_emojis_create_telegram_custom_emoji_entities_with_utf16_offsets():
    from bot.handlers.ai_chat import _custom_emoji_entities

    entities = _custom_emoji_entities("A🦕 😏")
    assert len(entities) == 2
    assert (entities[0].offset, entities[0].length) == (1, 2)
    assert entities[0].custom_emoji_id == "5429213136047597208"
    assert (entities[1].offset, entities[1].length) == (4, 2)
    assert entities[1].custom_emoji_id == "5431708834169123919"


def test_unmapped_emoji_keeps_normal_unicode_fallback():
    from bot.handlers.ai_chat import _custom_emoji_entities

    assert _custom_emoji_entities("😄 🌙 🌆") == []


def test_alexa_persona_handles_nicknames_and_user_name_context_naturally():
    runtime = Path("bot/services/alexa_ai_runtime.py").read_text(encoding="utf-8")
    assert "Do not repeatedly ask who a nickname refers to" in runtime
    assert "use the supplied Telegram display name" in runtime
    assert "do not output a generic English refusal" in runtime
    assert "Mumbai-associated Alexa character" in runtime


def test_group_ai_allows_greetings_and_occasional_undirected_participation():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert "direct = await _is_direct_call(message, text) if is_group else False" in source
    assert "if is_group and not direct:" in source
    assert "if _message_is_addressed_to_another_member(message, text):" in source
    assert "if not _should_reply_to_group_message(message.chat.id, user.id, text):" in source
    assert "is_group=True, vip_mode=False" in source


def test_group_flirty_messages_get_a_safe_dm_redirect():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert "if is_group and _is_flirty_message(text):" in source
    assert "private baatein karni hain to mere DM mein aao." in source
