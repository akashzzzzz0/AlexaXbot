import unittest
from unittest.mock import AsyncMock, patch

import httpx

from bot.services import ai_chat_provider as ai


class MultiProviderFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        ai._provider_events.clear()
        ai._provider_chain_logged = False
        ai._provider_rotation_index = 0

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
            mocks["cloudflare"].side_effect = None
            mocks["cloudflare"].return_value = "Primary recovered"
            mocks["zai"].side_effect = RuntimeError("reserve unavailable after recovery")
            third = await ai.ai_chat_completion([{"role": "user", "content": "third"}])
            self.assertEqual(third, "Primary recovered")
            mocks["cloudflare"].assert_awaited_once()
            # A recovered primary must short-circuit the reserve chain.
            mocks["zai"].assert_not_awaited()
        finally:
            for item in reversed(patches):
                item.stop()




    async def test_failed_provider_is_retried_on_the_next_message_without_cooldown(self):
        first = AsyncMock(side_effect=[RuntimeError("temporary failure"), "Recovered reply"])
        with (
            patch.object(ai, "_cloudflare_accounts", return_value=[("account-one", "token-one")]),
            patch.object(ai, "_cloudflare_chat", first),
            patch.object(ai, "_gemini_api_key", return_value=""),
            patch.object(ai, "_groq_api_keys", return_value=[]),
            patch.object(ai, "_openai_api_key", return_value=""),
            patch.object(ai, "get_ollama_api_key", return_value=""),
            patch.object(ai, "_env", return_value=""),
        ):
            with self.assertRaises(ai.AIProvidersUnavailable):
                await ai.ai_chat_completion([{"role": "user", "content": "first"}])
            reply = await ai.ai_chat_completion([{"role": "user", "content": "second"}])
        self.assertEqual(reply, "Recovered reply")
        self.assertEqual(first.await_count, 2)

    async def test_provider_timeouts_allow_each_adapter_http_timeout_to_finish(self):
        expected = {
            "cloudflare": 22.0,
            "cloudflare_account_2": 22.0,
            "gemini": 19.0,
            "groq_key_1": 21.0,
            "openai": 18.0,
            "ollama": 72.0,
            "openrouter": 25.0,
            "zai": 16.0,
            "sambanova": 16.0,
            "huggingface": 16.0,
            "together": 16.0,
        }
        for provider, timeout in expected.items():
            with self.subTest(provider=provider):
                self.assertEqual(ai._provider_attempt_timeout(provider), timeout)

    async def test_rate_limited_provider_falls_through_and_is_retried_next_message(self):
        request = httpx.Request("POST", "https://provider.example/chat")
        response = httpx.Response(429, headers={"Retry-After": "30"}, request=request)
        limited = httpx.HTTPStatusError("rate limited", request=request, response=response)
        cloudflare = AsyncMock(side_effect=[limited, "Cloudflare recovered"])
        gemini = AsyncMock(return_value="Gemini fallback")

        with (
            patch.object(ai, "_cloudflare_accounts", return_value=[("account-one", "token-one")]),
            patch.object(ai, "_cloudflare_chat", cloudflare),
            patch.object(ai, "_gemini_api_key", return_value="gemini-key"),
            patch.object(ai, "_gemini_chat", gemini),
            patch.object(ai, "_groq_api_keys", return_value=[]),
            patch.object(ai, "_openai_api_key", return_value=""),
            patch.object(ai, "get_ollama_api_key", return_value=""),
            patch.object(ai, "_env", return_value=""),
        ):
            first = await ai.ai_chat_completion([{"role": "user", "content": "first"}])
            second = await ai.ai_chat_completion([{"role": "user", "content": "second"}])

        self.assertEqual(first, "Gemini fallback")
        # A 429 must not cool down the provider: it is retried on the next
        # message, and a recovered primary provider wins before Gemini.
        self.assertEqual(second, "Cloudflare recovered")
        self.assertEqual(cloudflare.await_count, 2)
        self.assertEqual(gemini.await_count, 1)

    async def test_rate_limit_diagnostics_include_retry_after_without_waiting(self):
        request = httpx.Request("POST", "https://provider.example/chat")
        response = httpx.Response(429, headers={"Retry-After": "45"}, request=request)
        error = httpx.HTTPStatusError("rate limited", request=request, response=response)
        detail = ai._safe_provider_error("gemini", error)
        self.assertIn("HTTP_429", detail)
        self.assertIn("retry_after=45", detail)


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










class CloudflareMultiAccountTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        ai._provider_chain_logged = False
        # Keep account-order assertions deterministic across test cases.
        ai._provider_rotation_index = 0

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

    async def test_first_cloudflare_account_gets_longer_timeout_than_second(self):
        calls = []

        async def cloudflare(*args, account_id=None, api_token=None, timeout_seconds=None, **kwargs):
            calls.append((account_id, timeout_seconds))
            if account_id == "account-one":
                raise RuntimeError("first account slow")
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
        self.assertEqual(calls, [("account-one", 15.0), ("account-two", 15.0)])

    async def test_cloudflare_accounts_deduplicate_by_account_id_even_with_different_tokens(self):
        with (
            patch.object(ai, "_cloudflare_account_id", return_value="account-one"),
            patch.object(ai, "_cloudflare_api_token", return_value="token-one"),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_2", "account-one", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_2", "another-token-for-same-account", create=True),
        ):
            self.assertEqual(ai._cloudflare_accounts(), [("account-one", "token-one")])

    async def test_cloudflare_accounts_keep_distinct_account_ids_separate(self):
        with (
            patch.object(ai, "_cloudflare_account_id", return_value="account-one"),
            patch.object(ai, "_cloudflare_api_token", return_value="token-one"),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_2", "account-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_2", "token-two", create=True),
        ):
            self.assertEqual(
                ai._cloudflare_accounts(),
                [("account-one", "token-one"), ("account-two", "token-two")],
            )

    async def test_cloudflare_accounts_require_complete_pairs(self):
        with (
            patch.object(ai, "_cloudflare_account_id", return_value="account-one"),
            patch.object(ai, "_cloudflare_api_token", return_value="token-one"),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_2", "account-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_2", "", create=True),
        ):
            self.assertEqual(ai._cloudflare_accounts(), [("account-one", "token-one")])



class GeminiKeyRotationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        ai._gemini_rotation_index = 0

    @staticmethod
    def _success(text):
        request = httpx.Request("POST", "https://generativelanguage.googleapis.com/test")
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": text}]}}]},
            request=request,
        )

    @staticmethod
    def _rate_limited():
        request = httpx.Request("POST", "https://generativelanguage.googleapis.com/test")
        return httpx.Response(
            429,
            json={"error": {"message": "quota exceeded"}},
            request=request,
        )

    @staticmethod
    def _client_with_responses(responses):
        client = AsyncMock()
        client.__aenter__.return_value = client
        client.__aexit__.return_value = None
        client.post.side_effect = responses
        return client

    async def test_gemini_keys_rotate_round_robin_between_calls(self):
        client = self._client_with_responses([
            self._success("Reply from key A"),
            self._success("Reply from key B"),
        ])
        with (
            patch.object(ai, "_gemini_api_keys", return_value=["key-a", "key-b"]),
            patch.object(ai.httpx, "AsyncClient", return_value=client),
        ):
            first = await ai._gemini_chat([{"role": "user", "content": "hello"}])
            second = await ai._gemini_chat([{"role": "user", "content": "again"}])

        self.assertEqual(first, "Reply from key A")
        self.assertEqual(second, "Reply from key B")
        self.assertEqual(
            [call.kwargs["headers"]["x-goog-api-key"] for call in client.post.await_args_list],
            ["key-a", "key-b"],
        )

    def test_gemini_keys_load_all_eight_individual_runtime_slots(self):
        values = {
            "GEMINI_API_KEY": "",
            "GEMINI_API_KEY_1": "key-1",
            "GEMINI_API_KEY_2": "key-2",
            "GEMINI_API_KEY_3": "key-3",
            "GEMINI_API_KEY_4": "key-4",
            "GEMINI_API_KEY_5": "key-5",
            "GEMINI_API_KEY_6": "key-6",
            "GEMINI_API_KEY_7": "key-7",
            "GEMINI_API_KEY_8": "key-8",
        }
        with (
            patch.dict("os.environ", values, clear=True),
            patch.object(ai.settings, "GEMINI_API_KEYS", "", create=True),
            patch.object(ai.settings, "GEMINI_API_KEY", "", create=True),
            patch.object(ai.settings, "GEMINI_API_KEY_1", "", create=True),
            patch.object(ai.settings, "GEMINI_API_KEY_2", "", create=True),
            patch.object(ai.settings, "GEMINI_API_KEY_3", "", create=True),
            patch.object(ai.settings, "GEMINI_API_KEY_4", "", create=True),
            patch.object(ai.settings, "GEMINI_API_KEY_5", "", create=True),
            patch.object(ai.settings, "GEMINI_API_KEY_6", "", create=True),
            patch.object(ai.settings, "GEMINI_API_KEY_7", "", create=True),
            patch.object(ai.settings, "GEMINI_API_KEY_8", "", create=True),
            patch.object(ai.settings, "API_KEY", "", create=True),
            patch.object(ai, "get_gemini_api_key", return_value=""),
        ):
            self.assertEqual(ai._gemini_api_keys(), [f"key-{i}" for i in range(1, 9)])

    async def test_gemini_key_failure_falls_back_to_next_key_in_same_call(self):
        client = self._client_with_responses([
            self._rate_limited(),
            self._success("Fallback key reply"),
        ])
        with (
            patch.object(ai, "_gemini_api_keys", return_value=["key-a", "key-b"]),
            patch.object(ai.httpx, "AsyncClient", return_value=client),
        ):
            answer = await ai._gemini_chat([{"role": "user", "content": "hello"}])

        self.assertEqual(answer, "Fallback key reply")
        self.assertEqual(
            [call.kwargs["headers"]["x-goog-api-key"] for call in client.post.await_args_list],
            ["key-a", "key-b"],
        )


if __name__ == "__main__":
    unittest.main()
