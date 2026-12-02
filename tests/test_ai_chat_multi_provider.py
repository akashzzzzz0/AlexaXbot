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
            "ZAI_API_KEY": "zai",
            "HF_TOKEN": "hf",
            "SAMBANOVA_API_KEY": "samba",
            "TOGETHER_API_KEY": "together",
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
            patch.object(ai, "_zai_chat", mocks["zai"]),
            patch.object(ai, "_openrouter_chat", mocks["openrouter"]),
            patch.object(ai, "_huggingface_chat", mocks["huggingface"]),
            patch.object(ai, "_sambanova_chat", mocks["sambanova"]),
            patch.object(ai, "_together_chat", mocks["together"]),
        ]
        for item in patches:
            item.start()
        return patches

    def _mocks(self):
        return {
            name: AsyncMock(side_effect=RuntimeError(name + " unavailable"))
            for name in (
                "cloudflare", "gemini", "groq", "openai", "ollama",
                "zai", "openrouter", "huggingface", "sambanova", "together",
            )
        }

    async def test_primary_failure_falls_through_to_reserve_in_same_turn(self):
        mocks = self._mocks()
        mocks["zai"].side_effect = None
        mocks["zai"].return_value = "Reserve reply"
        patches = self._configure_ten(mocks)
        try:
            answer = await ai.ai_chat_completion([{"role": "user", "content": "first"}])
            self.assertEqual(answer, "Reserve reply")
            for name in ("cloudflare", "gemini", "groq", "openai", "ollama"):
                mocks[name].assert_awaited_once()
            mocks["zai"].assert_awaited_once()
            for name in ("openrouter", "huggingface", "sambanova", "together"):
                mocks[name].assert_not_awaited()
        finally:
            for item in reversed(patches):
                item.stop()

    async def test_reserve_stays_active_until_primary_recovers_then_returns_to_primary(self):
        mocks = self._mocks()
        mocks["zai"].side_effect = None
        mocks["zai"].return_value = "Reserve reply"
        patches = self._configure_ten(mocks)
        try:
            first = await ai.ai_chat_completion([{"role": "user", "content": "first"}])
            self.assertEqual(first, "Reserve reply")
            second = await ai.ai_chat_completion([{"role": "user", "content": "second"}])
            self.assertEqual(second, "Reserve reply")

            for name in ("cloudflare", "gemini", "groq", "openai", "ollama",
                         "zai", "openrouter", "huggingface", "sambanova", "together"):
                mocks[name].reset_mock()
            ai._provider_retry_after["cloudflare"] = 0
            ai._provider_rate_limited_until["cloudflare"] = 0
            mocks["cloudflare"].side_effect = None
            mocks["cloudflare"].return_value = "Primary recovered"
            third = await ai.ai_chat_completion([{"role": "user", "content": "third"}])
            self.assertEqual(third, "Primary recovered")
            mocks["cloudflare"].assert_awaited_once()
            mocks["zai"].assert_not_awaited()
        finally:
            for item in reversed(patches):
                item.stop()


    async def test_active_cooldowns_skip_unavailable_providers_without_retrying(self):
        mocks = self._mocks()
        patches = self._configure_ten(mocks)
        try:
            future = __import__("time").monotonic() + 86400
            configured = ("cloudflare", "gemini", "groq_key_1", "openai", "ollama",
                          "zai", "openrouter", "huggingface", "sambanova", "together")
            for name in configured:
                ai._provider_retry_after[name] = future

            with self.assertRaisesRegex(ai.AIProvidersUnavailable, "all_chat_providers_cooling_down"):
                await ai.ai_chat_completion([{"role": "user", "content": "hello"}])

            for mock in mocks.values():
                mock.assert_not_awaited()
        finally:
            for item in reversed(patches):
                item.stop()

    async def test_cooled_primary_is_skipped_and_next_healthy_provider_answers(self):
        mocks = self._mocks()
        mocks["gemini"].side_effect = None
        mocks["gemini"].return_value = "Gemini recovered reply"
        patches = self._configure_ten(mocks)
        try:
            ai._provider_retry_after["cloudflare"] = __import__("time").monotonic() + 3600
            answer = await ai.ai_chat_completion([{"role": "user", "content": "hello"}])
            self.assertEqual(answer, "Gemini recovered reply")
            mocks["cloudflare"].assert_not_awaited()
            mocks["gemini"].assert_awaited_once()
        finally:
            for item in reversed(patches):
                item.stop()

    async def test_compatible_parser_accepts_text_block_arrays(self):
        data = {"choices": [{"message": {"content": [{"type": "text", "text": "Alexa "}, {"type": "text", "text": "reply"}]}}]}
        self.assertEqual(ai._chat_completion_answer(data, "zai"), "Alexa reply")

    async def test_compatible_parser_reports_safe_structure_when_empty(self):
        data = {
            "model": "sample/free-model",
            "provider": "SampleProvider",
            "usage": {
                "completion_tokens": 500,
                "completion_tokens_details": {"reasoning_tokens": 500},
            },
            "choices": [{
                "message": {"content": None, "reasoning_content": "must not be logged"},
                "finish_reason": "length",
            }],
        }
        with self.assertRaisesRegex(
            RuntimeError,
            r"zai_empty_response:.*finish_reason=length.*reasoning_tokens=500",
        ):
            ai._chat_completion_answer(data, "zai")

    async def test_compatible_parser_surfaces_openrouter_embedded_error(self):
        data = {
            "choices": [{
                "message": {"content": None},
                "error": {
                    "code": 429,
                    "message": "provider rate limited",
                    "metadata": {"error_type": "rate_limit_exceeded"},
                },
            }]
        }
        with self.assertRaisesRegex(
            RuntimeError,
            r"openrouter_api_error:code=429;type=rate_limit_exceeded",
        ):
            ai._chat_completion_answer(data, "openrouter")

    async def test_compatible_parser_surfaces_top_level_openrouter_error(self):
        data = {
            "error": {
                "code": 502,
                "message": "upstream unavailable",
                "metadata": {"error_type": "provider_unavailable"},
            },
            "choices": [],
        }
        with self.assertRaisesRegex(
            RuntimeError,
            r"openrouter_api_error:code=502;type=provider_unavailable",
        ):
            ai._chat_completion_answer(data, "openrouter")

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


    async def test_epoch_millisecond_reset_header_is_converted_to_seconds(self):
        now = 1_795_910_000.0
        response = httpx.Response(
            429,
            headers={"Retry-After": str((now + 45) * 1000)},
            request=httpx.Request("POST", "https://provider.example"),
        )
        exc = httpx.HTTPStatusError("rate limited", request=response.request, response=response)
        with patch.object(ai.time, "time", return_value=now):
            self.assertEqual(ai._provider_cooldown_seconds("cloudflare", exc), 45.0)

    async def test_epoch_seconds_reset_header_is_converted_to_duration(self):
        now = 1_795_910_000.0
        response = httpx.Response(
            429,
            headers={"Retry-After": str(now + 25)},
            request=httpx.Request("POST", "https://provider.example"),
        )
        exc = httpx.HTTPStatusError("rate limited", request=response.request, response=response)
        with patch.object(ai.time, "time", return_value=now):
            self.assertEqual(ai._provider_cooldown_seconds("gemini", exc), 25.0)

    async def test_openrouter_daily_free_model_quota_uses_bounded_recheck(self):
        response = httpx.Response(
            429,
            request=httpx.Request("POST", "https://provider.example"),
            text='{"error":{"message":"Rate limit exceeded: free-models-per-day"}}',
        )
        exc = httpx.HTTPStatusError("OpenRouter HTTP 429: free-models-per-day", request=response.request, response=response)
        self.assertEqual(
            ai._provider_cooldown_seconds("openrouter", exc),
            86400.0,
        )

    async def test_openai_429_no_credits_uses_billing_recheck(self):
        response = httpx.Response(
            429,
            request=httpx.Request("POST", "https://provider.example"),
            text='{"error":{"message":"You have no credits remaining. Add credits to continue"}}',
        )
        exc = httpx.HTTPStatusError("OpenAI chat HTTP 429: no credits remaining", request=response.request, response=response)
        self.assertEqual(
            ai._provider_cooldown_seconds("openai", exc),
            ai._PROVIDER_BILLING_RECHECK,
        )

    async def test_cloudflare_daily_allocation_429_uses_quota_recheck(self):
        response = httpx.Response(
            429,
            request=httpx.Request("POST", "https://provider.example"),
            text='{"errors":[{"message":"used up your daily free allocation of 10,000 neurons"}]}',
        )
        exc = httpx.HTTPStatusError("Cloudflare HTTP 429: daily free allocation", request=response.request, response=response)
        self.assertEqual(
            ai._provider_cooldown_seconds("cloudflare", exc),
            86400.0,
        )

    async def test_daily_quota_prefers_explicit_provider_reset_header(self):
        response = httpx.Response(
            429,
            headers={"Retry-After": "7200"},
            request=httpx.Request("POST", "https://provider.example"),
            text='{"errors":[{"message":"daily free allocation exhausted"}]}',
        )
        exc = httpx.HTTPStatusError(
            "Cloudflare HTTP 429: daily free allocation",
            request=response.request,
            response=response,
        )
        self.assertEqual(ai._provider_cooldown_seconds("cloudflare", exc), 7200.0)

    async def test_non_daily_resource_exhausted_uses_short_rate_limit_retry(self):
        response = httpx.Response(
            429,
            request=httpx.Request("POST", "https://provider.example"),
            text='{"error":{"message":"RESOURCE_EXHAUSTED: per-minute request limit"}}',
        )
        exc = httpx.HTTPStatusError(
            "Gemini HTTP 429: RESOURCE_EXHAUSTED",
            request=response.request,
            response=response,
        )
        self.assertEqual(
            ai._provider_cooldown_seconds("gemini", exc),
            ai._PROVIDER_429_COOLDOWN,
        )

    async def test_zai_temporary_overload_retries_quickly(self):
        response = httpx.Response(
            429,
            request=httpx.Request("POST", "https://provider.example"),
            text='{"error":{"code":"1305","message":"The service may be temporarily overloaded"}}',
        )
        exc = httpx.HTTPStatusError("zai HTTP 429: temporarily overloaded", request=response.request, response=response)
        self.assertEqual(
            ai._provider_cooldown_seconds("zai", exc),
            ai._PROVIDER_429_COOLDOWN,
        )

    async def test_provider_reset_delay_is_capped(self):
        response = httpx.Response(
            429,
            headers={"Retry-After": "90000"},
            request=httpx.Request("POST", "https://provider.example"),
        )
        exc = httpx.HTTPStatusError("rate limited", request=response.request, response=response)
        self.assertEqual(
            ai._provider_cooldown_seconds("cloudflare", exc),
            ai._PROVIDER_MAX_COOLDOWN,
        )


