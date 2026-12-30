##############################################################################
# For copyright and license notices, see __manifest__.py file in module root
# directory
##############################################################################
import json
import logging

from dateutil.relativedelta import relativedelta
from markupsafe import Markup, escape
from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.tools import safe_eval

_logger = logging.getLogger(__name__)


class ResCompanyInterest(models.Model):
    _name = "res.company.interest"
    _description = "Account Interest"

    company_id = fields.Many2one(
        "res.company",
        "Company",
        required=True,
        ondelete="cascade",
        default=lambda self: self.env.company,
    )
    receivable_account_ids = fields.Many2many(
        "account.account",
        string="Cuentas a Cobrar",
        help="Cuentas a Cobrar que se tendrán en cuenta para evaular la deuda",
        required=True,
        check_company=True,
        domain="[('account_type', '=', 'asset_receivable')]",
    )
    interest_product_id = fields.Many2one(
        "product.product",
        "Interest Product",
        required=True,
    )
    analytic_account_id = fields.Many2one(
        "account.analytic.account",
        "Analytic account",
    )
    rate = fields.Float(
        "First Due Interest Rate",
        required=True,
        digits=(7, 4),
        help="Interest rate applied when debt becomes due for the first time. Must be specified in decimal values "
        "(e.g., 0.10 equals 10%). This rate only applies to the period between issuance date and first due date. "
        "The determined interest depends on recurrence; if monthly, the determined interest is monthly and is "
        "prorated daily based on how many days the document was overdue.",
    )
    past_due_rate = fields.Float(
        "Subsequent Due Interest Rate",
        digits=(7, 4),
        default=False,
        help="Interest rate applied to balances already overdue for at least one period. Must be specified in decimal values (e.g., 0.10 equals 10%). Calculated for complete periods (e.g., 30 days if monthly), as the debt is considered to have been unpaid for that entire time since the first due date.",
    )
    automatic_validation = fields.Boolean(
        "Automatic Validation?",
        help="Automatic Invoice Validation?",
        default=True,
    )
    rule_type = fields.Selection(
        [
            ("daily", "Day(s)"),
            ("weekly", "Week(s)"),
            ("monthly", "Month(s)"),
            ("yearly", "Year(s)"),
        ],
        "Recurrency",
        help="Interests Invoice automatically repeat at specified interval",
        default="monthly",
    )
    interval = fields.Integer("Repeat Every", default=1, help="Repeat every (Days/Week/Month/Year)")
    next_date = fields.Date(
        "Date of Next Invoice",
        default=fields.Date.today,
    )
    domain = fields.Char(
        "Additional Filters", default="[]", help="Extra filters that will be added to the standard search"
    )
    has_domain = fields.Boolean(compute="_compute_has_domain")
    bypass_company_interest = fields.Boolean(
        help="Bypass the company interest calculation",
        default=False,
    )

    late_payment_interest = fields.Boolean(
        "Apply Late Payment Interest",
        default=False,
        help="If enabled, interest will be charged when payment has been made after the due date, even if the debt "
        "is already settled. The interest rate applied will depend on the time elapsed since the due date. If "
        "payment occurs between the first due date and subsequent due date, the applicable interest will be the "
        "'First Due Interest Rate' for the number of days between payment and first due date, and will be added "
        "in the next interest run. If payment occurs after the second due date, the applicable interest will be "
        "'Subsequent Due Interest Rate' for the number of days between payment and previous due date, and will be "
        "added in subsequent interest runs.",
    )

    @api.onchange("company_id")
    def _onchange_company_id(self):
        """Clear receivable accounts when company changes to avoid keeping accounts from previous company"""
        self.receivable_account_ids = self.receivable_account_ids.filtered(
            lambda account: self.company_id in account.company_ids
        )

    @api.model
    def _cron_recurring_interests_invoices(self):
        _logger.info("Running Interest Invoices Cron Job")
        current_date = fields.Date.today()

        # Obtiene los registros ordenados por id
        domain = [
            ("next_date", "<=", current_date),
            ("bypass_company_interest", "=", False),
        ]
        records = self.with_context(prefetch_fields=False).search(domain, order="id asc")
        total_len = len(records)
        self.env["ir.cron"]._commit_progress(remaining=total_len)

        for rec in records:
            try:
                rec.create_interest_invoices()
                self.env["ir.cron"]._commit_progress(processed=1)
            except Exception as e:
                _logger.error(
                    "Error creating interest invoices for company: %s, Error: %s", rec.company_id.name, str(e)
                )
                rec.env.cr.rollback()
                rec.company_id.message_post(
                    body=_("We couldn't run interest invoices cron job in the company: %s, Error: %s")
                    % (rec.company_id.name, str(e))
                )
                rec.bypass_company_interest = True
                rec.env.cr.commit()  # pragma pylint: disable=invalid-commit

        avoid_companies = self.with_context(prefetch_fields=False).search(
            [("next_date", "<=", current_date), ("bypass_company_interest", "=", True)]
        )
        if avoid_companies:
            company_names = ", ".join(avoid_companies.mapped("company_id.name"))
            error_message = (
                _("We couldn't run interest invoices cron job in the following companies: %s.") % company_names
            )
            avoid_companies.bypass_company_interest = False
            self.env.cr.commit()  # pragma pylint: disable=invalid-commit
            raise UserError(error_message)

    @api.model
    def _load_demo_interest_rules_for_active_companies(self):
        """Create demo monthly 8% interest rules for every active company."""
        companies = self.env["res.company"].search([("active", "=", True), ("parent_id", "=", False)])
        if not companies:
            return True

        interest_product = self.env["product.product"].search([("default_code", "=", "DEMO_INTEREST_8P")], limit=1)
        if not interest_product:
            interest_product = self.env["product.product"].create(
                {
                    "name": _("Demo Interest Product"),
                    "default_code": "DEMO_INTEREST_8P",
                    "type": "service",
                    "sale_ok": False,
                    "purchase_ok": False,
                    "list_price": 0.0,
                }
            )

        for company in companies:
            receivable_accounts = self.env["account.account"].search(
                [
                    ("account_type", "=", "asset_receivable"),
                    ("company_ids", "in", company.id),
                ]
            )

            if not receivable_accounts:
                _logger.info("Skipping demo interest rule for company %s: no receivable accounts found", company.name)
                continue

            self.create(
                {
                    "company_id": company.id,
                    "receivable_account_ids": [(6, 0, receivable_accounts.ids)],
                    "interest_product_id": interest_product.id,
                    "rate": 0.08,
                    "past_due_rate": 0.08,
                    "rule_type": "monthly",
                    "interval": 1,
                }
            )
        return True

    def _calculate_date_deltas(self, rule_type, interval):
        """
        Calcula los intervalos de fechas para la generación de intereses.
        """
        deltas = {
            "daily": relativedelta(days=interval),
            "weekly": relativedelta(weeks=interval),
            "monthly": relativedelta(months=interval),
            "yearly": relativedelta(years=interval),
        }
        return deltas.get(rule_type, relativedelta(months=interval))

    def create_interest_invoices(self):
        for rec in self:
            _logger.info("Creating Interest Invoices (id: %s, company: %s)", rec.id, rec.company_id.name)
            # hacemos un commit para refrescar cache
            # TODO ver de utilizar savepoints: https://github.com/OCA/odoo-community.org/blob/master/website/Contribution/CONTRIBUTING.rst#never-commit-the-transaction
            self.env.cr.commit()  # pragma pylint: disable=invalid-commit
            to_date = rec.next_date

            rule_type = rec.rule_type
            interval = rec.interval

            next_delta = self._calculate_date_deltas(rule_type, interval)
            from_date_delta = self._calculate_date_deltas(rule_type, -interval)

            from_date = to_date + from_date_delta

            # llamamos a crear las facturas con la compañia del interes para
            # que tome correctamente las cuentas
            rec.with_company(rec.company_id).with_context(
                default_l10n_ar_afip_asoc_period_start=from_date, default_l10n_ar_afip_asoc_period_end=to_date
            ).create_invoices(from_date, to_date)
            self._clear_processed_partner_ids_for_company(self.company_id)

            # seteamos proxima corrida en hoy mas un periodo
            rec.next_date = to_date + next_delta

    def _get_move_line_domains(self):
        self.ensure_one()
        move_line_domain = [
            # branches share the accounts of their parent
            ("company_id", "=", self.company_id.id),
            ("account_id", "in", self.receivable_account_ids.ids),
            ("partner_id.active", "=", True),
            ("parent_state", "=", "posted"),
        ]
        if self.domain:
            move_line_domain += safe_eval.safe_eval(self.domain, self._get_eval_context())
        return move_line_domain

    def _update_deuda(self, deuda, partner, key, value, detail=None):
        """
        Actualiza el diccionario de deuda para un partner específico.
        Si el partner no existe en la deuda, lo inicializa.
        Si la clave no existe para el partner, la agrega.
        """
        if partner not in deuda:
            deuda[partner] = {"values": {}, "details": []}
        deuda[partner]["values"][key] = deuda[partner]["values"].get(key, 0) + value
        if detail:
            deuda[partner]["details"].append(detail)

    def _calculate_rate(self):
        if self.past_due_rate and self.env.context.get("debt_past_period"):
            return self.past_due_rate
        return self.rate

    def _calculate_debts(self, from_date, to_date, groupby=None):
        """
        Calcula las deudas e intereses por partner.
        Retorna un diccionario estructurado con los cálculos.
        """
        # Usamos el parámetro de esta forma para evitar compartir
        # entre métodos valores mutables por defecto
        if groupby is None:
            groupby = ["partner_id"]

        deuda = {}

        interest_rate = {
            "daily": 1,
            "weekly": 7,
            "monthly": 30,
            "yearly": 360,
        }

        # Deudas de períodos anteriores
        previous_lines = self.env["account.move.line"].search(
            self._get_move_line_domains()
            + [
                ("full_reconcile_id", "=", False),
                ("amount_residual", ">", 0),
                ("date_maturity", "<", from_date),
            ]
        )
        past_due_rate = self.with_context(debt_past_period=True)._calculate_rate()
        for line in previous_lines:
            partner = line[groupby[0]] if groupby else line.partner_id
            if not partner:
                continue
            residual_amount = line.amount_residual
            interest = residual_amount * past_due_rate * self.interval
            detail = _(
                "Invoice %(invoice_name)s: Residual %(residual)s x %(interval)s periods -> Interest: %(interest)s"
            ) % {
                "invoice_name": line.move_id.name or line.move_name or "-",
                "residual": round(residual_amount, 2),
                "interval": self.interval,
                "interest": round(interest, 2),
            }
            self._update_deuda(deuda, partner, "Deuda periodos anteriores", interest, detail)

        # Intereses por el último período
        last_period_lines = self.env["account.move.line"].search(
            self._get_move_line_domains()
            + [("amount_residual", ">", 0), ("date_maturity", ">=", from_date), ("date_maturity", "<", to_date)]
        )
        for partner, amls in last_period_lines.grouped("partner_id").items():
            # each installment accrues from its own due date, in company currency
            for (move, due_date), lines in amls.grouped(lambda line: (line.move_id, line.date_maturity)).items():
                days = (to_date - due_date).days
                residual_amount = sum(lines.mapped("amount_residual"))
                interest = residual_amount * days * (self._calculate_rate() / interest_rate[self.rule_type])
                detail = _(
                    "Invoice %(invoice_name)s: Due %(due_date)s | Residual %(residual)s x %(days)s days -> Interest: %(interest)s"
                ) % {
                    "invoice_name": move.name or lines[:1].move_name or "-",
                    "due_date": due_date,
                    "residual": round(residual_amount, 2),
                    "days": days,
                    "interest": round(interest, 2),
                }
                self._update_deuda(deuda, partner, "Deuda último periodo", interest, detail)

        # Intereses por pagos tardíos
        if self.late_payment_interest:
            partial_domain = [
                # lo dejamos para NTH
                # debit_move_id. safe eval domain
                ("debit_move_id.company_id", "=", self.company_id.id),
                ("debit_move_id.partner_id.active", "=", True),
                ("debit_move_id.parent_state", "=", "posted"),
                ("debit_move_id.account_id", "in", self.receivable_account_ids.ids),
                ("credit_move_id.date", ">=", from_date),
                ("credit_move_id.date", "<", to_date),
            ]

            if self.domain:
                partial_domain.append(
                    ("debit_move_id", "any", safe_eval.safe_eval(self.domain, self._get_eval_context()))
                )

            partials = (
                self.env["account.partial.reconcile"]
                .search(partial_domain)
                .filtered(
                    lambda x: x.debit_move_id.date_maturity and x.credit_move_id.date > x.debit_move_id.date_maturity
                )
                .grouped("debit_move_id")
            )
            for move_line, parts in partials.items():
                for part in parts:
                    due_date = max(from_date, part.debit_move_id.date_maturity)

                    days = (part.credit_move_id.date - due_date).days
                    interest = part.amount * days * (self._calculate_rate() / interest_rate[self.rule_type])
                    detail = _(
                        "Payment %(payment_name)s applied to %(invoice_name)s on %(payment_date)s -> Interest: %(interest)s"
                    ) % {
                        "payment_name": part.credit_move_id.move_id.name or part.credit_move_id.name or "-",
                        "invoice_name": part.debit_move_id.move_id.name or part.debit_move_id.name or "-",
                        "payment_date": part.credit_move_id.date,
                        "interest": round(interest, 2),
                    }
                    self._update_deuda(deuda, move_line.partner_id, "Deuda pagos vencidos", interest, detail)

        return deuda

    def _search_last_journal_for_partner(self, partner, debt):
        self.ensure_one()

        # Prioridad: respetar el diario sobre el cual se emitieron las facturas
        # de deuda del partner. Buscamos el apunte más reciente del partner en
        # las cuentas a cobrar configuradas correspondiente a una factura de
        # cliente y usamos su diario.
        last_line = self.env["account.move.line"].search(
            self._get_move_line_domains()
            + [("partner_id", "=", partner.id), ("move_id.move_type", "=", "out_invoice")],
            order="date desc, id desc",
            limit=1,
        )
        if last_line.move_id.journal_id.active:
            return last_line.move_id.journal_id

        # Fallback: diario por defecto del partner/compañía si no hay facturas previas
        journal = (
            self.env["account.move"]
            .with_context(internal_type="debit_note", default_move_type="out_invoice")
            .new({"partner_id": partner.id, "move_type": "out_invoice", "company_id": self.company_id.id})
            .journal_id
        )

        # Si el journal está archivado o no coincide con las cuentas configuradas, buscar uno alternativo
        if not journal.active or self.receivable_account_ids != journal.default_account_id:
            journal = (
                self.env["account.journal"].search(
                    [
                        *self.env["account.journal"]._check_company_domain(self.company_id),
                        ("default_account_id", "in", self.receivable_account_ids.ids),
                        ("active", "=", True),
                    ],
                    limit=1,
                )
                or journal
            )

        return journal

    def create_invoices(self, from_date, to_date):
        """
        Crea facturas de intereses a cada partner basadas en los cálculos de deuda.
        Ejemplo:
            Tengo deudas viejas por 2000 (super viejas)
            el 1 facturo 1000 que vencen el 20
            el 25 pagó 400.
            Detalle de cálculo de intereses:
                * interés por todo lo viejo (2000) x el rate
                * interés de todo lo que venció en el último período ($600) x días que estuvo vencido (10 días)
                * si además marcó "late payment interest" se agrega interés por los días que pagó tarde, es decir $400 x 5 días
        """
        self.ensure_one()

        # Calcular deudas e intereses
        deuda = self._calculate_debts(from_date, to_date)

        move_line_domain = self._get_move_line_domains()
        # Check if a filter is set
        if self.domain:
            move_line_domain += safe_eval.safe_eval(self.domain, self._get_eval_context())

        total_items = len(deuda)
        batch_size = 100
        batch_start = 0
        _logger.info("%s interest invoices will be generated", total_items)

        while batch_start < total_items:
            items = list(deuda.items())
            batch = dict(items[batch_start : batch_start + batch_size])
            _logger.info("Processing batch %s to %s of %s", batch_start + 1, batch_start + len(batch), total_items)
            # Crear facturas
            processed_partner_ids = self._get_processed_partner_ids_for_company(self.company_id)

            for idx, (partner, partner_debt_data) in enumerate(batch.items(), start=batch_start):
                if partner.id in processed_partner_ids:
                    continue
                partner_values = partner_debt_data.get("values", {})
                partner_details = partner_debt_data.get("details", [])
                journal = self._search_last_journal_for_partner(partner, partner_values)

                move_vals = self._prepare_interest_invoice(partner, partner_values, to_date, journal)
                if not move_vals:
                    continue

                _logger.info(
                    "Creating Interest Invoice (%s of %s) for partner ID: %s", idx + 1, total_items, partner.id
                )

                move = self.env["account.move"].create(move_vals)
                if partner_details:
                    message_body = Markup("<ul>%s</ul>") % Markup().join(
                        [Markup("<li>%s</li>") % escape(detail) for detail in partner_details]
                    )
                    move.message_post(body=message_body)
                processed_partner_ids.append(partner.id)

                if self.automatic_validation:
                    try:
                        move.action_post()
                    except Exception as e:
                        _logger.error(f"Something went wrong creating interests invoice: {e}")
            self._set_processed_partner_ids_for_company(self.company_id, [p.id for p in batch])
            self.env.cr.commit()  # pragma pylint: disable=invalid-commit
            batch_start += batch_size

    def _prepare_info(self, to_date):
        self.ensure_one()

        # Format date to customer language
        lang_code = self.env.context.get("lang", self.env.user.lang)
        lang = self.env["res.lang"]._lang_get(lang_code)
        date_format = lang.date_format
        to_date_format = to_date.strftime(date_format)
        if not self.past_due_rate:
            res = _("Deuda Vencida al %s con tasa de interés de %s") % (to_date_format, self.rate)
        else:
            res = _(
                "Deuda Vencida al %s de periodos anteriores con tasa de interés de %s. "
                "Deuda Vencida al %s del ultimo periodo con tasa de interés de %s",
                to_date_format,
                self.past_due_rate,
                to_date_format,
                self.rate,
            )
        return res

    def _prepare_interest_invoice(self, partner, debt, to_date, journal):
        """
        Retorna un diccionario con los datos para crear la factura
        """
        self.ensure_one()

        if (
            (not debt.get("Deuda periodos anteriores") or debt.get("Deuda periodos anteriores") <= 0)
            and (not debt.get("Deuda último periodo") or debt.get("Deuda último periodo") <= 0)
            and (not debt.get("Deuda pagos vencidos") or debt.get("Deuda pagos vencidos") <= 0)
        ):
            _logger.info("Debt is negative, skipping...")
            return

        comment = self._prepare_info(to_date)
        fpos = partner.property_account_position_id
        taxes = self.interest_product_id.taxes_id._filter_taxes_by_company(self.company_id)
        tax_id = fpos.map_tax(taxes)
        invoice_vals = {
            "move_type": "out_invoice",
            "currency_id": self.company_id.currency_id.id,
            "partner_id": partner.id,
            "fiscal_position_id": fpos.id,
            "user_id": partner.user_id.id or False,
            "company_id": self.company_id.id,
            "journal_id": journal.id,
            "invoice_origin": "Interests Invoice",
            "invoice_payment_term_id": False,
            "narration": self.interest_product_id.name + ".\n" + comment,
            "invoice_line_ids": [
                (
                    0,
                    0,
                    {
                        "product_id": self.interest_product_id.id,
                        "quantity": 1.0,
                        "price_unit": value,
                        "partner_id": partner.id,
                        "name": key,
                        "analytic_distribution": {self.analytic_account_id.id: 100.0}
                        if self.analytic_account_id.id
                        else False,
                        "tax_ids": [(6, 0, tax_id.ids)],
                    },
                )
                for key, value in debt.items()
                if isinstance(value, (int, float)) and value > 0
            ],
        }

        # hack para evitar modulo glue con l10n_latam_document
        # hasta el momento tenemos feedback de dos clientes uruguayos de que los ajustes por intereses
        # se hacen comoo factura normal y no ND. Si eventualmente otros clintes solicitan ND tendremos
        # que analizar hacerlo parametrizable y además cambios en validación electrónica con DGI
        # porque actualmente exige vincular una factura original (implementar poder pasar indicadores globales)
        if (
            journal.country_code != "UY"
            and journal._fields.get("l10n_latam_use_documents")
            and journal.l10n_latam_use_documents
        ):
            debit_note = self.env["account.move"].new(
                {
                    "move_type": "out_invoice",
                    "journal_id": journal.id,
                    "partner_id": partner.id,
                    "company_id": self.company_id.id,
                }
            )
            document_types = debit_note.l10n_latam_available_document_type_ids.filtered(
                lambda x: x.internal_type == "debit_note"
            )
            invoice_vals["l10n_latam_document_type_id"] = (
                document_types and document_types[0]._origin.id or debit_note.l10n_latam_document_type_id.id
            )

        return invoice_vals

    @api.depends("domain")
    def _compute_has_domain(self):
        for rec in self:
            domain = rec.domain or "[]"
            evaluated_domain = safe_eval.safe_eval(domain, self._get_eval_context())
            rec.has_domain = len(evaluated_domain) > 0

    def _get_eval_context(self):
        """Prepare the context used when evaluating python code
        :returns: dict -- evaluation context given to safe_eval
        """
        return {
            "context_today": safe_eval.datetime.datetime.today,
            "datetime": safe_eval.datetime,
            "dateutil": safe_eval.dateutil,
            "relativedelta": safe_eval.dateutil.relativedelta.relativedelta,
            "time": safe_eval.time,
        }

    def _get_processed_partner_ids_for_company(self, company_id):
        param_key = "account_interest.company_processed_partner_ids"
        param = self.env["ir.config_parameter"].sudo().search([("key", "=", param_key)], limit=1)
        if not param:
            return []

        try:
            value = json.loads(param.value)
        except Exception:
            return []

        return value.get(str(company_id.id), [])

    def _set_processed_partner_ids_for_company(self, company_id, partner_ids):
        param_key = "account_interest.company_processed_partner_ids"
        IrConfigParam = self.env["ir.config_parameter"].sudo()
        param = IrConfigParam.search([("key", "=", param_key)], limit=1)
        if not param:
            value = {}
        else:
            try:
                value = json.loads(param.value)
            except Exception:
                value = {}

        value[str(company_id.id)] = list(set(value.get(str(company_id.id), []) + partner_ids))
        if param:
            param.write({"value": json.dumps(value)})
        else:
            IrConfigParam.create({"key": param_key, "value": json.dumps(value)})

    def _clear_processed_partner_ids_for_company(self, company_id):
        param_key = "account_interest.company_processed_partner_ids"
        param = self.env["ir.config_parameter"].sudo().search([("key", "=", param_key)], limit=1)
        if not param:
            return
        try:
            value = json.loads(param.value)
        except Exception:
            value = {}
        value.pop(str(company_id.id), None)
        param.write({"value": json.dumps(value)})
