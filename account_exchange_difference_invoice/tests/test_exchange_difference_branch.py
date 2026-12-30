from datetime import timedelta

from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests import new_test_user, tagged


@tagged("post_install", "-at_install")
class TestExchangeDifferenceBranch(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.parent = cls.company_data["company"]
        if "l10n_ar_vat_afip_code" in cls.env["account.tax.group"]._fields:
            # with the Argentinean localization only the VAT taxes are kept in the note
            cls.tax_sale_a.tax_group_id.l10n_ar_vat_afip_code = "5"
        cls.today = fields.Date.today()
        cls.foreign_currency = cls.setup_other_currency(
            "EUR", rates=[(cls.today - timedelta(days=30), 2.0), (cls.today - timedelta(days=5), 1.0)]
        )
        cls.branch = cls.env["res.company"].create(
            {"name": "Branch", "parent_id": cls.parent.id, "country_id": cls.parent.country_id.id}
        )
        cls.cr.precommit.run()  # load the CoA on the branch
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=(cls.branch + cls.parent).ids))
        cls.branch.currency_exchange_journal_id = cls.parent.currency_exchange_journal_id
        cls.branch_journal, cls.branch_misc_journal = cls.env["account.journal"].create(
            [
                {
                    "name": "Branch Sales",
                    "type": "sale",
                    "code": "BRSAL",
                    "company_id": cls.branch.id,
                    "default_account_id": cls.company_data["default_account_revenue"].id,
                },
                {"name": "Branch Misc", "type": "general", "code": "BRMIS", "company_id": cls.branch.id},
            ]
        )
        cls.parent_product, cls.branch_product = cls.env["product.product"].create(
            [{"name": name, "type": "service", "taxes_id": [Command.clear()]} for name in ("Parent", "Branch")]
        )
        cls.parent.exchange_difference_product = cls.parent_product

    def _create_exchange_line(self):
        """Branch invoice of 230.0 (30.0 of taxes) that was worth 115.0 and is paid with 230.0."""
        env = self.env["account.move"].with_company(self.branch).env
        invoice = env["account.move"].create(
            {
                "move_type": "out_invoice",
                "partner_id": self.partner_a.id,
                "journal_id": self.branch_journal.id,
                "currency_id": self.foreign_currency.id,
                "invoice_date": self.today - timedelta(days=15),
                "invoice_line_ids": [
                    Command.create({"name": "test", "price_unit": 200, "tax_ids": [Command.set(self.tax_sale_a.ids)]})
                ],
            }
        )
        invoice.action_post()
        receivable = invoice.line_ids.filtered(lambda line: line.account_id.account_type == "asset_receivable")
        payment = env["account.move"].create(
            {
                "journal_id": self.branch_misc_journal.id,
                "date": self.today,
                "line_ids": [
                    Command.create(
                        {
                            "account_id": account.id,
                            "partner_id": self.partner_a.id,
                            "currency_id": self.foreign_currency.id,
                            "amount_currency": amount,
                            "balance": amount,
                        }
                    )
                    for account, amount in (
                        (receivable.account_id, -230),
                        (self.company_data["default_account_assets"], 230),
                    )
                ],
            }
        )
        payment.action_post()
        (receivable + payment.line_ids.filtered(lambda line: line.account_id == receivable.account_id)).reconcile()
        exchange_move = receivable.matched_credit_ids.exchange_move_id
        self.assertEqual(exchange_move.company_id, self.branch)
        return exchange_move.line_ids.filtered(lambda line: line.account_id == receivable.account_id)

    def _create_note(self, active_company, user=None):
        line = self._create_exchange_line()
        companies = active_company if user else active_company + (self.branch + self.parent - active_company)
        env = self.env(user=user or self.env.user, context=dict(self.env.context, allowed_company_ids=companies.ids))
        env.invalidate_all()
        wizard = (
            env["account.exchange.difference.wizard"]
            .with_context(move_line_ids=line.ids)
            .create({"journal_id": self.branch_journal.id})
        )
        wizard.action_create_debit_credit_notes()
        reversal = line.move_id.exchange_reversal_id
        note = reversal.exchange_reversal_id
        self.assertEqual(reversal.company_id, self.branch)
        self.assertEqual(note.company_id, self.branch)
        self._check_amounts(note)
        return note

    def _check_amounts(self, note):
        self.assertAlmostEqual(note.amount_untaxed, 100, places=2)
        self.assertAlmostEqual(note.amount_total, 115, places=2)

    def test_branch_uses_the_product_of_the_parent(self):
        for company in (self.branch, self.parent):
            with self.subTest(active_company=company.name):
                self.assertEqual(self._create_note(company).invoice_line_ids.product_id, self.parent_product)

    def test_branch_uses_its_own_product(self):
        self.branch.exchange_difference_product = self.branch_product
        for company in (self.branch, self.parent):
            with self.subTest(active_company=company.name):
                self.assertEqual(self._create_note(company).invoice_line_ids.product_id, self.branch_product)

    def test_user_without_access_to_the_parent(self):
        user = new_test_user(
            self.env,
            login="branch_only",
            groups="account.group_account_invoice",
            company_id=self.branch.id,
            company_ids=[Command.set(self.branch.ids)],
        )
        self.assertEqual(self._create_note(self.branch, user=user).invoice_line_ids.product_id, self.parent_product)

    def test_note_edited_from_another_company(self):
        """The price of the note includes its taxes, whatever the active company is."""
        self.branch.exchange_difference_product = self.branch_product
        note = self._create_note(self.branch)
        line = note.with_context(allowed_company_ids=(self.parent + self.branch).ids).invoice_line_ids
        line.quantity = 2
        line.quantity = 1
        self._check_amounts(note)
