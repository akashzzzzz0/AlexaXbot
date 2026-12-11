from types import SimpleNamespace

import asyncio

from bot.services.group_registry import get_live_groups, membership_is_live


def test_member_and_admin_are_live():
    assert membership_is_live(SimpleNamespace(status="member"))
    assert membership_is_live(SimpleNamespace(status="administrator"))


def test_left_and_kicked_are_not_live():
    assert not membership_is_live(SimpleNamespace(status="left"))
    assert not membership_is_live(SimpleNamespace(status="kicked"))


def test_restricted_status_uses_is_member_flag():
    assert membership_is_live(SimpleNamespace(status="restricted", is_member=True))
    assert not membership_is_live(SimpleNamespace(status="restricted", is_member=False))



def test_group_list_returns_all_active_database_records_without_telegram_checks():
    groups = [SimpleNamespace(id=-1000000000000 - index, title=f"Group {index}", is_active=True) for index in range(130)]

    class ScalarResult:
        def all(self):
            return groups

    class Session:
        async def scalars(self, statement):
            return ScalarResult()

    class Bot:
        def __getattr__(self, name):
            raise AssertionError(f"Telegram API must not be called for database group listing: {name}")

    result = asyncio.run(get_live_groups(Session(), Bot()))

    assert len(result) == 130
    assert result == groups
