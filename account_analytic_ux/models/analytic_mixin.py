from odoo import models


class AnalyticMixin(models.AbstractModel):
    _inherit = "analytic.mixin"

    def _remove_analytic_accounts(self, accounts):
        """Return this record's analytic distribution without ``accounts``.

        A key that ends up empty is dropped, so a distribution that only held the removed
        accounts comes back as False.
        """
        self.ensure_one()
        if not self.analytic_distribution or not accounts:
            return self.analytic_distribution
        removed = set(accounts.ids)
        distribution = {}
        for key, percentage in self.analytic_distribution.items():
            kept = ",".join(account_id for account_id in key.split(",") if int(account_id) not in removed)
            if kept:
                distribution[kept] = distribution.get(kept, 0) + percentage
        return distribution or False
