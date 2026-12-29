from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestAccrualLabel(TransactionCase):
    def _bills_to_receive_label(self, lang):
        self.env["res.lang"]._activate_lang(lang)
        account = self.env["account.account"].search([], limit=1)
        entry = {"cogs_vals": [], "inventory_vals": [], "accrual_vals": [{"account_id": account.id, "balance": -100.0}]}
        report = self.env["account.stock.valuation.report"].with_context(lang=lang)
        accrual, _pending = report._format_accrual_data({"bill_to_receive": entry})
        return accrual["lines"][0]["display_name"]

    def test_bills_to_receive_label(self):
        self.assertEqual(self._bills_to_receive_label("es_419"), "Facturas a recibir")
        # Other languages keep the translation of Odoo
        self.assertNotEqual(self._bills_to_receive_label("pt_BR"), "Bills to Receive")
