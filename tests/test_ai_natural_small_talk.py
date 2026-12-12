"""Regression coverage for natural Alexa small-talk responses."""
import asyncio
import unittest
from collections import deque
from unittest.mock import AsyncMock, patch

from bot.handlers import ai_chat


class AlexaNaturalSmallTalkTests(unittest.TestCase):
    def test_how_are_you_prompt_avoids_meta_character_introductions(self):
        async def scenario():
            with patch(
                "bot.handlers.ai_chat.ai_chat_completion",
                new_callable=AsyncMock,
                return_value="Main theek hoon, tum sunao?",
            ) as completion:
                answer = await ai_chat._ask_ai(
                    "Kese ho Alexa?",
                    deque(),
                    conversation_id="test:natural-small-talk",
                )
            self.assertEqual(answer, "Main theek hoon, tum sunao?")
            system = completion.await_args.kwargs["system"]
            self.assertIn("For casual social questions", system)
            self.assertIn("Do not describe yourself as a cheerful character", system)
            self.assertIn("Do not invent a real-world activity", system)
            self.assertIn("answer truthfully", system)

        asyncio.run(scenario())

    def test_roman_urdu_how_are_you_is_treated_as_a_question(self):
        for message in ("Kese ho?", "Kaisi ho Alexa?", "Kya haal hai?"):
            with self.subTest(message=message):
                self.assertEqual(ai_chat._classify_social_intent(message), "question")


if __name__ == "__main__":
    unittest.main()
