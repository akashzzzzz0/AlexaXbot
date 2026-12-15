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
    _unique_group_broadcast_targets,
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

    def test_deduplicates_old_and_new_rows_and_prefers_migration_mapping(self):
        old_row = SimpleNamespace(id=-5552258115, telegram_chat_id=-1005940520565)
        new_row = SimpleNamespace(id=-1005940520565, telegram_chat_id=None)
        other_row = SimpleNamespace(id=-1001111111111, telegram_chat_id=None)

        targets = _unique_group_broadcast_targets([new_row, old_row, other_row])

        self.assertEqual([target_id for target_id, _ in targets], [-1005940520565, -1001111111111])
        self.assertIs(targets[0][1], old_row)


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
