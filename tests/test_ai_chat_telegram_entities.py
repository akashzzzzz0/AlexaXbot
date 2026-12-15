from types import SimpleNamespace

import asyncio
from aiogram.enums import ChatType

from bot.handlers import ai_chat


def _message(**overrides):
    values = {
        "chat": SimpleNamespace(type=ChatType.SUPERGROUP),
        "bot": SimpleNamespace(id=12345),
        "reply_to_message": None,
        "text": "hello @alexa_test_bot",
        "entities": [],
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_direct_username_mention_does_not_require_caption_entities(monkeypatch):
    monkeypatch.setattr(ai_chat, "_bot_username", "alexa_test_bot")
    monkeypatch.setattr(ai_chat, "_bot_id", 12345)
    message = _message()
    assert not hasattr(message, "caption_entities")
    assert asyncio.run(ai_chat._is_direct_call(message, message.text)) is True


def test_hidden_caption_text_mention_is_recognized(monkeypatch):
    monkeypatch.setattr(ai_chat, "_bot_username", "alexa_test_bot")
    monkeypatch.setattr(ai_chat, "_bot_id", 12345)
    entity = SimpleNamespace(type="text_mention", user=SimpleNamespace(id=12345), offset=0, length=5)
    message = _message(text="hello", caption_entities=[entity])
    assert asyncio.run(ai_chat._is_direct_call(message, message.text)) is True


def test_missing_entities_and_caption_entities_are_treated_as_empty(monkeypatch):
    monkeypatch.setattr(ai_chat, "_bot_username", "alexa_test_bot")
    monkeypatch.setattr(ai_chat, "_bot_id", 12345)
    message = _message(text="ordinary group message")
    del message.entities
    assert asyncio.run(ai_chat._is_direct_call(message, message.text)) is False


def test_reply_to_another_member_is_not_alexa_directed():
    replied = SimpleNamespace(from_user=SimpleNamespace(id=54321))
    message = _message(reply_to_message=replied, text="ordinary conversation")
    assert ai_chat._message_is_addressed_to_another_member(message, message.text) is True


def test_mention_of_another_member_is_not_alexa_directed(monkeypatch):
    monkeypatch.setattr(ai_chat, "_bot_username", "alexa_test_bot")
    entity = SimpleNamespace(type="mention", offset=0, length=8, user=None)
    message = _message(text="@someone hello", entities=[entity])
    assert ai_chat._message_is_addressed_to_another_member(message, message.text) is True
