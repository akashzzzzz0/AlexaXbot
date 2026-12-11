import os
import unittest
from unittest.mock import AsyncMock, patch

from bot.services import ai_chat_provider as ai


class CloudflareThirdAccountConfigurationTests(unittest.TestCase):
    def test_three_distinct_cloudflare_account_pairs_are_loaded(self):
        with (
            patch.object(ai, "_cloudflare_account_id", return_value="account-one"),
            patch.object(ai, "_cloudflare_api_token", return_value="token-one"),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_2", "account-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_2", "token-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_3", "account-three", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_3", "token-three", create=True),
        ):
            self.assertEqual(
                ai._cloudflare_accounts(),
                [
                    ("account-one", "token-one"),
                    ("account-two", "token-two"),
                    ("account-three", "token-three"),
                ],
            )

    def test_third_cloudflare_account_requires_both_credentials(self):
        with (
            patch.object(ai, "_cloudflare_account_id", return_value="account-one"),
            patch.object(ai, "_cloudflare_api_token", return_value="token-one"),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_2", "account-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_2", "token-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_3", "account-three", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_3", "", create=True),
        ):
            self.assertEqual(
                ai._cloudflare_accounts(),
                [("account-one", "token-one"), ("account-two", "token-two")],
            )

    def test_gemini_comma_separated_keys_are_loaded_from_runtime_environment(self):
        with (
            patch.dict(os.environ, {"GEMINI_API_KEYS": "gemini-key-one, gemini-key-two"}),
            patch.object(ai.settings, "GEMINI_API_KEYS", "", create=True),
            patch.object(ai.settings, "GEMINI_API_KEY", "", create=True),
            patch.object(ai.settings, "API_KEY", "", create=True),
            patch.object(ai, "get_gemini_api_key", return_value=""),
        ):
            self.assertEqual(ai._gemini_api_keys(), ["gemini-key-one", "gemini-key-two"])

    def test_explicit_second_gemini_key_is_loaded(self):
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY_2": "gemini-key-two"}),
            patch.object(ai.settings, "GEMINI_API_KEYS", "", create=True),
            patch.object(ai.settings, "GEMINI_API_KEY", "gemini-key-one", create=True),
            patch.object(ai.settings, "API_KEY", "", create=True),
            patch.object(ai.settings, "GEMINI_API_KEY_2", "", create=True),
            patch.object(ai, "get_gemini_api_key", return_value="gemini-key-one"),
        ):
            self.assertEqual(ai._gemini_api_keys(), ["gemini-key-one", "gemini-key-two"])

    def test_duplicate_third_account_id_is_not_counted_as_new_quota(self):
        with (
            patch.object(ai, "_cloudflare_account_id", return_value="account-one"),
            patch.object(ai, "_cloudflare_api_token", return_value="token-one"),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_2", "account-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_2", "token-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_3", "ACCOUNT-ONE", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_3", "different-token", create=True),
        ):
            self.assertEqual(
                ai._cloudflare_accounts(),
                [("account-one", "token-one"), ("account-two", "token-two")],
            )


class CloudflareThirdAccountRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        ai._provider_chain_logged = False
        ai._cloudflare_rotation_index = 0

    async def test_third_cloudflare_account_is_attempted_after_first_two_fail(self):
        calls = []

        async def cloudflare(*args, account_id=None, api_token=None, **kwargs):
            calls.append((account_id, api_token))
            if account_id != "account-three":
                raise RuntimeError("account unavailable")
            return "Third account reply"

        with (
            patch.object(
                ai, "_cloudflare_accounts",
                return_value=[
                    ("account-one", "token-one"),
                    ("account-two", "token-two"),
                    ("account-three", "token-three"),
                ],
            ),
            patch.object(ai, "_cloudflare_chat", side_effect=cloudflare),
            patch.object(ai, "_gemini_api_key", return_value=""),
            patch.object(ai, "_groq_api_keys", return_value=[]),
            patch.object(ai, "_openai_api_key", return_value=""),
            patch.object(ai, "get_ollama_api_key", return_value=""),
            patch.object(ai, "_env", return_value=""),
        ):
            answer = await ai.ai_chat_completion([{"role": "user", "content": "hello"}])

        self.assertEqual(answer, "Third account reply")
        self.assertEqual(
            calls,
            [
                ("account-one", "token-one"),
                ("account-two", "token-two"),
                ("account-three", "token-three"),
            ],
        )


