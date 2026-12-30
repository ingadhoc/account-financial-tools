from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.tests import tagged


@tagged("post_install", "-at_install")
class TestSegmentedSale(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # the common runs as an accountant: projects and sales need their own groups
        cls.env.user.group_ids |= (
            cls.env.ref("project.group_project_manager")
            | cls.env.ref("sales_team.group_sale_salesman")
            | cls.env.ref("analytic.group_analytic_accounting")
        )
        project_model = cls.env["project.project"]
        # creating a plan adds a column to every model of the analytic mixin, so both
        # plans are created here instead of inside a test
        cls.hours_plan = project_model._ensure_analytic_plan(project_model.HOURS_PLAN_NAME)
        cls.materials_plan = project_model._ensure_analytic_plan(project_model.MATERIALS_PLAN_NAME)
        cls.hours_fname = cls.hours_plan._column_name()
        cls.materials_fname = cls.materials_plan._column_name()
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
        cls.service, cls.project_service = cls.env["product.product"].create(
            [
                {"name": "Instalación", "type": "service", "invoice_policy": "order"},
                {
                    "name": "Obra llave en mano",
                    "type": "service",
                    "invoice_policy": "order",
                    "service_tracking": "project_only",
                },
            ]
        )

    def _order(self, product):
        return self.env["sale.order"].create(
            {
                "partner_id": self.partner_a.id,
                "project_id": self.project.id,
                "order_line": [Command.create({"product_id": product.id, "product_uom_qty": 1})],
            }
        )

    def test_order_line_carries_only_the_project_account(self):
        """The invoice of this order inherits what the line holds: its line takes the
        distribution from the order line (``_related_analytic_distribution``). The
        invoice created from the project is covered by the next test."""
        order = self._order(self.service)
        self.assertEqual(order.order_line.analytic_distribution, {str(self.project_account.id): 100})

    def test_invoice_created_from_the_project_carries_only_the_project_account(self):
        invoice = (
            self.env["account.move"]
            .with_context(project_id=self.project.id)
            .create(
                {
                    "move_type": "out_invoice",
                    "partner_id": self.partner_a.id,
                    "invoice_date": fields.Date.context_today(self.env.user),
                    "invoice_line_ids": [
                        Command.create({"product_id": self.service.id, "quantity": 1, "price_unit": 100.0})
                    ],
                }
            )
        )
        self.assertEqual(
            invoice.invoice_line_ids.analytic_distribution,
            {str(self.project_account.id): 100},
        )

    def test_generated_project_does_not_inherit_the_segmented_accounts(self):
        """A project generated from an order copies the plan columns of the order's
        project. The segmented ones must not travel: the new project gets its own.

        The project generation itself is not exercised here on purpose: with
        ``sale_timesheet_ux`` installed, an order that already has a project reuses it
        instead of generating one, so only these values would tell the two apart.
        """
        line = self._order(self.project_service).order_line
        self.assertNotIn(self.hours_fname, line._timesheet_create_project_account_vals(self.project))
        self.assertNotIn(self.materials_fname, line._timesheet_create_project_account_vals(self.project))

        # the same columns on a project that is not segmented do travel, as in the standard
        plain = self.env["project.project"].create(
            {
                "name": "Obra sin segmentar",
                self.hours_fname: self.project[self.hours_fname].id,
                self.materials_fname: self.project[self.materials_fname].id,
            }
        )
        vals = line._timesheet_create_project_account_vals(plain)
        self.assertEqual(vals[self.hours_fname], self.project[self.hours_fname].id)
        self.assertEqual(vals[self.materials_fname], self.project[self.materials_fname].id)

    def test_landed_cost_billed_from_the_project_does_not_impute(self):
        if "landed_cost_ok" not in self.env["product.product"]._fields:
            self.skipTest("stock_landed_costs is not installed")
        freight, service = self.env["product.product"].create(
            [
                {"name": "Flete", "type": "service", "landed_cost_ok": True},
                {"name": "Subcontrato", "type": "service"},
            ]
        )
        bill = (
            self.env["account.move"]
            .with_context(project_id=self.project.id)
            .create(
                {
                    "move_type": "in_invoice",
                    "partner_id": self.partner_a.id,
                    "invoice_date": fields.Date.context_today(self.env.user),
                    "invoice_line_ids": [
                        Command.create({"product_id": freight.id, "quantity": 1, "price_unit": 200.0}),
                        Command.create({"product_id": service.id, "quantity": 1, "price_unit": 300.0}),
                    ],
                }
            )
        )
        freight_line = bill.invoice_line_ids.filtered(lambda line: line.product_id == freight)
        service_line = bill.invoice_line_ids - freight_line
        self.assertFalse(freight_line.analytic_distribution)
        self.assertEqual(service_line.analytic_distribution, {str(self.project_account.id): 100})
