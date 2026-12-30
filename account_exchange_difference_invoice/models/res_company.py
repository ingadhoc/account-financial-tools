from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    exchange_difference_product = fields.Many2one("product.product")

    def _get_exchange_difference_product(self):
        """Product of the closest company in the hierarchy that has it set, so branches use the one of their parent
        company unless they set their own."""
        self.ensure_one()
        # sudo: a user of the branch may not have access to the parent company
        companies = reversed(self.sudo().parent_ids)
        product = next((c.exchange_difference_product for c in companies if c.exchange_difference_product), False)
        return product.sudo(self.env.su) if product else self.env["product.product"]
