import unittest
from decimal import Decimal

from gestao_banca import create_status, outcome_profit, parse_decimal


class BankrollTests(unittest.TestCase):
    def test_entry_stake_uses_configured_stop_win_and_rounds_to_reais(self):
        status = create_status(
            Decimal("100"),
            Decimal("0"),
            Decimal("10"),
            Decimal("5"),
        )
        self.assertEqual(status.stake, Decimal("3"))
        self.assertEqual(status.stop_win, Decimal("10"))
        self.assertEqual(status.stop_loss, Decimal("5"))

    def test_last_loss_stake_is_capped_at_remaining_loss_limit(self):
        status = create_status(
            Decimal("100"),
            Decimal("-4"),
            Decimal("10"),
            Decimal("5"),
        )
        self.assertEqual(status.stake, Decimal("1"))

    def test_stop_loss_blocks_new_entry(self):
        status = create_status(
            Decimal("100"),
            Decimal("-5"),
            Decimal("10"),
            Decimal("5"),
        )
        self.assertEqual(status.stop_reason, "STOP LOSS")
        self.assertEqual(status.stake, Decimal("0"))

    def test_stop_win_blocks_new_entry(self):
        status = create_status(
            Decimal("100"),
            Decimal("10"),
            Decimal("10"),
            Decimal("5"),
        )
        self.assertEqual(status.stop_reason, "STOP WIN")

    def test_stop_win_accepts_up_to_1000_percent(self):
        status = create_status(
            Decimal("100"),
            Decimal("0"),
            Decimal("1000"),
            Decimal("5"),
        )
        self.assertEqual(status.stop_win, Decimal("1000"))
        self.assertEqual(status.stop_loss, Decimal("5"))

    def test_stop_win_rejects_more_than_1000_percent(self):
        with self.assertRaises(ValueError):
            create_status(
                Decimal("100"),
                Decimal("0"),
                Decimal("1000.1"),
                Decimal("5"),
            )

    def test_stop_loss_remains_limited_to_100_percent(self):
        with self.assertRaises(ValueError):
            create_status(
                Decimal("100"),
                Decimal("0"),
                Decimal("1000"),
                Decimal("100.1"),
            )

    def test_payout_is_net_of_stake(self):
        self.assertEqual(
            outcome_profit(Decimal("3"), True, Decimal("0.92")),
            Decimal("2.76"),
        )
        self.assertEqual(
            outcome_profit(Decimal("3"), False, Decimal("0.92")),
            Decimal("-3"),
        )

    def test_brazilian_decimal(self):
        self.assertEqual(parse_decimal("1.234,50"), Decimal("1234.50"))


if __name__ == "__main__":
    unittest.main()
