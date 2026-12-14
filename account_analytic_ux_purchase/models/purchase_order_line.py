from odoo import api, models


class PurchaseOrderLine(models.Model):
    _inherit = "purchase.order.line"

    def _is_segmented_analytic_exempt(self):
        """Whether this line must not carry the project analytic account.

        Goods that enter the warehouse reach the project when they are delivered to the
        site, so imputing the purchase (and the bill that copies its distribution) would
        count the cost twice. A landed cost travels with those goods, inside the delivery,
        when ``stock_landed_costs`` is installed. Dropshipped goods and services never
        enter the warehouse: they do impute.
        """
        self.ensure_one()
        product = self.product_id
        if "landed_cost_ok" in product._fields and product.landed_cost_ok:
            return True
        return product.type == "consu" and self.order_id.picking_type_id.code != "dropship"

    @api.depends("order_id.picking_type_id")
    def _compute_analytic_distribution(self):
        super()._compute_analytic_distribution()
        ctx_project = self.env["project.project"].browse(self.env.context.get("project_id")).exists()
        for line in self:
            project = ctx_project or line.order_id.project_id
            if line.display_type or not project.use_segmented_analytics:
                continue
            if line._is_segmented_analytic_exempt():
                line.analytic_distribution = line._remove_analytic_accounts(project._get_analytic_accounts())
