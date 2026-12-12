"""Regression tests for committing only Telegram-delivered AI turns."""
import asyncio
import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from bot.handlers import ai_chat


class AlexaDeliveredHistoryTests(unittest.TestCase):
    def _message(self, reply):
        return SimpleNamespace(
            chat=SimpleNamespace(id=-100123),
            from_user=SimpleNamespace(id=456),
            reply=reply,
        )

    def test_failed_telegram_send_does_not_enter_conversation_memory(self):
        async def scenario():
            history = deque(maxlen=20)
            reply = AsyncMock(side_effect=RuntimeError("Telegram send failed"))
            message = self._message(reply)
            with patch("bot.handlers.ai_chat._history_db_save") as save:
                with self.assertRaisesRegex(RuntimeError, "Telegram send failed"):
                    await ai_chat._send_reply_and_record_turn(
                        message, history, "Kese ho?", "Main theek hoon.", "Main theek hoon."
                    )
            self.assertEqual(list(history), [])
            save.assert_not_called()

        asyncio.run(scenario())

    def test_successful_telegram_send_is_then_saved_as_the_delivered_turn(self):
        async def scenario():
            history = deque(maxlen=20)
            reply = AsyncMock(return_value=SimpleNamespace(message_id=99))
            message = self._message(reply)
            with patch("bot.handlers.ai_chat._history_db_save") as save:
                await ai_chat._send_reply_and_record_turn(
                    message, history, "Kese ho?", "Main theek hoon.", "Main theek hoon."
                )
                await asyncio.sleep(0)
            reply.assert_awaited_once_with("Main theek hoon.", parse_mode="HTML")
            self.assertEqual(
                list(history),
                [("user", "Kese ho?"), ("model", "Main theek hoon.")],
            )
            save.assert_called_once_with(
                -100123, 456, "Kese ho?", "Main theek hoon."
            )

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