if __name__ == "__main__":
    unittest.main()


class CloudflareFourthAccountConfigurationTests(unittest.TestCase):
    def test_four_distinct_cloudflare_account_pairs_are_loaded(self):
        with (
            patch.object(ai, "_cloudflare_account_id", return_value="account-one"),
            patch.object(ai, "_cloudflare_api_token", return_value="token-one"),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_2", "account-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_2", "token-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_3", "account-three", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_3", "token-three", create=True),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_4", "account-four", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_4", "token-four", create=True),
        ):
            self.assertEqual(
                ai._cloudflare_accounts(),
                [
                    ("account-one", "token-one"),
                    ("account-two", "token-two"),
                    ("account-three", "token-three"),
                    ("account-four", "token-four"),
                ],
            )

    def test_fourth_account_requires_both_credentials(self):
        with (
            patch.object(ai, "_cloudflare_account_id", return_value="account-one"),
            patch.object(ai, "_cloudflare_api_token", return_value="token-one"),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_2", "account-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_2", "token-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_3", "account-three", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_3", "token-three", create=True),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_4", "account-four", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_4", "", create=True),
        ):
            self.assertEqual(
                ai._cloudflare_accounts(),
                [
                    ("account-one", "token-one"),
                    ("account-two", "token-two"),
                    ("account-three", "token-three"),
                ],
            )

    def test_duplicate_fourth_account_id_is_not_counted_as_new_quota(self):
        with (
            patch.object(ai, "_cloudflare_account_id", return_value="account-one"),
            patch.object(ai, "_cloudflare_api_token", return_value="token-one"),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_2", "account-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_2", "token-two", create=True),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_3", "account-three", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_3", "token-three", create=True),
            patch.object(ai.settings, "CLOUDFLARE_ACCOUNT_ID_4", "ACCOUNT-ONE", create=True),
            patch.object(ai.settings, "CLOUDFLARE_API_TOKEN_4", "different-token", create=True),
        ):
            self.assertEqual(
                ai._cloudflare_accounts(),
                [
                    ("account-one", "token-one"),
                    ("account-two", "token-two"),
                    ("account-three", "token-three"),
                ],
            )


class CloudflareFourthAccountRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        ai._provider_chain_logged = False
        ai._cloudflare_rotation_index = 0

    async def test_fourth_cloudflare_account_is_attempted_after_first_three_fail(self):
        calls = []

        async def cloudflare(*args, account_id=None, api_token=None, **kwargs):
            calls.append((account_id, api_token))
            if account_id != "account-four":
                raise RuntimeError("account unavailable")
            return "Fourth account reply"

        with (
            patch.object(
                ai, "_cloudflare_accounts",
                return_value=[
                    ("account-one", "token-one"),
                    ("account-two", "token-two"),
                    ("account-three", "token-three"),
                    ("account-four", "token-four"),
                ],
            ),
            patch.object(ai, "_cloudflare_chat", side_effect=cloudflare),
            patch.object(ai, "_gemini_api_key", return_value=""),
            patch.object(ai, "_groq_api_keys", return_value=[]),
            patch.object(ai, "_openai_api_key", return_value=""),
            patch.object(ai, "get_ollama_api_key", return_value=""),
            patch.object(ai, "_env", return_value=""),
        ):
            answer = await ai.ai_chat_completion([{"role": "user", "content": "hello"}])

        self.assertEqual(answer, "Fourth account reply")
        self.assertEqual(
            calls,
            [
                ("account-one", "token-one"),
                ("account-two", "token-two"),
                ("account-three", "token-three"),
                ("account-four", "token-four"),
            ],
        )
