import asyncio
from types import SimpleNamespace

from bot.config import settings
from bot.handlers.group_promotion import (
    answer_promotion_status,
    receive_group_promotion_link,
)


def test_owner_authored_inbox_links_are_not_promotion_submissions(monkeypatch):
    owner_id = 8936537852
    monkeypatch.setattr(settings, "BOT_OWNER_ID", owner_id)
    monkeypatch.setattr(settings, "OWNER_ID", 0)
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=owner_id),
        text="https://t.me/example_group",
    )

    # The owner guard must return before attempting database or Telegram work.
    asyncio.run(receive_group_promotion_link(message, db_session=None))
    assert True


def test_owner_promotion_followups_are_not_intercepted(monkeypatch):
    owner_id = 8936537852
    monkeypatch.setattr(settings, "BOT_OWNER_ID", owner_id)
    monkeypatch.setattr(settings, "OWNER_ID", 0)
    message = SimpleNamespace(
        from_user=SimpleNamespace(id=owner_id),
        text="promotion status please",
    )

    # Owner Inbox replies may contain arbitrary text; don't treat them as
    # promotion-status questions.
    asyncio.run(answer_promotion_status(message, db_session=None))
    assert True
