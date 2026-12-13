from pathlib import Path


def test_alexa_group_text_replies_are_anchored_to_the_triggering_message():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert "await message.reply(item.value[:4000])" in source
    assert "reply_parameters=ReplyParameters(message_id=message.message_id)" in source


def test_alexa_custom_emoji_and_sticker_replies_keep_message_context():
    source = Path("bot/handlers/ai_chat.py").read_text(encoding="utf-8")
    assert "from aiogram.types import Message, MessageEntity, ReplyParameters" in source
    assert source.count("reply_parameters=ReplyParameters(message_id=message.message_id)") >= 3
