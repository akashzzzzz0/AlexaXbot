import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from bot.handlers.start import group_main_refresh


def test_group_main_refresh_rebuilds_group_menu():
    message = SimpleNamespace(
        chat=SimpleNamespace(type="supergroup"),
        edit_text=AsyncMock(),
    )
    callback = SimpleNamespace(
        message=message,
        answer=AsyncMock(),
    )

    asyncio.run(group_main_refresh(callback))

    message.edit_text.assert_awaited_once()
    args, kwargs = message.edit_text.await_args
    assert "ALEXA Group Menu" in args[0]
    assert kwargs["parse_mode"] == "HTML"
    callbacks = {
        button.callback_data
        for row in kwargs["reply_markup"].inline_keyboard
        for button in row
    }
    assert "group:main" in callbacks
    assert "menu:help" in callbacks
    callback.answer.assert_awaited_once()
