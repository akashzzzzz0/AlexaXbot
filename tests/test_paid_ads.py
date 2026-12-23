import unittest

from bot.handlers.paid_ads import calculate_prices, is_paid_ads_owner, _URL_RE, _display_user_count, _pricing_markup
from bot.database.models import PaidAdSubmission, SponsorButton


class PaidAdsPricingTests(unittest.TestCase):
    def test_display_user_count_applies_live_database_count_offset(self):
        self.assertEqual(_display_user_count(3498), 4298)
        self.assertEqual(_display_user_count(3499), 4299)

    def test_dm_button_uses_same_display_count_offset(self):
        markup = _pricing_markup(3498, 12)
        dm_button = markup.inline_keyboard[1][0]
        self.assertIn("4,298+ Active Users", dm_button.text)

    def test_published_package_prices_are_fixed(self):
        self.assertEqual(calculate_prices(0, 0), {
            "groups_price": 300, "dm_price": 400,
            "combo_price": 600, "pinned_price": 400,
            "welcome_price": 750,
        })
        self.assertEqual(calculate_prices(5000, 350), calculate_prices(0, 0))

    def test_pricing_markup_shows_usdt_stars_and_live_db_plus_800_count(self):
        markup = _pricing_markup(3500, 180)
        labels = [button.text for row in markup.inline_keyboard for button in row]
        self.assertIn("300+ Groups Broadcast", labels[0])
        self.assertIn("$6 USDT | 300 ⭐", labels[0])
        self.assertIn("4,300+ Active Users", labels[1])
        self.assertIn("$8 USDT | 400 ⭐", labels[1])
        self.assertIn("$12 USDT | 600 ⭐", labels[3])
        self.assertIn("$15 USDT | 750 ⭐", labels[4])
        self.assertEqual(
            [button.callback_data for row in markup.inline_keyboard for button in row],
            ["paid_ads_groups", "paid_ads_dm", "paid_ads_pinned", "paid_ads_combo", "paid_ads_welcome"],
        )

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
