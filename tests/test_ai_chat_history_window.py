import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot.handlers import ai_chat


class AlexaChatHistoryWindowTests(unittest.TestCase):
    def test_memory_window_is_twenty_messages(self):
        self.assertEqual(ai_chat._HISTORY_LIMIT, 20)
        history = ai_chat._conversations[(987654, 123456)]
        self.assertEqual(history.maxlen, 20)

    def test_persistent_history_keeps_only_latest_twenty_messages_per_sender(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "history.db"
            with (
                patch.object(ai_chat, "_HISTORY_DB", database),
                patch.object(ai_chat, "_history_initialized", False),
            ):
                for index in range(12):
                    ai_chat._history_db_save(
                        -100123, 456, f"user-{index}", f"reply-{index}"
                    )

                history = ai_chat._history_db_load(-100123, 456)
                self.assertEqual(len(history), 20)
                self.assertEqual(history[0], ("user", "user-2"))
                self.assertEqual(history[-1], ("model", "reply-11"))

                # Another group/user pair must retain an independent history.
                self.assertEqual(ai_chat._history_db_load(-100999, 456), [])


if __name__ == "__main__":
    unittest.main()
