"""Regression tests for removing Ultra VIP while retaining Private VIP Chat."""
import importlib.util
import unittest

from bot.handlers import vip


class RemovedUltraVipPackageTests(unittest.TestCase):
    def test_ultra_vip_handler_and_service_are_not_available(self):
        self.assertIsNone(importlib.util.find_spec("bot.handlers.ultra_vip"))
        self.assertIsNone(importlib.util.find_spec("bot.services.ultra_vip"))

    def test_private_vip_chat_remains_available_through_vip_command(self):
        self.assertTrue(callable(vip.vip_companion_command))
        self.assertEqual(set(vip.PLANS), {3, 7, 30})
        self.assertEqual(
            {days: plan["stars"] for days, plan in vip.PLANS.items()},
            {3: 30, 7: 60, 30: 150},
        )


if __name__ == "__main__":
    unittest.main()
