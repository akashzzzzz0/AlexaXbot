"""Regression tests for lifetime coin-level progression."""
import unittest

from bot.utils.helpers import calculate_coin_level, format_money, parse_money


class CoinLevelTests(unittest.TestCase):
    def test_whole_coin_formatting_preserves_stored_integer(self):
        self.assertEqual(format_money(0), '0 Coins')
        self.assertEqual(format_money(1), '1 Coins')
        self.assertEqual(format_money(100), '100 Coins')
        self.assertEqual(format_money(125), '125 Coins')
        self.assertEqual(format_money(10000), '10,000 Coins')
        self.assertEqual(format_money(-125), '-125 Coins')

    def test_whole_coin_input_parsing(self):
        self.assertEqual(parse_money('1'), 1)
        self.assertEqual(parse_money('1.25'), None)
        self.assertEqual(parse_money('1,000 Coins'), 1000)
        self.assertIsNone(parse_money('1.001'))
        self.assertIsNone(parse_money('-1'))
        self.assertIsNone(parse_money('abc'))

    def test_first_level_requires_one_thousand_lifetime_coins(self):
        self.assertEqual(calculate_coin_level(999), (1, 999, 1_000))
        self.assertEqual(calculate_coin_level(1_000), (2, 0, 1_500))

    def test_spending_does_not_affect_lifetime_coin_level_input(self):
        # Wallet.total_earned is cumulative and is not reduced by purchases.
        self.assertEqual(calculate_coin_level(2_500), (3, 0, 2_000))
        self.assertEqual(calculate_coin_level(4_500), (4, 0, 2_500))

    def test_progress_is_clamped_for_negative_totals(self):
        self.assertEqual(calculate_coin_level(-10), (1, 0, 1_000))


if __name__ == "__main__":
    unittest.main()
