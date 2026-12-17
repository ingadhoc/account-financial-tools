from odoo import _, api, fields, models
from odoo.exceptions import UserError


class AccountPayment(models.Model):
    _inherit = "account.payment"

    state = fields.Selection(
        selection_add=[("paid", "In Process"), ("reconciled", "Paid")],
        help="Shows two things about the payment.\n"
        "The color tells if it is applied: it is applied when the payment is already settled against a debt "
        "(an invoice, a vendor bill or a credit note). Green: applied. Yellow: not applied to any debt yet, "
        "for example an advance payment.\n"
        "The text tells if the payment is paid or still in process. Paid: its journal item is reconciled with the "
        "bank statement, or the payment went straight to the cash or bank account and there is nothing to "
        "reconcile. In Process: it is still missing to be reconciled with the statement.",
    )

    def _is_direct_to_liquidity(self):
        """The payment goes straight to the cash, bank or card account: there is no statement to reconcile it with."""
        self.ensure_one()
        if not self.outstanding_account_id or self.outstanding_account_type == "asset_cash":
            return True
        return self.journal_id.default_account_id in self._seek_for_lines()[0].account_id

    def _is_bank_reconciled(self):
        """Whether the liquidity side of a posted payment is settled, regardless of the debt it is applied to."""
        self.ensure_one()
        liquidity, _counterpart, _writeoff = self._seek_for_lines()
        if liquidity and self._is_direct_to_liquidity():
            return True
        return self.move_id.company_currency_id.is_zero(sum(liquidity.mapped("amount_residual")))

    def _compute_state(self):
        super()._compute_state()
        # Core also marks as reconciled a payment applied to settled invoices even if its bank movement is not
        # reconciled: the state follows only the bank reconciliation, the debt is told by is_reconciled.
        for pay in self.filtered(lambda p: p.move_id and p.state in ("paid", "reconciled")):
            pay.state = "reconciled" if pay._is_bank_reconciled() else "paid"

    @api.onchange("available_journal_ids")
    def _onchange_available_journal_ids(self):
        """Fix the use case where a journal only suitable for one kind of operation (lets said inbound) is selected
        and then the user selects "outbound" type, the journals remains selected."""
        if not self.journal_id or self.journal_id not in self.available_journal_ids._origin:
            self.journal_id = self.available_journal_ids._origin[:1]

    def _check_payment_state(self):
        if not self.env.context.get("force_delete") and any(m.state not in ("draft", "canceled") for m in self):
            raise UserError(_("You cannot delete this payment, you should set it back to draft first."))

    def unlink(self):
        # Checked before super(): core unlinks the journal entry first, and that trips
        # _check_move_id with a misleading message before any ondelete method runs.
        # Module uninstall passes force_delete, so it is not blocked.
        self._check_payment_state()
        return super().unlink()

    def _compute_available_journal_ids(self):
        super()._compute_available_journal_ids()
        for pay in self:
            if not pay.available_journal_ids:
                raise UserError(
                    _("No journals available for company %s and payment type %s.")
                    % (pay.company_id.name, dict(pay._fields["payment_type"].selection).get(pay.payment_type))
                )

    def action_post(self):
        # Odoo genera el asiento del pago sólo como efecto colateral del write del state
        # (account/models/account_payment.py::write). Si al pago le borraron el asiento a mano y su
        # state ya no es draft/paid, action_post no escribe nada y el asiento no se regenera nunca:
        # al borrar el asiento el pago queda sin residual y _compute_state lo marca reconciled, que
        # ningún filtered() de action_post alcanza. Lo forzamos acá.
        # Va ANTES del super() a propósito: lo que corre después trabaja sobre el asiento del pago
        # —account_payment_pro._reconcile_after_post lo reconcilia contra la deuda—, así que
        # regenerarlo al final deja el pago con asiento nuevo pero desconciliado de la factura que
        # saldaba.
        missing_move = self.filtered(
            lambda pay: (
                not pay.move_id and pay.outstanding_account_id and pay.state not in ("draft", "canceled", "rejected")
            )
        )
        if missing_move:
            missing_move._generate_journal_entry()
            for payment in missing_move:
                payment.move_id.date = payment.date
            missing_move.move_id.filtered(lambda move: move.state == "draft").action_post()
        res = super().action_post()
        # Payments that go straight to the cash or bank account have no reconciliation step: they end up reconciled.
        for pay in self.filtered(lambda p: p.state == "paid" and p.move_id):
            if pay._is_direct_to_liquidity() and pay._seek_for_lines()[0]:
                pay.state = "reconciled"
        return res
