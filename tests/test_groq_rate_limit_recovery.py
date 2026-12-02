import unittest
from unittest.mock import AsyncMock, patch

from bot.services import ai_chat_provider as ai


class ProviderRetryWithoutCooldownTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_groq_style_provider_is_retried_on_next_message(self):
        gemini = AsyncMock(side_effect=[RuntimeError("temporary provider failure"), "Recovered reply"])
        with (
            patch.object(ai, "_cloudflare_accounts", return_value=[]),
            patch.object(ai, "_gemini_api_key", return_value="gemini-key"),
            patch.object(ai, "_gemini_chat", gemini),
            patch.object(ai, "_groq_api_keys", return_value=[]),
            patch.object(ai, "_openai_api_key", return_value=""),
            patch.object(ai, "get_ollama_api_key", return_value=""),
            patch.object(ai, "_env", return_value=""),
        ):
            with self.assertRaises(ai.AIProvidersUnavailable):
                await ai.ai_chat_completion([{"role": "user", "content": "first"}])
            answer = await ai.ai_chat_completion([{"role": "user", "content": "second"}])

        self.assertEqual(answer, "Recovered reply")
        self.assertEqual(gemini.await_count, 2)
        self.assertFalse(hasattr(ai, "_provider_retry_after"))
        self.assertFalse(hasattr(ai, "_provider_rate_limited_until"))
        self.assertFalse(hasattr(ai, "_persist_provider_cooldown"))


if __name__ == "__main__":
    unittest.main()