if __name__ == "__main__":
    unittest.main()


if __name__ == "__main__":
    unittest.main()


class CloudflareMultiAccountTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        ai._provider_retry_after.clear()
        ai._provider_rate_limited_until.clear()
        ai._provider_chain_logged = False
        ai._provider_state_loaded = True
        self.patches = [
            patch.object(ai, "_load_persisted_provider_cooldowns", new=AsyncMock()),
            patch.object(ai, "_persist_provider_cooldown", new=AsyncMock()),
            patch.object(ai, "_clear_persisted_provider_cooldown", new=AsyncMock()),
        ]
        for item in self.patches:
            item.start()

    async def asyncTearDown(self):
        for item in reversed(self.patches):
            item.stop()

    async def test_second_cloudflare_account_is_used_after_first_fails(self):
        calls = []
        async def cloudflare(*args, account_id=None, api_token=None, **kwargs):
            calls.append((account_id, api_token))
            if account_id == "account-one":
                raise RuntimeError("first account unavailable")
            return "Second account reply"

        with (
            patch.object(ai, "_cloudflare_accounts", return_value=[("account-one", "token-one"), ("account-two", "token-two")]),
            patch.object(ai, "_cloudflare_chat", side_effect=cloudflare),
            patch.object(ai, "_gemini_api_key", return_value=""),
            patch.object(ai, "_groq_api_keys", return_value=[]),
            patch.object(ai, "_openai_api_key", return_value=""),
            patch.object(ai, "get_ollama_api_key", return_value=""),
            patch.object(ai, "_env", return_value=""),
        ):
            answer = await ai.ai_chat_completion([{"role": "user", "content": "hello"}])

        self.assertEqual(answer, "Second account reply")
        self.assertEqual(calls, [("account-one", "token-one"), ("account-two", "token-two")])
        self.assertIn("cloudflare", ai._provider_retry_after)
        self.assertNotIn("cloudflare_account_2", ai._provider_retry_after)

    async def test_cloudflare_accounts_deduplicate_and_require_complete_pairs(self):
        with (
            patch.object(ai, "_cloudflare_account_id", return_value="account-one"),
            patch.object(ai, "_cloudflare_api_token", return_value="token-one"),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_2", "account-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_2", "", create=True),
        ):
            self.assertEqual(ai._cloudflare_accounts(), [("account-one", "token-one")])

