from odoo import models


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    def _is_segmented_analytic_exempt(self):
        """A landed cost billed from the project must not impute.

        It is added to the cost of the goods and reaches the site with the delivery, so
        imputing the bill too would count it twice.
        """
        self.ensure_one()
        if "landed_cost_ok" not in self.product_id._fields:
            return False
        return self.is_landed_costs_line or self.product_id.landed_cost_ok

    def _compute_analytic_distribution(self):
        super()._compute_analytic_distribution()
        project = self.env["project.project"].browse(self.env.context.get("project_id")).exists()
        if not project.use_segmented_analytics:
            return
        for line in self:
            if line.analytic_distribution and line._is_segmented_analytic_exempt():
                line.analytic_distribution = line._remove_analytic_accounts(project._get_analytic_accounts())
