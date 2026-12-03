# © ADHOC SA
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import UserError
from odoo.tests import tagged


@tagged("post_install", "-at_install")
class TestBranchTransferAccount(AccountTestInvoicingCommon):
    """A transfer between journals of a branch without its own transfer account.

    Odoo copies the parent accounts when it creates a branch, but a company turned into a
    branch afterwards may not have them: the transfer has to use the parent one.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.parent_company = cls.company_data["company"]
        cls.branch = cls._create_company(name="Branch", parent_id=cls.parent_company.id)
        # The branch chart template is loaded in a precommit hook, which would copy the parent accounts back
        cls.env.cr.precommit.run()
        cls.env = cls.env(context=dict(cls.env.context, allowed_company_ids=(cls.parent_company + cls.branch).ids))
        cls.branch.transfer_account_id = False
        cls.origin_journal = cls._create_branch_journal("Branch Origin", "BRO")
        cls.destination_journal = cls._create_branch_journal("Branch Destination", "BRD")

    @classmethod
    def _create_branch_journal(cls, name, code):
        journal = cls.env["account.journal"].create(
            {"name": name, "code": code, "type": "bank", "company_id": cls.branch.id}
        )
        journal.inbound_payment_method_line_ids.payment_account_id = cls.inbound_payment_method_line.payment_account_id
        journal.outbound_payment_method_line_ids.payment_account_id = (
            cls.outbound_payment_method_line.payment_account_id
        )
        return journal

    def _create_transfer(self):
        return self.env["account.payment"].create(
            {
                "payment_type": "outbound",
                "is_internal_transfer": True,
                "amount": 100.0,
                "journal_id": self.origin_journal.id,
                "destination_journal_id": self.destination_journal.id,
                "payment_method_line_id": self.origin_journal.outbound_payment_method_line_ids[:1].id,
            }
        )

    def test_transfer_uses_the_parent_account(self):
        parent_account = self.parent_company.transfer_account_id
        transfer = self._create_transfer()

        self.assertEqual(transfer.destination_account_id, parent_account)
        transfer.action_post()

        paired = transfer.paired_internal_transfer_payment_id
        lines = (transfer.move_id + paired.move_id).line_ids.filtered(lambda l: l.account_id == parent_account)
        self.assertEqual(len(lines), 2, "Both legs use the parent transfer account.")
        self.assertTrue(all(lines.mapped("reconciled")))

    def test_branch_account_wins_over_the_parent_one(self):
        branch_account = self.parent_company.transfer_account_id.copy({"code": "BRTRF"})
        self.branch.transfer_account_id = branch_account

        self.assertEqual(self._create_transfer().destination_account_id, branch_account)

    def test_draft_saved_without_account_is_confirmed(self):
        """Drafts saved before the fix have no transfer account: confirming them fills it."""
        transfer = self._create_transfer()
        transfer.destination_account_id = False

        transfer.action_post()

        self.assertEqual(transfer.destination_account_id, self.parent_company.transfer_account_id)
        self.assertEqual(transfer.state, "paid")
        self.assertTrue(transfer.paired_internal_transfer_payment_id)

    def test_no_transfer_account_anywhere(self):
        self.parent_company.transfer_account_id = False
        transfer = self._create_transfer()

        with self.assertRaisesRegex(UserError, "no internal transfer account"):
            transfer.action_post()

    def test_draft_confirmed_with_only_the_branch_active(self):
        """A user working only in the branch can confirm a draft saved without account."""
        user = self.env["res.users"].create(
            {
                "name": "Branch accountant",
                "login": "branch_accountant",
                "email": "branch_accountant@example.com",
                "company_id": self.branch.id,
                "company_ids": [(6, 0, (self.parent_company + self.branch).ids)],
                "group_ids": [(6, 0, self.env.ref("account.group_account_manager").ids)],
            }
        )
        transfer = self._create_transfer()
        transfer.destination_account_id = False
        self.env.invalidate_all()

        transfer.with_user(user).with_context(allowed_company_ids=self.branch.ids).action_post()

        self.assertEqual(transfer.destination_account_id, self.parent_company.transfer_account_id)
