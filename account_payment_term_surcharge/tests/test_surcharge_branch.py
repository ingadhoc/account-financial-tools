from datetime import timedelta

from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests import tagged


@tagged("post_install", "-at_install")
class TestSurchargeBranch(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.parent = cls.company_data["company"]
        cls.branch = cls.env["res.company"].create(
            {"name": "Branch", "parent_id": cls.parent.id, "country_id": cls.parent.country_id.id}
        )
        cls.cr.precommit.run()  # load the CoA on the branch
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=(cls.branch + cls.parent).ids))
        cls.branch_journal = cls.env["account.journal"].create(
            {
                "name": "Branch Sales",
                "type": "sale",
                "code": "BRSAL",
                "company_id": cls.branch.id,
                "default_account_id": cls.company_data["default_account_revenue"].id,
            }
        )
        cls.parent_product, cls.branch_product = cls.env["product.product"].create(
            [{"name": name, "type": "service", "taxes_id": [Command.clear()]} for name in ("Parent", "Branch")]
        )
        cls.parent.payment_term_surcharge_product_id = cls.parent_product
        cls.payment_term = cls.env["account.payment.term"].create(
            {
                "name": "Surcharge",
                "company_id": False,
                "surcharge_ids": [
                    Command.create({"surcharge": 10, "days": 5, "option": "day_after_invoice_date"}),
                ],
            }
        )

    def _create_surcharge(self):
        invoice = (
            self.env["account.move"]
            .with_company(self.branch)
            .create(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.partner_a.id,
                    "journal_id": self.branch_journal.id,
                    "invoice_date": fields.Date.today() - timedelta(days=15),
                    "invoice_payment_term_id": self.payment_term.id,
                    "invoice_line_ids": [Command.create({"name": "test", "price_unit": 1000, "tax_ids": []})],
                }
            )
        )
        invoice.action_post()
        invoice.create_surcharges_invoices()
        self.assertFalse(invoice.avoid_surcharge_invoice)
        return invoice.debit_note_ids

    def test_branch_uses_the_settings_of_the_parent(self):
        for auto_post, state in ((False, "draft"), (True, "posted")):
            with self.subTest(auto_post=auto_post):
                self.parent.payment_term_surcharge_invoice_auto_post = auto_post
                debit_note = self._create_surcharge()
                self.assertEqual(debit_note.company_id, self.branch)
                self.assertEqual(debit_note.invoice_line_ids.product_id, self.parent_product)
                self.assertAlmostEqual(debit_note.amount_total, 100, places=2)
                self.assertEqual(debit_note.state, state)

    def test_branch_with_its_own_product_uses_its_own_auto_post(self):
        self.parent.payment_term_surcharge_invoice_auto_post = True
        self.branch.payment_term_surcharge_product_id = self.branch_product
        debit_note = self._create_surcharge()
        self.assertEqual(debit_note.invoice_line_ids.product_id, self.branch_product)
        self.assertEqual(debit_note.state, "draft")

        self.parent.payment_term_surcharge_invoice_auto_post = False
        self.branch.payment_term_surcharge_invoice_auto_post = True
        self.assertEqual(self._create_surcharge().state, "posted")

    def test_payment_term_warning(self):
        """The payment term of a branch does not ask for a product if its parent has one."""
        self.payment_term.company_id = self.branch
        self.assertTrue(self.payment_term.show_surcharge_warning)
        self.parent.payment_term_surcharge_product_id = False
        self.payment_term.invalidate_recordset(["show_surcharge_warning"])
        self.assertFalse(self.payment_term.show_surcharge_warning)
