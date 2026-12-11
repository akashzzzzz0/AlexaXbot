import os
import unittest
from unittest.mock import patch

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


if __name__ == "__main__":
    unittest.main()
