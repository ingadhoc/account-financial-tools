##############################################################################
# For copyright and license notices, see __manifest__.py file in module root
# directory
##############################################################################
from odoo import SUPERUSER_ID, Command, _, api, fields, models
from odoo.exceptions import ValidationError
from odoo.fields import Domain


class AccountJournal(models.Model):
    _inherit = "account.journal"

    user_ids = fields.Many2many(
        "res.users",
        "journal_security_journal_users",
        "journal_id",
        "user_id",
        # string='Restricted to Users',
        string="Totally allowed to",
        help="If choose some users, then this journal and the information"
        " related to it will be only visible for those users.",
        copy=False,
        context={"active_test": False},
    )

    modification_user_ids = fields.Many2many(
        "res.users",
        "journal_security_journal_modification_users",
        "journal_id",
        "user_id",
        string="Modifications allowed to",
        help="If choose some users, then only this users will be allow to "
        " create, write or delete accounting data related of this journal. "
        "Information will still be visible for other users.",
        copy=False,
        context={"active_test": False},
    )

    journal_restriction = fields.Selection(
        [("none", "None"), ("modification", "Modification"), ("total", "Total")],
        string="Restriction Type",
        compute="_compute_journal_restriction",
        inverse="_inverse_journal_restriction",
        readonly=False,
    )

    @api.depends()
    def _compute_journal_restriction(self):
        for rec in self:
            if rec.user_ids:
                rec.journal_restriction = "total"
            elif rec.modification_user_ids:
                rec.journal_restriction = "modification"
            else:
                rec.journal_restriction = "none"

    def _inverse_journal_restriction(self):
        # One write per journal: moving users in two steps trips the exclusivity check
        for rec in self:
            if rec.journal_restriction == "none":
                vals = {"user_ids": [Command.clear()], "modification_user_ids": [Command.clear()]}
            elif rec.journal_restriction == "total" and rec.modification_user_ids:
                vals = {
                    "user_ids": [Command.set(rec.modification_user_ids.ids)],
                    "modification_user_ids": [Command.clear()],
                }
            elif rec.journal_restriction == "modification" and rec.user_ids:
                vals = {
                    "modification_user_ids": [Command.set(rec.user_ids.ids)],
                    "user_ids": [Command.clear()],
                }
            else:
                continue
            rec.write(vals)

    @api.constrains("user_ids", "modification_user_ids")
    def _check_journal_users_restriction(self):
        # Access domains are cached per user: drop them so the change applies now
        self.env.flush_all()
        self.env.transaction.invalidate_ormcache()
        self.env.transaction.invalidate_access_cache()
        env_user = self.env.user
        # sudo: the user may no longer see the journal
        for rec in self.sudo():
            if rec.user_ids and rec.modification_user_ids:
                raise ValidationError(
                    _(
                        "Journal %(journal)s can not have both total and modification restrictions.",
                        journal=rec.name,
                    )
                )
            if env_user.id == SUPERUSER_ID:
                continue
            journal_users = rec.user_ids or rec.modification_user_ids
            if journal_users and env_user not in journal_users:
                raise ValidationError(
                    _(
                        "You can not restrict journal %(journal)s without including yourself.",
                        journal=rec.name,
                    )
                )

    @api.model
    def _search(self, domain, offset=0, limit=None, order=None, **kwargs):
        """
        Para que usuarios los usuarios no puedan elegir diarios donde no puedan
        escribir, modificamos la funcion search. No lo hacemos por regla de
        permiso ya que si no pueden ver los diarios termina dando errores en
        cualquier lugar que se use un campo related a algo del diario
        """
        # journal_security: available journals on payments; limit=1: default journal on create.
        # Applies under sudo too, because core computes those journals with sudo.
        if self.env.uid != SUPERUSER_ID and (self.env.context.get("journal_security") or limit == 1):
            uid = self.env.uid
            domain = (
                Domain(domain)
                & (Domain("user_ids", "=", False) | Domain("user_ids", "in", [uid]))
                & (Domain("modification_user_ids", "=", False) | Domain("modification_user_ids", "in", [uid]))
            )
        return super()._search(domain, offset, limit, order, **kwargs)

    @api.onchange("journal_restriction")
    def unset_modification_user_ids(self):
        """
        Al cambiar una opción por otra, limpiar el campo M2M
        que se oculta para evitar conflictos al guardar.
        """
        if self.journal_restriction == "modification":
            self.modification_user_ids = self.user_ids
            self.user_ids = None
        elif self.journal_restriction == "total":
            self.user_ids = self.modification_user_ids
            self.modification_user_ids = None
        else:
            # Es necesario que se limpien ambos campos cuando se seleccione
            # "Ninguna", sino no se guardan los cambios.
            self.user_ids = None
            self.modification_user_ids = None
