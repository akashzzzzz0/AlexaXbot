from types import SimpleNamespace

import asyncio

from bot.services.group_registry import (
    get_live_groups,
    membership_is_live,
    refresh_group_metadata,
    sync_group_metadata,
)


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
    groups = [SimpleNamespace(id=-1000000000000 - index, title=f"Group {index}", is_active=True) for index in range(180)]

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

    assert len(result) == 180
    assert result == groups


def test_paginate_groups_covers_every_record_once():
    from bot.services.group_registry import paginate_groups

    groups = list(range(179))
    collected = []
    page = 0
    while True:
        visible, normalized_page, page_count = paginate_groups(groups, page, 8)
        assert normalized_page == page
        collected.extend(visible)
        if page + 1 >= page_count:
            break
        page += 1

    assert page_count == 23
    assert collected == groups
    assert len(collected) == len(set(collected))


def test_paginate_groups_clamps_out_of_range_pages():
    from bot.services.group_registry import paginate_groups

    visible, page, page_count = paginate_groups(list(range(9)), 99, 8)
    assert visible == [8]
    assert page == 1
    assert page_count == 2


def test_sync_group_metadata_updates_title_username_without_changing_id():
    group = SimpleNamespace(id=-100123, telegram_chat_id=-100999, title="Old", username="old_name", type="supergroup")
    chat = SimpleNamespace(title="New", username="new_name", type="supergroup")

    assert sync_group_metadata(group, chat)
    assert group.id == -100123
    assert group.telegram_chat_id == -100999
    assert group.title == "New"
    assert group.username == "new_name"


def test_sync_group_metadata_clears_removed_username():
    group = SimpleNamespace(id=-100123, telegram_chat_id=None, title="Group", username="old_name", type="supergroup")
    chat = SimpleNamespace(title="Group", username=None, type="supergroup")

    assert sync_group_metadata(group, chat)
    assert group.username is None


def test_refresh_group_metadata_uses_migrated_telegram_id_and_keeps_failed_lookup():
    groups = [
        SimpleNamespace(id=-123, telegram_chat_id=-100123, title="Old title", username="old", type="supergroup"),
        SimpleNamespace(id=-456, telegram_chat_id=None, title="Keep title", username=None, type="group"),
    ]

    class Bot:
        async def get_chat(self, chat_id):
            if chat_id == -123:
                raise AssertionError("must use migrated Telegram ID")
            if chat_id == -100123:
                return SimpleNamespace(title="Updated", username="updated_name", type="supergroup")
            raise RuntimeError("temporary Telegram failure")

    result = asyncio.run(refresh_group_metadata(Bot(), groups))

    assert result == groups
    assert groups[0].id == -123
    assert groups[0].title == "Updated"
    assert groups[0].username == "updated_name"
    assert groups[1].title == "Keep title"
