import asyncio
from types import SimpleNamespace

from bot.config import settings
from bot.handlers import group_promotion
from bot.handlers.group_promotion import _send_owner_request
from bot.handlers.owner import _send_owner_dm_message


def test_free_promotion_user_submission_handlers_are_not_registered():
    assert not hasattr(group_promotion, "receive_group_promotion_link")
    assert not hasattr(group_promotion, "answer_promotion_status")
    # Owner review and group-admin opt-in controls remain registered.
    callbacks = [handler.callback.__name__ for handler in group_promotion.router.callback_query.handlers]
    messages = [handler.callback.__name__ for handler in group_promotion.router.message.handlers]
    assert "promotion_requests_panel" in callbacks
    assert "set_group_promotion_opt_in" in messages


def test_owner_inbox_link_reply_targets_the_selected_dm_user():
    user_id = 123456789
    link = "https://t.me/example_group"

    class FakeBot:
        def __init__(self):
            self.kwargs = None

        async def send_message(self, **kwargs):
            self.kwargs = kwargs
            return "sent"

    bot = FakeBot()
    message = SimpleNamespace(bot=bot, text=link, entities=[])
    result = asyncio.run(_send_owner_dm_message(message, user_id, reply_to_message_id=77))

    assert result == "sent"
    assert bot.kwargs["chat_id"] == user_id
    assert bot.kwargs["text"] == link
    assert bot.kwargs["reply_parameters"].message_id == 77


def test_owner_promotion_review_alert_still_works_for_existing_requests(monkeypatch):
    owner_id = 8936537852
    monkeypatch.setattr(settings, "BOT_OWNER_ID", owner_id)
    monkeypatch.setattr(settings, "OWNER_ID", 0)

    class FakeBot:
        def __init__(self):
            self.messages = []

        async def send_message(self, *args, **kwargs):
            self.messages.append((args, kwargs))
            return "sent"

    bot = FakeBot()
    request = SimpleNamespace(
        id=44,
        user_id=123456,
        group_id=-123,
        group_title="Existing pending group",
        group_link="https://t.me/example_group",
    )

    asyncio.run(_send_owner_request(bot, request, group_resolved=False))

    assert bot.messages
    assert bot.messages[0][0][0] == owner_id
    assert "NEW FREE GROUP PROMOTION REQUEST" in bot.messages[0][0][1]
    assert bot.messages[0][1]["reply_markup"] is not None
