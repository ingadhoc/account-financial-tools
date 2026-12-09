from odoo.addons.stock.tests.common import TestStockCommon
from odoo.tests import tagged


@tagged("post_install", "-at_install")
class TestSegmentedAnalytics(TestStockCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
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

    def test_segmented_project_exposes_only_its_project_account(self):
        """What the standard copies to sales, invoices, purchases and expenses is the
        project account alone: Hours and Materials stay on the project."""
        self.assertTrue(self.project[self.hours_fname])
        self.assertTrue(self.project[self.materials_fname])
        self.assertEqual(self.project._get_analytic_accounts(), self.project_account)
        self.assertEqual(self.project._get_analytic_distribution(), {str(self.project_account.id): 100})

    def test_plain_project_keeps_every_account(self):
        plain = self.env["project.project"].create(
            {
                "name": "Obra sin segmentar",
                "account_id": self.project_account.id,
                self.hours_fname: self.project[self.hours_fname].id,
                self.materials_fname: self.project[self.materials_fname].id,
            }
        )
        self.assertFalse(plain.use_segmented_analytics)
        self.assertEqual(
            plain._get_analytic_accounts(),
            self.project_account | self.project[self.hours_fname] | self.project[self.materials_fname],
        )

    def test_projects_with_the_same_name_get_their_own_accounts(self):
        twin = self.env["project.project"].create({"name": "Obra", "use_segmented_analytics": True})
        self.assertTrue(twin[self.hours_fname])
        self.assertNotEqual(twin[self.hours_fname], self.project[self.hours_fname])
        self.assertNotEqual(twin[self.materials_fname], self.project[self.materials_fname])

    def test_copy_gets_its_own_accounts(self):
        """A project born from a template or from a duplicate must not share the accounts
        of the one it was copied from."""
        copies = self.project.copy() | self.project.copy()
        self.assertEqual(copies.mapped("use_segmented_analytics"), [True, True])
        accounts = copies.mapped(self.hours_fname) | copies.mapped(self.materials_fname)
        self.assertEqual(len(accounts), 4)
        self.assertFalse(accounts & (self.project[self.hours_fname] | self.project[self.materials_fname]))

    def test_timesheet_lands_on_hours(self):
        employee = self.env["hr.employee"].create({"name": "Obrero"})
        timesheet = self.env["account.analytic.line"].create(
            {
                "name": "jornada",
                "project_id": self.project.id,
                "employee_id": employee.id,
                "unit_amount": 8.0,
            }
        )
        self.assertEqual(timesheet.account_id, self.project_account)
        self.assertEqual(timesheet[self.hours_fname], self.project[self.hours_fname])
        self.assertFalse(timesheet[self.materials_fname])

    def test_delivery_lands_on_materials(self):
        picking = self.PickingObj.create(
            {
                "picking_type_id": self.picking_type_out.id,
                "location_id": self.stock_location.id,
                "location_dest_id": self.customer_location.id,
                "project_id": self.project.id,
            }
        )
        picking.picking_type_id.analytic_costs = True
        product = self.env["product.product"].create({"name": "Caño", "standard_price": 100.0})
        self.MoveObj.create(
            {
                "product_id": product.id,
                "product_uom_qty": 3,
                "product_uom": self.uom_unit.id,
                "picking_id": picking.id,
                "location_id": self.stock_location.id,
                "location_dest_id": self.customer_location.id,
            }
        )
        picking.action_confirm()
        picking.button_validate()

        analytic_line = picking.move_ids.analytic_account_line_ids
        self.assertEqual(analytic_line.account_id, self.project_account)
        self.assertEqual(analytic_line[self.materials_fname], self.project[self.materials_fname])
        self.assertFalse(analytic_line[self.hours_fname])
