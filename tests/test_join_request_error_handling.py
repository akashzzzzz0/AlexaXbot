import asyncio
from types import SimpleNamespace

from aiogram.exceptions import TelegramForbiddenError
from aiogram.methods import SendMessage

from bot.handlers import start
from bot.handlers.join_requests import activate_join_request_dm


def test_welcome_stops_retrying_when_telegram_forbids_private_dm():
    class FakeBot:
        async def get_me(self):
            # Telegram's User object always includes the numeric ID used by
            # the production welcome prompt when it builds its group link.
            return SimpleNamespace(id=123, username="AlexaSuper_Bot")

        async def get_user_profile_photos(self, user_id, limit):
            return SimpleNamespace(total_count=1, photos=[[SimpleNamespace(file_id="photo-id")]])

    class FakeMessage:
        bot = FakeBot()

        def __init__(self):
            self.photo_attempts = 0
            self.text_attempts = 0

        async def answer_photo(self, **kwargs):
            self.photo_attempts += 1
            raise TelegramForbiddenError(
                method=SendMessage(chat_id=123, text="photo fallback"),
                message="bot can't initiate conversation with a user",
            )

        async def answer(self, *args, **kwargs):
            self.text_attempts += 1
            raise AssertionError("A forbidden DM must not be retried as text")

    message = FakeMessage()
    user = SimpleNamespace(id=123, first_name="Test", username=None)

    result = asyncio.run(start._send_add_group_prompt(message, user=user))

    assert result is False
    assert message.photo_attempts == 1
    assert message.text_attempts == 0


def test_join_request_callback_does_not_send_a_second_dm_after_welcome_is_unavailable(monkeypatch):
    calls = {"welcome": 0, "send_message": 0}

    async def unavailable_welcome(*args, **kwargs):
        calls["welcome"] += 1
        return False

    monkeypatch.setattr(start, "_send_add_group_prompt", unavailable_welcome)

    class FakeMessage:
        chat = SimpleNamespace(type="private", id=123)

        async def delete(self):
            return None

    class FakeBot:
        async def send_message(self, *args, **kwargs):
            calls["send_message"] += 1
            raise AssertionError("Callback must not retry an unavailable private DM")

    class FakeCallback:
        message = FakeMessage()
        from_user = SimpleNamespace(id=123)
        bot = FakeBot()

        async def answer(self, *args, **kwargs):
            return None

    asyncio.run(activate_join_request_dm(FakeCallback()))

    assert calls == {"welcome": 1, "send_message": 0}
