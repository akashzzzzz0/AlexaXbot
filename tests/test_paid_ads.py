import unittest

from bot.handlers.paid_ads import (
    PLACEMENT_DESCRIPTIONS,
    _LINK_TRIGGER_RE,
    _URL_RE,
    _pricing_markup,
    calculate_prices,
    is_paid_ads_owner,
)
from bot.database.models import PaidAdSubmission, SponsorButton


class PaidAdsPricingTests(unittest.TestCase):
    def test_package_prices_remain_fixed(self):
        self.assertEqual(calculate_prices(0, 0), {
            "groups_price": 300, "dm_price": 400,
            "combo_price": 600, "pinned_price": 400,
            "welcome_price": 750,
        })
        self.assertEqual(calculate_prices(5000, 350), calculate_prices(0, 0))

    def test_menu_has_count_free_labels_and_preserves_prices_and_callbacks(self):
        markup = _pricing_markup(999999, 999999)
        labels = [button.text for row in markup.inline_keyboard for button in row]
        self.assertEqual(labels, [
            "👥 Groups Broadcast — $6 USDT | 300 ⭐",
            "📨 DM Broadcast — $8 USDT | 400 ⭐",
            "📌 Start Bot Sponsor Button (7 Days) — $8 USDT | 400 ⭐",
            "🚀 Combo Promo (DM + Groups) — $12 USDT | 600 ⭐",
            "🎉 Groups Welcome Ad Button (7 Days) — $15 USDT | 750 ⭐",
        ])
        self.assertEqual(
            [button.callback_data for row in markup.inline_keyboard for button in row],
            ["paid_ads_groups", "paid_ads_dm", "paid_ads_pinned", "paid_ads_combo", "paid_ads_welcome"],
        )
        self.assertFalse(any("Active Users" in label or "Active Groups" in label or "300+" in label for label in labels))

    def test_all_five_placement_descriptions_exist(self):
        self.assertEqual(set(PLACEMENT_DESCRIPTIONS), {"groups", "dm", "pinned", "combo", "welcome"})
        self.assertIn("all active Telegram groups where Alexa is added", PLACEMENT_DESCRIPTIONS["groups"])
        self.assertIn("private DMs (inboxes)", PLACEMENT_DESCRIPTIONS["dm"])
        self.assertIn("7 full days", PLACEMENT_DESCRIPTIONS["pinned"])
        self.assertIn("DMs AND all groups", PLACEMENT_DESCRIPTIONS["combo"])
        self.assertIn("right below Alexa’s welcome message", PLACEMENT_DESCRIPTIONS["welcome"])

    def test_link_trigger_matches_supported_link_forms(self):
        for value in (
            "https://example.com/channel",
            "http://example.com/channel",
            "t.me/example",
            "telegram.me/example",
            "Contact @example_user",
        ):
            self.assertRegex(value, _LINK_TRIGGER_RE)

    def test_sponsor_charge_id_is_unique_and_optional_for_owner_bypass(self):
        column = PaidAdSubmission.__table__.c.payment_charge_id
        self.assertTrue(column.unique)
        self.assertTrue(column.nullable)

    def test_sponsor_expiry_is_required(self):
        self.assertFalse(SponsorButton.__table__.c.expiry.nullable)

    def test_telegram_link_validation(self):
        self.assertTrue(_URL_RE.fullmatch("https://t.me/example_channel"))
        self.assertFalse(_URL_RE.fullmatch("http://t.me/example_channel"))
        self.assertFalse(_URL_RE.fullmatch("https://example.com/channel"))

    def test_owner_allowlist_is_checked(self):
        import bot.handlers.paid_ads as paid_ads
        original = paid_ads.OWNER_IDS
        try:
            paid_ads.OWNER_IDS = {111, 222}
            self.assertTrue(is_paid_ads_owner(111))
            self.assertTrue(is_paid_ads_owner(222))
            self.assertFalse(is_paid_ads_owner(333))
        finally:
            paid_ads.OWNER_IDS = original
