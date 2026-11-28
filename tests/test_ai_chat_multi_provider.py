import unittest
from unittest.mock import AsyncMock, patch

import httpx

from bot.services import ai_chat_provider as ai


class MultiProviderFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        ai._provider_retry_after.clear()
        ai._provider_rate_limited_until.clear()
        ai._provider_events.clear()
        ai._provider_chain_logged = False
        ai._provider_state_loaded = True
        self.persistence_patches = [
            patch.object(ai, "_load_persisted_provider_cooldowns", new=AsyncMock()),
            patch.object(ai, "_persist_provider_cooldown", new=AsyncMock()),
            patch.object(ai, "_clear_persisted_provider_cooldown", new=AsyncMock()),
        ]
        for item in self.persistence_patches:
            item.start()

    async def asyncTearDown(self):
        for item in reversed(self.persistence_patches):
            item.stop()

    def _configure_ten(self, mocks):
        credentials = {
            "TOGETHER_API_KEY": "together",
            "HF_TOKEN": "hf",
            "COHERE_API_KEY": "cohere",
            "FIREWORKS_API_KEY": "fireworks",
        }
        patches = [
            patch.object(ai, "_cloudflare_account_id", return_value="account"),
            patch.object(ai, "_cloudflare_api_token", return_value="cloudflare-token"),
            patch.object(ai, "_gemini_api_key", return_value="gemini-token"),
            patch.object(ai, "_groq_api_keys", return_value=["groq-token"]),
            patch.object(ai, "_openai_api_key", return_value="openai-token"),
            patch.object(ai, "get_ollama_api_key", return_value="ollama-token"),
            patch.object(ai, "_openrouter_api_key", return_value="openrouter-token"),
            patch.object(ai, "_env", side_effect=lambda key, default="": credentials.get(key, default)),
            patch.object(ai, "_cloudflare_chat", mocks["cloudflare"]),
            patch.object(ai, "_gemini_chat", mocks["gemini"]),
            patch.object(ai, "_groq_chat", mocks["groq"]),
            patch.object(ai, "_openai_chat", mocks["openai"]),
            patch.object(ai, "ollama_chat", mocks["ollama"]),
            patch.object(ai, "_together_chat", mocks["together"]),
            patch.object(ai, "_openrouter_chat", mocks["openrouter"]),
            patch.object(ai, "_huggingface_chat", mocks["huggingface"]),
            patch.object(ai, "_cohere_chat", mocks["cohere"]),
            patch.object(ai, "_fireworks_chat", mocks["fireworks"]),
        ]
        for item in patches:
            item.start()
        return patches

    def _mocks(self):
        return {
            name: AsyncMock(side_effect=RuntimeError(name + " unavailable"))
            for name in (
                "cloudflare", "gemini", "groq", "openai", "ollama",
                "together", "openrouter", "huggingface", "cohere", "fireworks",
            )
        }

    async def test_primary_failure_is_silent_for_that_turn_then_next_turn_uses_reserve(self):
        mocks = self._mocks()
        mocks["together"].side_effect = None
        mocks["together"].return_value = "Reserve reply"
        patches = self._configure_ten(mocks)
        try:
            with self.assertRaises(ai.AIProvidersUnavailable):
                await ai.ai_chat_completion([{"role": "user", "content": "first"}])

            for name in ("cloudflare", "gemini", "groq", "openai", "ollama"):
                mocks[name].assert_awaited_once()
            for name in ("together", "openrouter", "huggingface", "cohere", "fireworks"):
                mocks[name].assert_not_awaited()

            second = await ai.ai_chat_completion([{"role": "user", "content": "second"}])
            self.assertEqual(second, "Reserve reply")
            for name in ("cloudflare", "gemini", "groq", "openai", "ollama"):
                mocks[name].assert_awaited_once()
            mocks["together"].assert_awaited_once()
            for name in ("openrouter", "huggingface", "cohere", "fireworks"):
                mocks[name].assert_not_awaited()
        finally:
            for item in reversed(patches):
                item.stop()

    async def test_reserve_stays_active_until_primary_recovers_then_returns_to_primary(self):
        mocks = self._mocks()
        mocks["together"].side_effect = None
        mocks["together"].return_value = "Reserve reply"
        patches = self._configure_ten(mocks)
        try:
            with self.assertRaises(ai.AIProvidersUnavailable):
                await ai.ai_chat_completion([{"role": "user", "content": "first"}])

            second = await ai.ai_chat_completion([{"role": "user", "content": "second"}])
            self.assertEqual(second, "Reserve reply")
            for name in ("cloudflare", "gemini", "groq", "openai", "ollama"):
                mocks[name].assert_awaited_once()

            for name in ("cloudflare", "gemini", "groq", "openai", "ollama",
                         "together", "openrouter", "huggingface", "cohere", "fireworks"):
                mocks[name].reset_mock()
            ai._provider_retry_after["cloudflare"] = 0
            mocks["cloudflare"].side_effect = None
            mocks["cloudflare"].return_value = "Primary recovered"
            third = await ai.ai_chat_completion([{"role": "user", "content": "third"}])
            self.assertEqual(third, "Primary recovered")
            mocks["cloudflare"].assert_awaited_once()
            mocks["together"].assert_not_awaited()
        finally:
            for item in reversed(patches):
                item.stop()

    async def test_bare_429_uses_short_rate_limit_cooldown(self):
        response = httpx.Response(429, request=httpx.Request("POST", "https://provider.example"))
        exc = httpx.HTTPStatusError("rate limited", request=response.request, response=response)
        self.assertEqual(ai._provider_cooldown_seconds("cloudflare", exc), ai._PROVIDER_429_COOLDOWN)

    async def test_402_keeps_billing_cooldown(self):
        response = httpx.Response(402, request=httpx.Request("POST", "https://provider.example"))
        exc = httpx.HTTPStatusError("payment required", request=response.request, response=response)
        self.assertEqual(ai._provider_cooldown_seconds("openai", exc), ai._PROVIDER_402_COOLDOWN)

    async def test_429_retry_after_header_is_respected(self):
        response = httpx.Response(
            429,
            headers={"Retry-After": "37"},
            request=httpx.Request("POST", "https://provider.example"),
        )
        exc = httpx.HTTPStatusError("rate limited", request=response.request, response=response)
        self.assertEqual(ai._provider_cooldown_seconds("gemini", exc), 37.0)

    async def test_missing_keys_skip_unconfigured_providers(self):
        with (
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


if __name__ == "__main__":
    unittest.main()
