# © ADHOC SA
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).
from lxml import etree
from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests import tagged


@tagged("post_install", "-at_install")
class TestPaymentState(AccountTestInvoicingCommon):
    """The payment state follows only the bank reconciliation; the color is told by is_reconciled."""

    def _payment(self, journal, method_line=None):
        payment = self.env["account.payment"].create(
            {
                "payment_type": "inbound",
                "partner_type": "customer",
                "partner_id": self.partner_a.id,
                "amount": 100.0,
                "journal_id": journal.id,
                **({"payment_method_line_id": method_line.id} if method_line else {}),
            }
        )
        payment.action_post()
        return payment

    def _invoice(self):
        invoice = self.init_invoice("out_invoice", partner=self.partner_a, amounts=[100.0], post=True)
        return invoice

    def _apply_to_invoice(self, payment, invoice):
        debt = invoice.line_ids.filtered(lambda line: line.account_id.account_type == "asset_receivable")
        counterpart = payment.move_id.line_ids.filtered(lambda line: line.account_id == debt.account_id)
        (debt + counterpart).reconcile()

    def _reconcile_with_bank(self, payment):
        liquidity = payment._seek_for_lines()[0]
        other = self.company_data["default_account_expense"]
        move = self.env["account.move"].create(
            {
                "move_type": "entry",
                "journal_id": self.company_data["default_journal_misc"].id,
                "line_ids": [
                    Command.create({"account_id": liquidity.account_id.id, "credit": 100.0, "debit": 0.0}),
                    Command.create({"account_id": other.id, "debit": 100.0, "credit": 0.0}),
                ],
            }
        )
        move.action_post()
        (liquidity + move.line_ids.filtered(lambda line: line.account_id == liquidity.account_id)).reconcile()

    def test_01_not_applied_not_reconciled(self):
        payment = self._payment(self.company_data["default_journal_bank"], self.inbound_payment_method_line)
        self.assertEqual(payment.state, "paid")
        self.assertFalse(payment.is_reconciled)
        self.assertFalse(payment.is_matched)

    def test_02_applied_not_reconciled(self):
        payment = self._payment(self.company_data["default_journal_bank"], self.inbound_payment_method_line)
        self._apply_to_invoice(payment, self._invoice())
        self.assertTrue(payment.is_reconciled)
        self.assertEqual(
            payment.state, "paid", "A payment applied to a settled invoice is not reconciled with the bank."
        )

    def test_03_not_applied_reconciled(self):
        payment = self._payment(self.company_data["default_journal_bank"], self.inbound_payment_method_line)
        self._reconcile_with_bank(payment)
        self.assertFalse(payment.is_reconciled)
        self.assertTrue(payment.is_matched)
        self.assertEqual(payment.state, "reconciled")

    def test_04_applied_and_reconciled(self):
        payment = self._payment(self.company_data["default_journal_bank"], self.inbound_payment_method_line)
        self._apply_to_invoice(payment, self._invoice())
        self._reconcile_with_bank(payment)
        self.assertTrue(payment.is_reconciled)
        self.assertTrue(payment.is_matched)
        self.assertEqual(payment.state, "reconciled")

    def test_05_cash_payment_is_reconciled_on_post(self):
        payment = self._payment(self.company_data["default_journal_cash"])
        self.assertTrue(payment.is_matched)
        self.assertEqual(payment.state, "reconciled")

    def test_06_state_label(self):
        labels = dict(self.env["account.payment"]._fields["state"]._description_selection(self.env))
        self.assertEqual(labels["paid"], "In Process")
        self.assertEqual(labels["reconciled"], "Paid")

    def _card_journal(self, direct=True):
        journal = self.env["account.journal"].create(
            {"name": "Test Card", "code": "TCARD", "type": "credit", "company_id": self.env.company.id}
        )
        # The account of the method depends on the chart: set it, so the payment goes straight to the card or not.
        if direct:
            account = journal.default_account_id
        else:
            account = self.env["account.account"].create(
                {"name": "Test Pending Card", "code": "TPCARD", "account_type": "asset_current", "reconcile": True}
            )
        journal.outbound_payment_method_line_ids.payment_account_id = account
        return journal

    def _outbound(self, journal):
        payment = self.env["account.payment"].create(
            {
                "payment_type": "outbound",
                "partner_type": "supplier",
                "partner_id": self.partner_a.id,
                "amount": 100.0,
                "journal_id": journal.id,
            }
        )
        payment.action_post()
        return payment

    def test_07_card_payment_is_reconciled_on_post(self):
        payment = self._outbound(self._card_journal())
        self.assertTrue(payment.is_matched)
        self.assertFalse(payment.is_reconciled)
        self.assertEqual(payment.state, "reconciled")

    def test_08_card_payment_applied_to_a_bill_is_reconciled(self):
        payment = self._outbound(self._card_journal())
        bill = self.init_invoice("in_invoice", partner=self.partner_a, amounts=[100.0], post=True)
        debt = bill.line_ids.filtered(lambda line: line.account_id.account_type == "liability_payable")
        counterpart = payment.move_id.line_ids.filtered(lambda line: line.account_id == debt.account_id)
        (debt + counterpart).reconcile()
        self.assertTrue(payment.is_reconciled)
        self.assertEqual(payment.state, "reconciled")

    def test_09_bank_payment_straight_to_the_bank_account_is_reconciled(self):
        journal = self.company_data["default_journal_bank"]
        method_line = self.inbound_payment_method_line
        method_line.payment_account_id = journal.default_account_id
        payment = self._payment(journal, method_line)
        self.assertEqual(payment.outstanding_account_id, journal.default_account_id)
        self.assertEqual(payment.state, "reconciled")

    def test_10_paid_filter_is_named_after_the_state(self):
        arch = self.env["account.payment"].get_view(self.env.ref("account.view_account_payment_search").id, "search")[
            "arch"
        ]
        filter_node = etree.fromstring(arch).xpath("//filter[@name='state_paid']")[0]
        self.assertEqual(filter_node.get("string"), "In Process")
        self.assertEqual(filter_node.get("domain"), "[('state', '=', 'paid')]")

    def test_11_card_payment_with_a_pending_account_waits_for_the_statement(self):
        payment = self._outbound(self._card_journal(direct=False))
        self.assertFalse(payment.is_matched)
        self.assertEqual(payment.state, "paid")
