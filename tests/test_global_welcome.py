import unittest
from aiogram.types import MessageEntity
from bot.database.models import GlobalWelcomeConfig
from bot.handlers.welcome_global import _is_owner


def test_global_welcome_config_keeps_full_text_and_telegram_entities():
    config = GlobalWelcomeConfig(
        id=1,
        message_text="Hello 🌟",
        message_entities=[{"type": "custom_emoji", "offset": 6, "length": 2, "custom_emoji_id": "123456789"}],
    )
    entity = MessageEntity(**config.message_entities[0])
    assert config.message_text == "Hello 🌟"
    assert entity.type == "custom_emoji"
    assert entity.custom_emoji_id == "123456789"


def test_global_welcome_button_is_stored_separately_from_existing_buttons():
    config = GlobalWelcomeConfig(id=1, button_text="Visit", button_url="https://example.com")
    assert config.button_text == "Visit"
    assert config.button_url == "https://example.com"
