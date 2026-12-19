"""Regression tests for Telegram group migration during owner broadcasts."""
import os
import tempfile
import unittest
from types import SimpleNamespace

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from bot.database.models import Base, Group, GroupMember, User
from bot.middlewares.database import _sync_group_migration
from bot.handlers.owner import (
    _migrated_supergroup_id,
    _promotion_chat_is_gone,
    _telegram_bot_is_present,
    _unique_group_broadcast_targets,
    _verified_group_promotion_targets,
)


class GroupBroadcastMigrationTests(unittest.TestCase):
    def test_extracts_replacement_id_from_telegram_migration_errors(self):
        self.assertEqual(
            _migrated_supergroup_id(
                RuntimeError(
                    "Bad Request: group chat was upgraded to a supergroup with id -1005940520565"
                )
            ),
            -1005940520565,
        )
        self.assertEqual(
            _migrated_supergroup_id(
                RuntimeError(
                    "Bad Request: The group has been migrated to a supergroup with id -1001234567890"
                )
            ),
            -1001234567890,
        )

    def test_ignores_non_migration_errors(self):
        self.assertIsNone(_migrated_supergroup_id(RuntimeError("Bad Request: chat not found")))
        self.assertIsNone(_migrated_supergroup_id(RuntimeError("Bad Request: CHAT_RESTRICTED")))

    def test_bot_membership_statuses_are_checked_explicitly(self):
        self.assertTrue(_telegram_bot_is_present(SimpleNamespace(status="member")))
        self.assertTrue(_telegram_bot_is_present(SimpleNamespace(status="administrator")))
        self.assertTrue(_telegram_bot_is_present(SimpleNamespace(status="creator")))
        self.assertTrue(_telegram_bot_is_present(SimpleNamespace(status="restricted", is_member=True)))
        self.assertFalse(_telegram_bot_is_present(SimpleNamespace(status="left")))
        self.assertFalse(_telegram_bot_is_present(SimpleNamespace(status="kicked")))
        self.assertFalse(_telegram_bot_is_present(SimpleNamespace(status="restricted", is_member=False)))

    def test_promotion_unavailable_error_classification(self):
        self.assertTrue(_promotion_chat_is_gone(RuntimeError("Forbidden: bot was kicked from the group chat")))
        self.assertTrue(_promotion_chat_is_gone(RuntimeError("Bad Request: chat not found")))
        self.assertFalse(_promotion_chat_is_gone(RuntimeError("Bad Request: CHAT_RESTRICTED")))

    def test_deduplicates_old_and_new_rows_and_prefers_migration_mapping(self):
        old_row = SimpleNamespace(id=-5552258115, telegram_chat_id=-1005940520565)
        new_row = SimpleNamespace(id=-1005940520565, telegram_chat_id=None)
        other_row = SimpleNamespace(id=-1001111111111, telegram_chat_id=None)

        targets = _unique_group_broadcast_targets([new_row, old_row, other_row])

        self.assertEqual([target_id for target_id, _ in targets], [-1005940520565, -1001111111111])
        self.assertIs(targets[0][1], old_row)


class GroupPromotionMembershipTests(unittest.IsolatedAsyncioTestCase):
    async def test_only_confirmed_departures_are_removed_and_transient_groups_still_send(self):
        active = SimpleNamespace(
            id=-100111, telegram_chat_id=None, title="Active group",
            username="active_group", type="supergroup", is_active=True,
        )
        kicked = SimpleNamespace(
            id=-100222, telegram_chat_id=None, title="Removed group",
            username=None, type="supergroup", is_active=True,
        )
        transient = SimpleNamespace(
            id=-100333, telegram_chat_id=None, title="Temporary lookup issue",
            username=None, type="supergroup", is_active=True,
        )

        class FakeBot:
            id = 999

            async def get_chat_member(self, chat_id, user_id):
                self_check = user_id == self.id
                if not self_check:
                    raise AssertionError("membership check must target Alexa")
                if chat_id == -100333:
                    raise RuntimeError("temporary Telegram network timeout")
                status = "administrator" if chat_id == -100111 else "kicked"
                return SimpleNamespace(status=status)

        class FakeSession:
            committed = False

            async def commit(self):
                self.committed = True

        session = FakeSession()
        targets, unavailable, deferred = await _verified_group_promotion_targets(
            FakeBot(), [active, kicked, transient], session
        )

        self.assertEqual({target_id for target_id, _ in targets}, {-100111, -100333})
        self.assertTrue(active.is_active)
        self.assertFalse(kicked.is_active)
        self.assertTrue(transient.is_active)
        self.assertEqual(len(unavailable), 1)
        self.assertEqual(deferred, 1)
        self.assertTrue(session.committed)


class GroupMigrationPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_migration_updates_delivery_id_without_deleting_members_or_rekeying(self):
        fd, path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        old_id = -5552258115
        new_id = -1005940520565
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)

            async with sessions() as session:
                session.add_all([
                    Group(id=old_id, title="Old group", type="group"),
                    User(id=987654321, first_name="Member"),
                ])
                await session.flush()
                session.add(GroupMember(group_id=old_id, user_id=987654321))
                await session.flush()

                await _sync_group_migration(
                    session,
                    SimpleNamespace(migrate_to_chat_id=new_id, migrate_from_chat_id=None),
                    SimpleNamespace(id=old_id, title="Old group", username=None, type="group"),
                    await session.get(Group, old_id),
                )
                await session.commit()

                saved_group = await session.get(Group, old_id)
                saved_member = await session.scalar(
                    select(GroupMember).where(
                        GroupMember.group_id == old_id,
                        GroupMember.user_id == 987654321,
                    )
                )
                self.assertEqual(saved_group.id, old_id)
                self.assertEqual(saved_group.telegram_chat_id, new_id)
                self.assertIsNotNone(saved_member)
        finally:
            await engine.dispose()
            os.unlink(path)


if __name__ == "__main__":
    unittest.main()
