import unittest
from unittest.mock import AsyncMock, patch

from bot.services import ai_chat_provider


class AlexaOwnAIFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        ai_chat_provider._provider_retry_after.clear()
        ai_chat_provider._provider_rate_limited_until.clear()
        ai_chat_provider._provider_events.clear()
        # Isolate the tests from any real API keys in the CI environment.
        for target, value in (
            ("_cloudflare_account_id", ""),
            ("_cloudflare_api_token", ""),
            ("_gemini_api_key", ""),
            ("_groq_api_keys", []),
            ("_openai_api_key", ""),
            ("_openrouter_api_key", ""),
            ("_env", ""),
        ):
            patcher = patch.object(ai_chat_provider, target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_uses_only_alexa_own_ai(self):
        own = AsyncMock(return_value="Alexa Own AI reply")
        external = AsyncMock(return_value="External reply")
        with (
            patch.object(ai_chat_provider, "_own_ai_url", return_value="https://own-ai.example/v1/chat/completions"),
            patch.object(ai_chat_provider, "_own_ai_chat", own),
            patch.object(ai_chat_provider, "_gemini_chat", external),
            patch.object(ai_chat_provider, "_groq_chat", external),
            patch.object(ai_chat_provider, "_xai_chat", external),
            patch.object(ai_chat_provider, "_openai_chat", external),
            patch.object(ai_chat_provider, "_openrouter_chat", external),
        ):
            answer = await ai_chat_provider.ai_chat_completion(
                [{"role": "user", "content": "Hi"}],
                conversation_id="-100123:456",
            )
        self.assertEqual(answer, "Alexa Own AI reply")
        own.assert_awaited_once()
        self.assertEqual(own.await_args.kwargs["conversation_id"], "-100123:456")
        external.assert_not_awaited()

    async def test_nonempty_own_ai_reply_is_accepted_even_if_finish_reason_is_fallback(self):
        response = type("Response", (), {
            "status_code": 200,
            "json": lambda self: {"choices": [{
                "finish_reason": "fallback",
                "message": {"role": "assistant", "content": "Haan bolo, sun rahi hoon."},
            }]},
        })()
        client = AsyncMock()
        client.__aenter__.return_value.post = AsyncMock(return_value=response)
        with (
            patch.object(ai_chat_provider, "_own_ai_url", return_value="https://own-ai.example/v1/chat/completions"),
            patch("bot.services.ai_chat_provider.httpx.AsyncClient", return_value=client),
        ):
            answer = await ai_chat_provider._own_ai_chat(
                [{"role": "user", "content": "Bool lyy"}]
            )
        self.assertEqual(answer, "Haan bolo, sun rahi hoon.")

    async def test_does_not_call_any_external_provider_when_own_ai_is_missing(self):
        own = AsyncMock()
        external = AsyncMock()
        with (
            patch.object(ai_chat_provider, "_own_ai_url", return_value=""),
            patch.object(ai_chat_provider, "_own_ai_chat", own),
            patch.object(ai_chat_provider, "_gemini_chat", external),
            patch.object(ai_chat_provider, "_groq_chat", external),
            patch.object(ai_chat_provider, "_xai_chat", external),
            patch.object(ai_chat_provider, "_openai_chat", external),
            patch.object(ai_chat_provider, "_openrouter_chat", external),
        ):
            with self.assertRaises(ai_chat_provider.AIProvidersUnavailable):
                await ai_chat_provider.ai_chat_completion(
                    [{"role": "user", "content": "Hi"}]
                )
        own.assert_not_awaited()
        external.assert_not_awaited()

    async def test_own_ai_error_does_not_trigger_external_fallback(self):
        own = AsyncMock(side_effect=RuntimeError("offline"))
        external = AsyncMock(return_value="External reply")
        with (
            patch.object(ai_chat_provider, "_own_ai_url", return_value="https://own-ai.example/v1/chat/completions"),
            patch.object(ai_chat_provider, "_own_ai_chat", own),
            patch.object(ai_chat_provider, "_gemini_chat", external),
            patch.object(ai_chat_provider, "_groq_chat", external),
        ):
            with self.assertRaises(ai_chat_provider.AIProvidersUnavailable):
                await ai_chat_provider.ai_chat_completion(
                    [{"role": "user", "content": "Hello"}]
                )
        external.assert_not_awaited()

    async def test_no_provider_quota_events_are_emitted(self):
        self.assertEqual(ai_chat_provider.drain_provider_events(), [])


if __name__ == "__main__":
    unittest.main()
