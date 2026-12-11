import unittest
from unittest.mock import AsyncMock, patch

from bot.services import ai_chat_provider as ai


class StrictProviderPriorityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        ai._provider_chain_logged = False
        ai._provider_events.clear()
        ai._provider_rotation_index = 0

    async def test_all_cloudflare_accounts_then_gemini_then_groq(self):
        calls = []

        async def cloudflare(*args, account_id=None, api_token=None, **kwargs):
            calls.append("cloudflare:" + account_id)
            raise RuntimeError("quota exhausted")

        async def groq(*args, api_key=None, **kwargs):
            calls.append("groq:" + api_key)
            if api_key == "groq-1":
                raise RuntimeError("first Groq key unavailable")
            return "Groq fallback reply"

        async def gemini(*args, **kwargs):
            calls.append("gemini")
            raise RuntimeError("Gemini quota exhausted")

        with (
            patch.object(ai, "_cloudflare_accounts", return_value=[
                ("cf-1", "cf-token-1"),
                ("cf-2", "cf-token-2"),
                ("cf-3", "cf-token-3"),
                ("cf-4", "cf-token-4"),
            ]),
            patch.object(ai, "_groq_api_keys", return_value=["groq-1", "groq-2", "groq-3", "groq-4"]),
            patch.object(ai, "_gemini_api_keys", return_value=["gemini-1", "gemini-2"]),
            patch.object(ai, "_cloudflare_chat", side_effect=cloudflare),
            patch.object(ai, "_groq_chat", side_effect=groq),
            patch.object(ai, "_gemini_chat", side_effect=gemini),
            patch.object(ai, "_openai_api_key", return_value="openai-key"),
            patch.object(ai, "get_ollama_api_key", return_value=""),
            patch.object(ai, "_env", return_value=""),
            patch.object(ai, "_openrouter_api_key", return_value=""),
        ):
            answer = await ai.ai_chat_completion(
                [{"role": "user", "content": "hello"}]
            )

        self.assertEqual(answer, "Groq fallback reply")
        self.assertEqual(calls, [
            "cloudflare:cf-1",
            "cloudflare:cf-2",
            "cloudflare:cf-3",
            "cloudflare:cf-4",
            "gemini",
            "groq:groq-1",
            "groq:groq-2",
        ])

    async def test_primary_family_stays_first_while_credentials_rotate(self):
        calls = []

        async def cloudflare(*args, account_id=None, **kwargs):
            calls.append("cloudflare:" + account_id)
            return "Cloudflare reply"

        async def groq(*args, api_key=None, **kwargs):
            calls.append("groq:" + api_key)
            return "Groq reply"

        with (
            patch.object(ai, "_cloudflare_accounts", return_value=[
                ("cf-1", "cf-token-1"), ("cf-2", "cf-token-2")
            ]),
            patch.object(ai, "_groq_api_keys", return_value=["groq-1", "groq-2"]),
            patch.object(ai, "_cloudflare_chat", side_effect=cloudflare),
            patch.object(ai, "_groq_chat", side_effect=groq),
            patch.object(ai, "_gemini_api_keys", return_value=[]),
            patch.object(ai, "_gemini_api_key", return_value=""),
            patch.object(ai, "_openai_api_key", return_value=""),
            patch.object(ai, "get_ollama_api_key", return_value=""),
            patch.object(ai, "_env", return_value=""),
            patch.object(ai, "_openrouter_api_key", return_value=""),
        ):
            first = await ai.ai_chat_completion([{"role": "user", "content": "first"}])
            second = await ai.ai_chat_completion([{"role": "user", "content": "second"}])

        self.assertEqual(first, "Cloudflare reply")
        self.assertEqual(second, "Cloudflare reply")
        self.assertEqual(calls, ["cloudflare:cf-1", "cloudflare:cf-2"])

    def test_gemini_outer_timeout_scales_to_all_configured_keys(self):
        with patch.object(ai, "_gemini_api_keys", return_value=["key-1", "key-2", "key-3"]):
            self.assertEqual(ai._provider_attempt_timeout("gemini"), 57.0)

    def test_fourth_cloudflare_account_credentials_are_loaded(self):
        with (
            patch.object(ai, "_cloudflare_account_id", return_value="cf-1"),
            patch.object(ai, "_cloudflare_api_token", return_value="token-1"),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_2", "cf-2", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_2", "token-2", create=True),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_3", "cf-3", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_3", "token-3", create=True),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_4", "cf-4", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_4", "token-4", create=True),
        ):
            self.assertEqual(ai._cloudflare_accounts(), [
                ("cf-1", "token-1"),
                ("cf-2", "token-2"),
                ("cf-3", "token-3"),
                ("cf-4", "token-4"),
            ])


    def test_fourth_groq_api_key_is_loaded(self):
        with (
            patch.object(ai.settings, "GROQ_API_KEY", "groq-key-one", create=True),
            patch.object(ai.settings, "GROQ_API_KEY_1", "", create=True),
            patch.object(ai.settings, "GROQ_API_KEY_2", "groq-key-two", create=True),
            patch.object(ai.settings, "GROQ_API_KEY_3", "groq-key-three", create=True),
            patch.object(ai.settings, "GROQ_API_KEY_4", "groq-key-four", create=True),
        ):
            self.assertEqual(
                ai._groq_api_keys(),
                ["groq-key-one", "groq-key-two", "groq-key-three", "groq-key-four"],
            )

    async def test_successful_requests_rotate_starting_groq_key(self):
        calls = []

        async def groq(*args, api_key=None, **kwargs):
            calls.append(api_key)
            return "Groq reply"

        with (
            patch.object(ai, "_cloudflare_accounts", return_value=[]),
            patch.object(ai, "_groq_api_keys", return_value=["groq-1", "groq-2", "groq-3", "groq-4"]),
            patch.object(ai, "_groq_chat", side_effect=groq),
            patch.object(ai, "_gemini_api_keys", return_value=[]),
            patch.object(ai, "_gemini_api_key", return_value=""),
            patch.object(ai, "_openai_api_key", return_value=""),
            patch.object(ai, "get_ollama_api_key", return_value=""),
            patch.object(ai, "_env", return_value=""),
            patch.object(ai, "_openrouter_api_key", return_value=""),
        ):
            first = await ai.ai_chat_completion([{"role": "user", "content": "hello"}])
            second = await ai.ai_chat_completion([{"role": "user", "content": "hello again"}])

        self.assertEqual(first, "Groq reply")
        self.assertEqual(second, "Groq reply")
        self.assertEqual(calls, ["groq-1", "groq-2"])


if __name__ == "__main__":
    unittest.main()
