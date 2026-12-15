import asyncio
import tempfile
import unittest
import aiosqlite
from pathlib import Path
from types import SimpleNamespace

from bot.services import rankings_store


def _message(group_id, user_id, name, text):
    return SimpleNamespace(
        chat=SimpleNamespace(id=group_id, type="supergroup"),
        from_user=SimpleNamespace(id=user_id, username=None, first_name=name, is_bot=False),
        text=text,
        caption=None,
        photo=None,
        document=None,
        sticker=None,
        video=None,
        audio=None,
        voice=None,
        animation=None,
        video_note=None,
        contact=None,
        location=None,
    )


class RankingsStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        rankings_store._DB_PATH = Path(self.temp_dir.name) / "rankings.sqlite3"
        rankings_store._READY = False

    def tearDown(self):
        self.temp_dir.cleanup()
        rankings_store._READY = False

    def test_rankings_are_isolated_by_group_and_period(self):
        async def scenario():
            await rankings_store.record_group_message(_message(-1001, 10, "Alpha", "hello"))
            await rankings_store.record_group_message(_message(-1001, 10, "Alpha", "again"))
            await rankings_store.record_group_message(_message(-1001, 20, "Beta", "hi"))
            await rankings_store.record_group_message(_message(-2002, 10, "Alpha", "other group"))

            today_rows, today_total = await rankings_store.get_rankings(-1001, "today")
            overall_rows, overall_total = await rankings_store.get_rankings(-1001, "overall")
            week_rows, week_total = await rankings_store.get_rankings(-1001, "week")
            other_rows, other_total = await rankings_store.get_rankings(-2002, "overall")

            self.assertEqual(today_total, 3)
            self.assertEqual(week_total, 3)
            self.assertEqual(overall_total, 3)
            self.assertEqual([row["user_id"] for row in today_rows], [10, 20])
            self.assertEqual(overall_rows[0]["message_count"], 2)
            self.assertEqual(other_total, 1)
            self.assertEqual(other_rows[0]["user_id"], 10)

            recap = await rankings_store.get_recap_messages(-1001, "today")
            self.assertEqual(len(recap), 3)
            self.assertEqual(recap[0][1], "hello")

        asyncio.run(scenario())

    def test_tenth_message_triggers_one_time_welcome_and_counts_continue(self):
        async def scenario():
            notices = []
            for number in range(1, 12):
                notices.append(await rankings_store.record_group_message(
                    _message(-1001, 42, "New Member", f"message {number}")
                ))

            self.assertEqual(notices, [False] * 9 + [True, False])
            rows, total = await rankings_store.get_rankings(-1001, "overall")
            self.assertEqual(total, 11)
            self.assertEqual(rows[0]["message_count"], 11)

        asyncio.run(scenario())

    def test_existing_tracked_members_do_not_receive_new_feature_welcome(self):
        async def scenario():
            async with aiosqlite.connect(rankings_store._DB_PATH) as db:
                await db.execute("""
                    CREATE TABLE ranking_totals (
                        group_id INTEGER NOT NULL,
                        user_id INTEGER NOT NULL,
                        username TEXT,
                        first_name TEXT NOT NULL,
                        message_count INTEGER NOT NULL DEFAULT 0,
                        PRIMARY KEY (group_id, user_id)
                    )
                """)
                await db.execute(
                    "INSERT INTO ranking_totals VALUES(?,?,?,?,?)",
                    (-1001, 77, None, "Existing Member", 12),
                )
                await db.commit()

            rankings_store._READY = False
            should_announce = await rankings_store.record_group_message(
                _message(-1001, 77, "Existing Member", "one more")
            )
            self.assertFalse(should_announce)
            rows, total = await rankings_store.get_rankings(-1001, "overall")
            self.assertEqual(total, 13)
            self.assertEqual(rows[0]["message_count"], 13)

        asyncio.run(scenario())

    def test_rankings_ignore_bot_and_slash_command_messages(self):
        async def scenario():
            bot_message = _message(-1001, 99, "Bot", "hello")
            bot_message.from_user.is_bot = True
            await rankings_store.record_group_message(bot_message)
            await rankings_store.record_group_message(_message(-1001, 10, "Alpha", "/rankings"))

            rows, total = await rankings_store.get_rankings(-1001, "overall")
            self.assertEqual(rows, [])
            self.assertEqual(total, 0)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
