# © ADHOC SA
# License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl).
from lxml import etree
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.addons.account_ux.models.account_account import (
    PARENT_ACCOUNT_HIDDEN_LIST_FIELDS,
    PARENT_ACCOUNT_HIDDEN_NODES,
)
from odoo.exceptions import UserError
from odoo.tests import tagged


@tagged("post_install", "-at_install")
class TestParentAccounts(AccountTestInvoicingCommon):
    """An account with children only groups other accounts, so it stays archived like the core charts do."""

    def _new_account(self, code, **vals):
        return self.env["account.account"].create(
            {"code": code, "name": f"Cuenta {code}", "account_type": "asset_current", **vals}
        )

    def test_assigning_a_parent_archives_it(self):
        parent = self._new_account("9100")
        child = self._new_account("9101", parent_id=parent.id)
        self.assertFalse(parent.active)

        other_parent = self._new_account("9200")
        child.parent_id = other_parent
        self.assertFalse(other_parent.active)

    def test_archived_parent_cannot_be_used_in_entries(self):
        parent = self._new_account("9100")
        self._new_account("9101", parent_id=parent.id)
        move = self.env["account.move"].create(
            {
                "line_ids": [
                    (0, 0, {"account_id": self.company_data["default_account_revenue"].id, "credit": 10.0}),
                    (0, 0, {"account_id": self.company_data["default_account_assets"].id, "debit": 10.0}),
                ]
            }
        )
        with self.assertRaises(UserError):
            move.line_ids[1].account_id = parent

    def test_parent_with_children_cannot_be_unarchived(self):
        parent = self._new_account("9100")
        self._new_account("9101", parent_id=parent.id)
        with self.assertRaises(UserError):
            parent.active = True

    def test_account_with_entries_cannot_become_parent(self):
        used = self.company_data["default_account_revenue"]
        self.init_invoice("out_invoice", amounts=[100.0], post=True)
        with self.assertRaises(UserError):
            self._new_account("9101", parent_id=used.id)
        self.assertTrue(used.active)

    def test_account_of_a_journal_cannot_become_parent(self):
        used = self.company_data["default_journal_sale"].default_account_id
        with self.assertRaises(UserError):
            self._new_account("9101", parent_id=used.id)
        self.assertTrue(used.active)

    def test_account_of_a_tax_cannot_become_parent(self):
        used = self.company_data["default_tax_sale"].invoice_repartition_line_ids.account_id
        with self.assertRaises(UserError):
            self._new_account("9101", parent_id=used.id)
        self.assertTrue(used.active)

    def test_account_without_children_can_be_unarchived(self):
        parent = self._new_account("9100")
        child = self._new_account("9101", parent_id=parent.id)
        child.parent_id = False
        parent.active = True
        self.assertTrue(parent.active)

    def test_is_parent_account_follows_children(self):
        parent = self._new_account("9100")
        self.assertFalse(parent.is_parent_account)
        child = self._new_account("9101", parent_id=parent.id)
        self.assertTrue(parent.is_parent_account)
        child.active = False
        self.assertTrue(parent.is_parent_account)
        child.parent_id = False
        self.assertFalse(parent.is_parent_account)

    def test_inactive_filter_excludes_parents(self):
        parent = self._new_account("9100")
        self._new_account("9101", parent_id=parent.id)
        unused = self._new_account("9200", active=False)
        Account = self.env["account.account"]
        inactive = Account.search([("active", "=", False), ("is_parent_account", "=", False)])
        self.assertIn(unused, inactive)
        self.assertNotIn(parent, inactive)
        parents = Account.search([("is_parent_account", "=", True), ("active", "in", [True, False])])
        self.assertIn(parent, parents)
        self.assertNotIn(unused, parents)

    def test_dropdown_shows_the_account_name_without_its_parents(self):
        parent = self._new_account("9100", name="Caja y bancos")
        child = self._new_account("9101", name="Banco Galicia", parent_id=parent.id, description="Cuenta en pesos")
        display_name = child.with_context(formatted_display_name=True).display_name
        self.assertIn("Banco Galicia", display_name)
        self.assertNotIn("Caja y bancos", display_name)
        self.assertIn("--Cuenta en pesos--", display_name)
        # The search still matches the parent names, as in core.
        self.assertIn(child, self.env["account.account"].search([("display_name", "ilike", "Caja y bancos")]))

    def test_form_hides_fields_from_other_modules_on_parents(self):
        arch = etree.fromstring(self.env["account.account"].get_view(view_type="form")["arch"])
        for xpath in PARENT_ACCOUNT_HIDDEN_NODES:
            for node in arch.xpath(xpath):
                self.assertIn("is_parent_account", node.get("invisible", ""))

    def test_list_hides_settings_on_parents(self):
        self.env.user.group_ids += self.env.ref("base.group_multi_currency")
        view = self.env.ref("account.view_account_list")
        arch = etree.fromstring(self.env["account.account"].get_view(view.id, "list")["arch"])
        settings = ["reconcile", "non_trade", "tax_ids", "currency_id", "is_monetary"]
        own_xpaths = [f"//field[@name='{name}']" for name in settings]
        for xpath in own_xpaths + PARENT_ACCOUNT_HIDDEN_LIST_FIELDS:
            nodes = arch.xpath(xpath)
            # The other columns depend on the installed modules
            if xpath in own_xpaths:
                self.assertTrue(nodes, f"{xpath} is missing in the list")
            for node in nodes:
                for attr in ("invisible", "readonly"):
                    self.assertIn("is_parent_account", node.get(attr, ""), f"{xpath} {attr}")
