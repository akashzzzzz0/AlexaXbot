import unittest

import httpx
from unittest.mock import AsyncMock, patch

from bot.services import ai_chat_provider as ai


class MultiProviderFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        ai._provider_retry_after.clear()
        ai._provider_rate_limited_until.clear()
        ai._provider_events.clear()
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

    async def test_provider_order_and_fallback(self):
        names = [
            "_cloudflare_chat", "_gemini_chat", "_groq_chat", "_openai_chat",
            "_together_chat", "_openrouter_chat", "_huggingface_chat",
            "_cohere_chat", "_fireworks_chat", "_deepseek_chat",
            "_perplexity_chat", "_sambanova_chat", "_zai_chat",
            "ollama_chat", "_anthropic_chat",
        ]
        providers = {
            name: AsyncMock(side_effect=RuntimeError("temporary failure"))
            for name in names
        }
        entered = []

        def fail_until_anthropic(*args, _name, **kwargs):
            entered.append(_name)
            if _name == "_anthropic_chat":
                return "Anthropic answer"
            raise RuntimeError("temporary failure")

        patches = [
            patch.object(ai, "_cloudflare_account_id", return_value="account"),
            patch.object(ai, "_cloudflare_api_token", return_value="token"),
            patch.object(ai, "_gemini_api_key", return_value="gemini"),
            patch.object(ai, "_groq_api_keys", return_value=["groq"]),
            patch.object(ai, "_openai_api_key", return_value="openai"),
            patch.object(ai, "_openrouter_api_key", return_value="router"),
            patch.object(ai, "get_ollama_api_key", return_value="ollama"),
            patch.object(ai, "_env", side_effect=lambda key, default="": {
                "TOGETHER_API_KEY": "together", "HF_TOKEN": "hf",
                "COHERE_API_KEY": "cohere", "FIREWORKS_API_KEY": "fireworks",
                "DEEPSEEK_API_KEY": "deepseek", "PERPLEXITY_API_KEY": "perplexity",
                "SAMBANOVA_API_KEY": "samba", "ZAI_API_KEY": "zai",
                "ANTHROPIC_API_KEY": "anthropic",
            }.get(key, default)),
        ]
        patches.extend(patch.object(ai, name, providers[name]) for name in names)
        for item in patches:
            item.start()
        try:
            for name in names:
                providers[name].side_effect = (
                    lambda *args, _name=name, **kwargs: fail_until_anthropic(
                        *args, _name=_name, **kwargs
                    )
                )
            answer = await ai.ai_chat_completion([{"role": "user", "content": "Hi"}])
        finally:
            for item in reversed(patches):
                item.stop()

        self.assertEqual(answer, "Anthropic answer")
        self.assertEqual(entered, names)
        self.assertTrue(all(providers[name].await_count == 1 for name in names))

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

    async def test_missing_keys_skip_optional_providers(self):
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
