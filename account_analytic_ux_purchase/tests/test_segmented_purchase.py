from odoo import Command
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests import tagged


@tagged("post_install", "-at_install")
class TestSegmentedPurchase(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # the common runs as an accountant: projects and purchases need their own groups
        cls.env.user.group_ids |= (
            cls.env.ref("project.group_project_manager")
            | cls.env.ref("purchase.group_purchase_user")
            | cls.env.ref("analytic.group_analytic_accounting")
        )
        project_model = cls.env["project.project"]
        # creating a plan adds a column to every model of the analytic mixin, so both
        # plans are created here instead of inside a test
        cls.hours_plan = project_model._ensure_analytic_plan(project_model.HOURS_PLAN_NAME)
        cls.materials_plan = project_model._ensure_analytic_plan(project_model.MATERIALS_PLAN_NAME)
        project_plan, _other_plans = cls.env["account.analytic.plan"]._get_all_plans()
        cls.project_account = cls.env["account.analytic.account"].create(
            {"name": "Obra - Proyecto", "plan_id": project_plan.id}
        )
        cls.project = project_model.create(
            {
                "name": "Obra",
                "account_id": cls.project_account.id,
                "use_segmented_analytics": True,
            }
        )
        freight_vals = {"name": "Flete", "type": "service", "purchase_method": "purchase"}
        if "landed_cost_ok" in cls.env["product.product"]._fields:
            freight_vals["landed_cost_ok"] = True
        cls.goods, cls.service, cls.freight = cls.env["product.product"].create(
            [
                {
                    "name": "Caño",
                    "type": "consu",
                    "is_storable": True,
                    "purchase_method": "purchase",
                    "standard_price": 100.0,
                },
                {"name": "Subcontrato", "type": "service", "purchase_method": "purchase"},
                freight_vals,
            ]
        )

    def _order_line(self, product, **order_vals):
        order = self.env["purchase.order"].create(
            {
                "partner_id": self.partner_a.id,
                "project_id": self.project.id,
                "order_line": [Command.create({"product_id": product.id, "product_qty": 1})],
                **order_vals,
            }
        )
        return order.order_line

    def test_goods_entering_the_warehouse_do_not_impute(self):
        """Their cost reaches the project when they are delivered to the site."""
        self.assertFalse(self._order_line(self.goods).analytic_distribution)

    def test_consumable_goods_do_not_impute_either(self):
        """The rule looks at the purchase entering the warehouse, not at stock control."""
        self.goods.is_storable = False
        self.assertFalse(self._order_line(self.goods).analytic_distribution)

    def test_landed_cost_does_not_impute(self):
        """A landed cost reaches the site inside the delivery of the goods."""
        if "landed_cost_ok" not in self.env["product.product"]._fields:
            self.skipTest("stock_landed_costs is not installed")
        self.assertFalse(self._order_line(self.freight).analytic_distribution)

    def test_service_imputes_the_project(self):
        self.assertEqual(
            self._order_line(self.service).analytic_distribution,
            {str(self.project_account.id): 100},
        )

    def test_dropshipped_goods_impute_the_project(self):
        codes = dict(self.env["stock.picking.type"]._fields["code"]._description_selection(self.env))
        if "dropship" not in codes:
            self.skipTest("stock_dropshipping is not installed")
        dropship_type = self.env["stock.picking.type"].search([("code", "=", "dropship")], limit=1)
        self.assertEqual(
            self._order_line(self.goods, picking_type_id=dropship_type.id).analytic_distribution,
            {str(self.project_account.id): 100},
        )

    def test_purchase_created_from_the_project_follows_the_same_rules(self):
        """The project can come from the context instead of the order."""
        order = (
            self.env["purchase.order"]
            .with_context(project_id=self.project.id)
            .create(
                {
                    "partner_id": self.partner_a.id,
                    "order_line": [
                        Command.create({"product_id": self.goods.id, "product_qty": 1}),
                        Command.create({"product_id": self.service.id, "product_qty": 1}),
                    ],
                }
            )
        )
        goods_line = order.order_line.filtered(lambda line: line.product_id == self.goods)
        service_line = order.order_line - goods_line
        self.assertFalse(goods_line.analytic_distribution)
        self.assertEqual(service_line.analytic_distribution, {str(self.project_account.id): 100})

    def test_bill_inherits_the_exemption(self):
        order = self._order_line(self.goods).order_id
        order.button_confirm()
        order.action_create_invoice()
        bill_line = order.invoice_ids.invoice_line_ids
        self.assertFalse(bill_line.analytic_distribution)
