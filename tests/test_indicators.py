import unittest

from quantbot.indicators import bollinger, max_drawdown, rsi, sma, zscore


class IndicatorTests(unittest.TestCase):
    def test_sma(self):
        self.assertEqual(sma([1, 2, 3, 4], 2), 3.5)
        self.assertIsNone(sma([1], 2))

    def test_rsi_bounds(self):
        value = rsi([1, 2, 3, 2, 4, 5, 4, 6, 7, 8, 7, 9, 10, 11, 10], 14)
        self.assertIsNotNone(value)
        self.assertGreaterEqual(value, 0)
        self.assertLessEqual(value, 100)

    def test_bollinger_and_zscore(self):
        values = list(range(1, 31))
        lower, center, upper = bollinger(values, 20)
        self.assertLess(lower, center)
        self.assertGreater(upper, center)
        self.assertIsNotNone(zscore(values, 20))

    def test_max_drawdown(self):
        self.assertAlmostEqual(max_drawdown([100, 120, 90, 110]), 0.25)


if __name__ == "__main__":
    unittest.main()
