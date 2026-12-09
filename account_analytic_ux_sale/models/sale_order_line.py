from odoo import models


class SaleOrderLine(models.Model):
    _inherit = "sale.order.line"

    def _timesheet_create_project_account_vals(self, project):
        vals = super()._timesheet_create_project_account_vals(project)
        if project.use_segmented_analytics:
            # the project born from the order gets its own Hours and Materials accounts,
            # instead of sharing the ones of the order's project
            for fname in project._get_segmented_plan_fnames():
                vals.pop(fname, None)
        return vals
