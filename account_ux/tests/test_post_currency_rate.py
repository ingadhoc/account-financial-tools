# © ADHOC SA
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).
from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests import tagged

from .invariants import AccountInvariantsMixin


@tagged("post_install", "-at_install")
class TestPostKeepsCurrencyRateOutsideInvoices(AccountInvariantsMixin, AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.today = fields.Date.today()
        cls.foreign = cls.setup_other_currency("EUR", rates=[(cls.today, 2.0)])
        cls.journal = cls.company_data["default_journal_bank"]

    def test_post_only_refreshes_the_rate_of_invoices(self):
        """Confirming a payment or a misc entry in foreign currency does not refresh its rate.

        Refreshing it rewrites the move in draft and Odoo recomputes the tax lines from their bases, which
        zeroes the withholdings of a receipt and adds an "Automatic Balancing Line".
        """
        payment = self.env["account.payment"].create(
            {
                "payment_type": "inbound",
                "partner_type": "customer",
                "partner_id": self.partner_a.id,
                "amount": 300.0,
                "currency_id": self.foreign.id,
                "journal_id": self.journal.id,
                "payment_method_line_id": self.inbound_payment_method_line.id,
            }
        )
        payment.action_post()
        move = payment.move_id
        with self.subTest("a payment in foreign currency is not refreshed to the rate of the currency table"):
            self.assertEqual(move.expected_currency_rate, 2.0, "the scenario needs a rate to refresh to")
            self.assertNotEqual(move.invoice_currency_rate, move.expected_currency_rate)
            self.assert_payment_invariants(payment)

        entry = self.env["account.move"].create(
            {
                "move_type": "entry",
                "journal_id": self.company_data["default_journal_misc"].id,
                "currency_id": self.foreign.id,
                "line_ids": [
                    Command.create(
                        {
                            "name": "debit",
                            "account_id": self.company_data["default_account_receivable"].id,
                            "amount_currency": 300.0,
                        }
                    ),
                    Command.create(
                        {
                            "name": "credit",
                            "account_id": self.company_data["default_account_revenue"].id,
                            "amount_currency": -300.0,
                        }
                    ),
                ],
            }
        )
        entry.action_post()
        with self.subTest("a misc entry in foreign currency is not refreshed to the rate of the currency table"):
            self.assertNotEqual(entry.invoice_currency_rate, entry.expected_currency_rate)
