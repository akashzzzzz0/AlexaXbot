import asyncio
from types import SimpleNamespace

from bot.handlers.owner import (
    _migrated_supergroup_id,
    _promotion_chat_is_gone,
    _telegram_bot_is_present,
    _verified_group_promotion_targets,
    _unique_group_broadcast_targets,
)


def test_telegram_bot_membership_statuses_are_checked_explicitly():
    assert _telegram_bot_is_present(SimpleNamespace(status="member"))
    assert _telegram_bot_is_present(SimpleNamespace(status="administrator"))
    assert _telegram_bot_is_present(SimpleNamespace(status="creator"))
    assert _telegram_bot_is_present(SimpleNamespace(status="restricted", is_member=True))
    assert not _telegram_bot_is_present(SimpleNamespace(status="left"))
    assert not _telegram_bot_is_present(SimpleNamespace(status="kicked"))
    assert not _telegram_bot_is_present(SimpleNamespace(status="restricted", is_member=False))


def test_promotion_unavailable_error_classification():
    assert _promotion_chat_is_gone(Exception("Forbidden: bot was kicked from the group chat"))
    assert _promotion_chat_is_gone(Exception("Bad Request: chat not found"))
    assert not _promotion_chat_is_gone(Exception("Bad Request: CHAT_RESTRICTED"))


def test_migration_id_is_extracted_from_telegram_error():
    assert _migrated_supergroup_id(
        Exception("The group has been migrated to a supergroup with id -1005940520565")
    ) == -1005940520565


def test_global_promotion_excludes_confirmed_departures_and_keeps_verified_members():
    active = SimpleNamespace(
        id=-100111, telegram_chat_id=None, title="Active group",
        username="active_group", type="supergroup", is_active=True,
    )
    kicked = SimpleNamespace(
        id=-100222, telegram_chat_id=None, title="Removed group",
        username=None, type="supergroup", is_active=True,
    )

    class FakeBot:
        id = 999

        async def get_chat(self, chat_id):
            if chat_id == -100222:
                return SimpleNamespace(id=chat_id, title="Removed group", username=None, type="supergroup")
            return SimpleNamespace(id=chat_id, title="Active group", username="active_group", type="supergroup")

        async def get_chat_member(self, chat_id, user_id):
            assert user_id == self.id
            status = "administrator" if chat_id == -100111 else "kicked"
            return SimpleNamespace(status=status)

    class FakeSession:
        committed = False

        async def commit(self):
            self.committed = True

    session = FakeSession()
    targets, unavailable, deferred = asyncio.run(
        _verified_group_promotion_targets(FakeBot(), [active, kicked], session)
    )

    assert len(targets) == 1
    assert targets[0][0] == -100111
    assert targets[0][1] is active
    assert active.is_active is True
    assert kicked.is_active is False
    assert len(unavailable) == 1
    assert deferred == 0
    assert session.committed is True



def test_transient_membership_lookup_does_not_skip_active_database_group():
    group = SimpleNamespace(
        id=-100333, telegram_chat_id=None, title="Temporarily unavailable",
        username=None, type="supergroup", is_active=True,
    )

    class FakeBot:
        id = 999

        async def get_chat_member(self, chat_id, user_id):
            raise RuntimeError("temporary Telegram network timeout")

    class FakeSession:
        async def commit(self):
            self.committed = True

    targets, unavailable, deferred = asyncio.run(
        _verified_group_promotion_targets(FakeBot(), [group], FakeSession())
    )

    assert len(targets) == 1
    assert targets[0][0] == -100333
    assert targets[0][1] is group
    assert unavailable == []
    assert deferred == 1
    assert group.is_active is True



def test_duplicate_migrated_registry_rows_send_to_one_current_chat():
    old_record = SimpleNamespace(id=-555, telegram_chat_id=-100555, title="Old record")
    current_record = SimpleNamespace(id=-100555, telegram_chat_id=None, title="Current record")

    targets = _unique_group_broadcast_targets([current_record, old_record])

    assert len(targets) == 1
    assert targets[0][0] == -100555
    assert targets[0][1] is old_record
