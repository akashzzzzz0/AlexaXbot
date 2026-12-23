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
        self.assertIn("4298+ Users", dm_button.text)

    def test_base_prices(self):
        self.assertEqual(calculate_prices(0, 0), {
            "groups_price": 200, "dm_price": 300,
            "combo_price": 450, "pinned_price": 600,
        })

    def test_group_and_user_scaling(self):
        self.assertEqual(calculate_prices(5000, 350), {
            "groups_price": 250, "dm_price": 350,
            "combo_price": 550, "pinned_price": 700,
        })

    def test_scaling_uses_complete_thousand_and_hundred_steps(self):
        self.assertEqual(calculate_prices(4999, 299)["pinned_price"], 600)
        self.assertEqual(calculate_prices(4999, 299)["groups_price"], 200)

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
