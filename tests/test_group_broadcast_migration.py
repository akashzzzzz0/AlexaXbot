"""Regression tests for Telegram group migration during owner broadcasts."""
import unittest
from types import SimpleNamespace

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


if __name__ == "__main__":
    unittest.main()
