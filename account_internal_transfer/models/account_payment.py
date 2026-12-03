from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class AccountPayment(models.Model):
    _inherit = "account.payment"

    is_internal_transfer = fields.Boolean(
        string="Internal Transfer",
        tracking=True,
    )

    destination_journal_id = fields.Many2one(
        comodel_name="account.journal",
        string="Destination Journal",
        domain="[('type', 'in', ('bank','cash','credit')), ('id', '!=', journal_id),('company_id', 'child_of', main_company_id),('active', '=', True)]",
        check_company=False,
    )
    destination_payment_method_line_id = fields.Many2one(
        comodel_name="account.payment.method.line",
        string="Destination Journal Payment Method",
        compute="_compute_destination_payment_method_line_id",
        store=True,
        readonly=False,
        copy=False,
        # the destination journal may belong to another branch
        check_company=False,
        help="Payment method line used on the paired payment created in the destination journal. "
        "It determines the outstanding account of that payment.",
    )
    available_destination_payment_method_line_ids = fields.Many2many(
        comodel_name="account.payment.method.line",
        compute="_compute_available_destination_payment_method_line_ids",
    )
    main_company_id = fields.Many2one(
        "res.company",
        compute="_compute_main_company",
    )
    available_partner_bank_ids = fields.Many2many(compute_sudo=True)

    @api.depends("company_id")
    def _compute_main_company(self):
        for rec in self:
            rec.main_company_id = rec.company_id.parent_id or rec.company_id

    def _get_paired_payment_type(self):
        """Payment type of the paired payment created in the destination journal."""
        self.ensure_one()
        return "inbound" if self.payment_type == "outbound" else "outbound"

    @api.depends("destination_journal_id", "payment_type", "is_internal_transfer")
    def _compute_available_destination_payment_method_line_ids(self):
        for pay in self:
            journal = pay.destination_journal_id
            if pay.is_internal_transfer and journal:
                pay.available_destination_payment_method_line_ids = journal._get_available_payment_method_lines(
                    pay._get_paired_payment_type()
                )
            else:
                pay.available_destination_payment_method_line_ids = False

    @api.depends("available_destination_payment_method_line_ids")
    def _compute_destination_payment_method_line_id(self):
        for pay in self:
            available_lines = pay.available_destination_payment_method_line_ids
            # an explicit choice is kept as long as it is still available on the destination journal
            if pay.destination_payment_method_line_id in available_lines:
                continue
            pay.destination_payment_method_line_id = available_lines[:1]

    @api.constrains("destination_payment_method_line_id", "destination_journal_id")
    def _check_destination_payment_method_line_id(self):
        for pay in self.filtered("destination_payment_method_line_id"):
            if pay.destination_payment_method_line_id not in pay.available_destination_payment_method_line_ids:
                raise ValidationError(
                    _(
                        "The destination payment method %(method)s is not available on the destination journal %(journal)s.",
                        method=pay.destination_payment_method_line_id.display_name,
                        journal=pay.destination_journal_id.display_name,
                    )
                )

    # TO DO: Check in v19+ if odoo delete the paired_internal_transfer_payment_id field, restore the field in this module
    # paired_internal_transfer_payment_id = fields.Many2one('account.payment',
    #     index='btree_not_null',
    #     help="When an internal transfer is posted, a paired payment is created. "
    #     "They are cross referenced through this field", copy=False)

    def _get_name_receipt_report(self, report_xml_id):
        """Method similar to the '_get_name_invoice_report' of l10n_latam_invoice_document
        Basically it allows different localizations to define it's own report
        This method should actually go in a sale_ux module that later can be extended by different localizations
        Another option would be to use report_substitute module and setup a subsitution with a domain
        """
        self.ensure_one()
        if self.is_internal_transfer:
            return "account_internal_transfer.report_account_transfer"
        return report_xml_id

    def _get_aml_default_display_name_list(self):
        values = super()._get_aml_default_display_name_list()
        values = [
            (
                key,
                _("Internal Transfer") if self.is_internal_transfer and key == "label" else value,
            )
            for key, value in values
        ]
        return values

    def _get_liquidity_aml_display_name_list(self):
        res = super()._get_liquidity_aml_display_name_list()
        if self.is_internal_transfer:
            if self.payment_type == "inbound":
                return [("transfer_to", _("Transfer to %s", self.journal_id.name))]
            else:  # payment.payment_type == 'outbound':
                return [("transfer_from", _("Transfer from %s", self.journal_id.name))]
        return res

    @api.depends("destination_journal_id", "is_internal_transfer")
    def _compute_available_partner_bank_ids(self):
        super()._compute_available_partner_bank_ids()
        for pay in self:
            if pay.is_internal_transfer:
                pay.available_partner_bank_ids = pay.destination_journal_id.bank_account_id

    @api.depends("is_internal_transfer", "destination_journal_id")
    def _compute_destination_account_id(self):
        super()._compute_destination_account_id()
        for pay in self:
            if pay.is_internal_transfer:
                pay.destination_account_id = pay._get_internal_transfer_account()

    def _get_internal_transfer_account(self):
        """Transfer account of the destination journal company, or of its closest parent that has one.

        Odoo copies the parent accounts when a branch is created, but a branch set up some other
        way (a company turned into a branch, for instance) may not have one of its own.
        """
        self.ensure_one()
        # sudo: the parent companies may not be among the active ones of a user working in the branch
        companies = self.destination_journal_id.company_id.sudo().parent_ids[::-1]
        return companies.filtered("transfer_account_id")[:1].transfer_account_id.with_env(self.env)

    @api.model
    def _get_trigger_fields_to_synchronize(self):
        res = super()._get_trigger_fields_to_synchronize()
        return res + ("is_internal_transfer",)

    def _create_paired_internal_transfer_payment(self):
        """When an internal transfer is posted, a paired payment is created
        with opposite payment_type and swapped journal_id & destination_journal_id.
        Both payments liquidity transfer lines are then reconciled.
        """
        if self.filtered(lambda x: x.move_id.state == "draft"):
            raise UserError(
                _(
                    "We couldn't create the paired payment because the journal entry of the original payment is in draft state."
                )
            )
        for payment in self:
            paired_payment_type = payment._get_paired_payment_type()
            # the line chosen by the user wins over the journal default and over the context hook
            destination_line = payment.destination_payment_method_line_id
            paired_method_line = (
                destination_line
                or payment.destination_journal_id._get_available_payment_method_lines(paired_payment_type)[:1]
            )
            paired_payment = payment.copy(
                {
                    "journal_id": payment.destination_journal_id.id,
                    "company_id": payment.destination_journal_id.company_id.id,
                    "destination_journal_id": payment.journal_id.id,
                    "payment_type": paired_payment_type,
                    "payment_method_line_id": paired_method_line.id,
                    # copy() carries the origin account when the field is editable (l10n_account_withholding_tax)
                    "outstanding_account_id": paired_method_line.payment_account_id.id,
                    "move_id": None,
                    "memo": payment.memo,
                    "paired_internal_transfer_payment_id": payment.id,
                    "date": payment.date,
                }
            )
            if not destination_line:
                # The payment method line ID in 'paired_payment' needs to be computed manually,
                # as it does not compute automatically.
                # This ensures not to use the same payment method line ID of the original transfer payment.
                paired_payment._compute_payment_method_line_id()
            if (
                not payment.payment_method_line_id.payment_account_id
                or not paired_payment.payment_method_line_id.payment_account_id
            ):
                raise ValidationError(
                    _("The origin or destination payment methods do not have an outstanding account.")
                )

            if not destination_line and self.env.context.get("default_payment_method_line_id"):
                paired_payment.payment_method_line_id = self.env.context.get("default_payment_method_line_id")
            paired_payment.filtered(lambda p: not p.move_id)._generate_journal_entry()
            paired_payment.move_id._post(soft=False)
            payment.paired_internal_transfer_payment_id = paired_payment
            body = _("This payment has been created from:") + payment._get_html_link()
            paired_payment.message_post(body=body)
            body = _("A second payment has been created:") + paired_payment._get_html_link()
            payment.message_post(body=body)
            payment._reconcile_paired_transfer_lines()

    def _reconcile_paired_transfer_lines(self):
        """Reconcile the transfer account lines of each payment with the ones of its paired payment.

        Resetting a leg to draft unreconciles those lines, so this runs on every confirmation and
        not only when the pair is created. Nothing happens while the other leg is not posted: the
        last leg confirmed reconciles the pair.
        """
        for payment in self:
            paired_payment = payment.paired_internal_transfer_payment_id
            # Both legs may be posted in the same batch: the first one posted finds the other
            # still in draft and skips, the second one reconciles the pair.
            if payment.move_id.state != "posted" or paired_payment.move_id.state != "posted":
                continue
            lines = (payment.move_id.line_ids + paired_payment.move_id.line_ids).filtered(
                lambda l: (l.account_id == payment.destination_account_id and not l.reconciled)
            )
            # A single open line has no counterpart here: the other one was reconciled by hand
            # with something else while this leg was in draft, and reconcile() would run for nothing.
            if len(lines) > 1:
                lines.reconcile()

    def _check_internal_transfer_account(self):
        """Fill the transfer account on drafts saved without it, or explain where to set it up.

        Without this the user only gets a generic error about a journal item without account.
        """
        for pay in self.filtered(lambda p: p.is_internal_transfer and not p.destination_account_id):
            account = pay._get_internal_transfer_account()
            if not account:
                raise UserError(
                    _(
                        "Company %(company)s has no internal transfer account. Set it up in "
                        "Accounting / Configuration / Settings / Default Accounts, with that company selected.",
                        company=pay.destination_journal_id.company_id.display_name,
                    )
                )
            pay.destination_account_id = account

    def action_post(self):
        # A transfer already posted before and without a pair comes from older data, where the destination
        # entry has no payment of its own: creating the pair now would register that entry twice.
        self._check_internal_transfer_account()
        unpaired_reposted = self.filtered(
            lambda pay: (
                pay.is_internal_transfer and not pay.paired_internal_transfer_payment_id and pay.move_id.posted_before
            )
        )
        super().action_post()
        transfers = self.filtered("is_internal_transfer")
        (transfers - unpaired_reposted).filtered(
            lambda pay: not pay.paired_internal_transfer_payment_id
        )._create_paired_internal_transfer_payment()
        # A leg reset to draft and confirmed again already has its pair: only the reconciliation
        # of the transfer lines is missing, since the reset to draft removed it.
        transfers.filtered("paired_internal_transfer_payment_id")._reconcile_paired_transfer_lines()

    def action_open_destination_journal(self):
        """Redirect the user to this destination journal.
        :return:    An action on account.move.
        """
        self.ensure_one()

        action = {
            "name": _("Destination journal"),
            "type": "ir.actions.act_window",
            "res_model": "account.journal",
            "context": {"create": False},
            "view_mode": "form",
            "target": "new",
            "res_id": self.destination_journal_id.id,
        }
        return action

    @api.depends("is_internal_transfer")
    def _compute_partner_id(self):
        super()._compute_partner_id()
        for pay in self.filtered("is_internal_transfer"):
            pay.partner_id = False
