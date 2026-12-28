##############################################################################
# For copyright and license notices, see __manifest__.py file in module root
# directory
##############################################################################
from odoo import api, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    def write(self, vals):
        """Take the branches along when the Tax ID of their legal entity changes."""
        if "vat" not in vals:
            return super().write(vals)
        companies = self._get_companies_of_contacts()
        # Computed before the write: afterwards the branches are no longer the same legal entity
        followers = {company: company._get_branches_following_vat().partner_id - self for company in companies}
        companies._join_parent_legal_entity(vals["vat"])
        res = super().write(vals)
        for company, partners in followers.items():
            vat = company.partner_id.vat
            partners.filtered(lambda partner: partner.vat != vat).write({"vat": vat})
        return res

    def _get_companies_of_contacts(self):
        return self.env["res.company"].sudo().with_context(active_test=False).search([("partner_id", "in", self.ids)])

    @api.constrains("vat")
    def _check_company_legal_entity_chain(self):
        """Revalidate the branch chain when a company's Tax ID changes.

        ``res.company.vat`` is a non-stored related field on the partner, so
        ``@api.constrains`` cannot watch it from the company side — it only fires on
        stored fields. The write always lands here, whether it came from the company
        form or from the partner form, so this is the one place that catches it.
        """
        self._get_companies_of_contacts()._check_legal_entity_vat_chain()
