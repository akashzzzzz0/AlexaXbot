import os
import unittest
from unittest.mock import AsyncMock, patch

from bot.services import ai_chat_provider as ai


class ProviderRoutingWithoutOwnAITests(unittest.IsolatedAsyncioTestCase):
    async def test_default_gemini_model_uses_current_flash_release(self):
        self.assertEqual(ai.settings.GEMINI_MODEL, "gemini-3.8-flash")

    async def asyncSetUp(self):
        ai._provider_retry_after.clear()
        ai._provider_rate_limited_until.clear()
        ai._provider_events.clear()
        ai._provider_chain_logged = False

    async def test_legacy_own_ai_url_is_ignored_when_no_external_provider_is_configured(self):
        with (
            patch.dict(os.environ, {"ALEXA_OWN_AI_URL": "https://legacy-own-ai.example"}),
            patch.object(ai, "_cloudflare_account_id", return_value=""),
            patch.object(ai, "_cloudflare_api_token", return_value=""),
            patch.object(ai, "_gemini_api_key", return_value=""),
            patch.object(ai, "_groq_api_keys", return_value=[]),
            patch.object(ai, "_openai_api_key", return_value=""),
            patch.object(ai, "_openrouter_api_key", return_value=""),
            patch.object(ai, "get_ollama_api_key", return_value=""),
            patch.object(ai, "_env", return_value=""),
        ):
            with self.assertRaises(ai.AIProvidersUnavailable):
                await ai.ai_chat_completion([{"role": "user", "content": "Hi"}])

    async def test_external_provider_still_works_with_legacy_own_ai_url_present(self):
        gemini = AsyncMock(return_value="Gemini reply")
        with (
            patch.dict(os.environ, {"ALEXA_OWN_AI_URL": "https://legacy-own-ai.example"}),
            patch.object(ai, "_cloudflare_account_id", return_value=""),
            patch.object(ai, "_cloudflare_api_token", return_value=""),
            patch.object(ai, "_gemini_api_key", return_value="gemini-key"),
            patch.object(ai, "_gemini_chat", gemini),
            patch.object(ai, "_groq_api_keys", return_value=[]),
            patch.object(ai, "_openai_api_key", return_value=""),
            patch.object(ai, "_openrouter_api_key", return_value=""),
            patch.object(ai, "get_ollama_api_key", return_value=""),
            patch.object(ai, "_env", return_value=""),
        ):
            answer = await ai.ai_chat_completion(
                [{"role": "user", "content": "Hi"}],
                conversation_id="legacy-context-id",
            )
        self.assertEqual(answer, "Gemini reply")
        gemini.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
