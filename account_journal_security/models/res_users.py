##############################################################################
# For copyright and license notices, see __manifest__.py file in module root
# directory
##############################################################################
from odoo import api, fields, models

JOURNAL_SECURITY_FIELDS = {"journal_ids", "modification_journal_ids"}


class Users(models.Model):
    _inherit = "res.users"

    journal_ids = fields.Many2many(
        "account.journal",
        "journal_security_journal_users",
        "user_id",
        "journal_id",
        string="Allowed Journals (Total Restriction)",
        help="Totally restricted journals this user can see and use.",
        context={"active_test": False},
    )

    modification_journal_ids = fields.Many2many(
        "account.journal",
        "journal_security_journal_modification_users",
        "user_id",
        "journal_id",
        string="Allowed Journals (Modification Restriction)",
        help="Modification restricted journals this user can create, edit or delete records in.",
        context={"active_test": False},
    )

    @api.model_create_multi
    def create(self, vals_list):
        users = super().create(vals_list)
        if any(JOURNAL_SECURITY_FIELDS.intersection(vals) for vals in vals_list):
            users._get_security_journals()._check_journal_users_restriction()
        return users

    def write(self, vals):
        if not JOURNAL_SECURITY_FIELDS.intersection(vals):
            return super().write(vals)
        # The journal constraint does not run when the relation is written from the user side
        journals = self._get_security_journals()
        res = super().write(vals)
        journals |= self._get_security_journals()
        if journals:
            journals._check_journal_users_restriction()
        return res

    def _get_security_journals(self):
        users = self.sudo()
        return users.journal_ids | users.modification_journal_ids
