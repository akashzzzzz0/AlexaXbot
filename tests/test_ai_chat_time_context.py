"""Time-related messages are routed through the language model, not canned replies."""
import asyncio
import unittest
from collections import deque
from unittest.mock import AsyncMock, patch

from bot.handlers import ai_chat


class AlexaTimeQuestionRoutingTests(unittest.TestCase):
    def test_time_question_is_sent_to_provider_with_creative_chat_config(self):
        async def scenario():
            answer_text = "India mein abhi 8:30 PM hai."
            with patch.object(ai_chat, "ai_chat_completion", AsyncMock(return_value=answer_text)) as provider:
                answer = await ai_chat._ask_ai(
                    "India me kya time hai?", deque(), conversation_id="test:time"
                )
            self.assertEqual(answer, answer_text)
            self.assertEqual(
                provider.await_args.args[0][-1],
                {"role": "user", "content": "India me kya time hai?"},
            )
            self.assertEqual(provider.await_args.kwargs["temperature"], 0.9)
            self.assertIn(
                "Answer factual questions directly and honestly",
                provider.await_args.kwargs["system"],
            )
        asyncio.run(scenario())

    def test_short_time_followup_uses_the_last_ten_turns(self):
        history = []
        for index in range(5):
            history.extend([
                ("user", f"Earlier topic {index}"),
                ("model", f"Earlier reply {index}"),
            ])
        history.extend([
            ("user", "India me kya time hai?"),
            ("model", "India mein abhi 8:30 PM hai."),
        ])
        context = ai_chat._conversation_context_instruction("Time btao", history)
        self.assertIn("Previous sender message: India me kya time hai?", context)
        self.assertIn("Previous Alexa reply: India mein abhi 8:30 PM hai.", context)

    def test_deterministic_reply_engine_is_removed(self):
        self.assertFalse(hasattr(ai_chat, "_deterministic_context_reply"))


if __name__ == "__main__":
    unittest.main()
