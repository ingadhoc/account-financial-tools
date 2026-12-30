from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    payment_term_surcharge_product_id = fields.Many2one(
        "product.product",
        "Surcharge Product",
    )

    payment_term_surcharge_invoice_auto_post = fields.Boolean()

    def _get_payment_term_surcharge_company(self):
        """Closest company in the hierarchy with a surcharge product. The product and its auto post option are both
        taken from it, so a branch without its own product works as its parent company."""
        self.ensure_one()
        # sudo: a user of the branch may not have access to the parent company
        company = self.sudo()
        return next((c for c in reversed(company.parent_ids) if c.payment_term_surcharge_product_id), company)
