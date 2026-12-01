from ast import literal_eval
from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain
from odoo.tools import SQL

# Valid values of the Movement Type filter.
LINE_TYPE_STOCK_MOVE = "stock_move"
LINE_TYPE_PRODUCT_VALUE = "product_value"
VALID_LINE_TYPES = (LINE_TYPE_STOCK_MOVE, LINE_TYPE_PRODUCT_VALUE)

# Context key carrying the Stock Move Types filter, read by every place that narrows
# the Stock Moves component (report, drill-down and closing).
STOCK_MOVE_TYPES_CTX = "stock_valuation_stock_move_types"
# Context key making the quantity search of products include archived ones, like
# ``_get_valuation_product_domain`` does.
INCLUDE_ARCHIVED_QTY_CTX = "stock_valuation_include_archived_qty"
# Context key scoping the accruals to a set of products (report filters and partial
# closing), read by ``res.company._get_accrual_candidate_lines``.
ACCRUAL_PRODUCT_CTX = "stock_valuation_accrual_product_ids"


class StockValuationReport(models.AbstractModel):
    _inherit = "account.stock.valuation.report"

    # -- Client action entry point --------------------------------------------
    @api.model
    def get_report_values(
        self,
        date=False,
        product_ids=None,
        categ_ids=None,
        cost_methods=None,
        valuations=None,
        line_types=None,
        stock_move_types=None,
    ):
        """Extend the standard signature (``date`` only) with the report filters. All
        of them are optional: with none, the standard is used as is.

        ``stock_move_types`` only applies to stock moves, so it forces the Movement Type
        filter to Stock Moves."""
        self = self.with_context(allowed_company_ids=self.env.company.ids)
        stock_move_types = self._normalize_stock_move_types(stock_move_types)
        if stock_move_types:
            line_types = [LINE_TYPE_STOCK_MOVE]
            self = self.with_context(**{STOCK_MOVE_TYPES_CTX: stock_move_types})
        data = self._get_report_data(
            date=date,
            product_ids=product_ids,
            categ_ids=categ_ids,
            cost_methods=cost_methods,
            valuations=valuations,
            line_types=line_types,
        )
        self._add_variation_drilldown_types(
            data,
            date,
            {
                "product_ids": product_ids,
                "categ_ids": categ_ids,
                "cost_methods": cost_methods,
                "valuations": valuations,
            },
        )
        return {"data": data, "context": {}}

    def _get_report_data(
        self,
        date=False,
        product_category=False,
        warehouse=False,
        product_ids=None,
        categ_ids=None,
        cost_methods=None,
        valuations=None,
        line_types=None,
    ):
        """Build the report data, honouring the filters.

        With no filter, the standard code runs untouched, so there is no regression.
        With filters, the filtered path applies two scoped changes: (A) it restricts
        ``valued_products``, and (B) it rebuilds the Stock Variation section per origin
        when the Movement Type filter is on.

        MAINTENANCE NOTE: the filtered path is a copy of
        ``account/report/account_stock_valuation_report.py::_get_report_data`` (v20.0) and
        has to be re-synced on Odoo upgrades. ``test_no_filters_matches_filter_all``
        covers that drift. The Accruals section follows the product filters, and is left
        out with the Movement Type filter: accruals are neither stock moves nor value
        adjustments.

        Being a copy, it does NOT go through the standard ``_get_report_data``: a module
        that extends the report by overriding that method would be silently skipped
        whenever a filter is active. Hook the HELPERS instead — ``_get_filtered_valued_products``,
        ``_get_report_accounting_data``, ``_get_variation_balances_by_account``,
        ``_get_variation_aml_vals`` — which both paths do share.
        """
        self = self.with_context(**{INCLUDE_ARCHIVED_QTY_CTX: True})
        line_types = self._normalize_line_types(line_types)
        if not any([product_ids, categ_ids, cost_methods, valuations, line_types]):
            return super()._get_report_data(date=date, product_category=product_category, warehouse=warehouse)

        company = self.env.company
        date = self._normalize_report_date(date)

        # -- (A) Products scoped by the filters --------------------------------
        valued_products = self._get_filtered_valued_products(
            company, date, product_ids, categ_ids, cost_methods, valuations
        )

        # A filter matching ZERO products has to stop here.
        if not valued_products:
            return self._empty_valuation_report_data(company)

        # With a product filter on, the Initial Balance reads only the journal items
        # attributable to those products. The Movement Type filter does NOT count as
        # one: it scopes no product, and dropping the no-product balance there would
        # break the starting point of the breakdown per origin.
        product_scope = bool(product_ids or categ_ids or cost_methods or valuations)
        scoped_company = company._with_valuation_products(valued_products)
        accounts_by_product = scoped_company._get_accounts_by_product(date or None)
        inventory_data = scoped_company.get_inventory_value(at_date=date or None)
        accounting_data = self._get_report_accounting_data(
            scoped_company, accounts_by_product, valued_products, date, product_scope
        )

        accounts = inventory_data.keys() | accounting_data.keys()
        account_ids = {acc.id for acc in accounts}
        valuation_account_ids = set(account_ids)

        initial_balance = {
            "label": _("Initial Balance"),
            "value": 0,
            "lines_by_account_id": defaultdict(lambda: {"value": 0}),
        }
        ending_stock = {
            "label": _("Ending Stock"),
            "value": 0,
            "lines_by_account_id": defaultdict(lambda: {"value": 0}),
        }

        for account in accounts:
            opening_balance = accounting_data.get(account, 0)
            ending_balance = inventory_data.get(account, 0)
            if opening_balance:
                initial_balance["value"] += opening_balance
                initial_balance["lines_by_account_id"][account.id]["value"] += opening_balance
            if ending_balance:
                ending_stock["value"] += ending_balance
                ending_stock["lines_by_account_id"][account.id]["value"] += ending_balance

        report_data = {
            "company_id": company.id,
            "currency_id": company.currency_id.id,
            "company_inventory_valuation": company.inventory_valuation,
            "ending_stock": ending_stock,
            "initial_balance": initial_balance,
        }

        # The Inventory Loss section is not filtered, but it has to keep showing.
        inventory_loss = self._get_inventory_loss_section(date)
        if inventory_loss:
            report_data["inventory_loss"] = inventory_loss
            account_ids.update(line["account_id"] for line in inventory_loss["lines"])

        pending_cogs_vals = []
        if not line_types:
            accrual, pending_cogs_vals = self._format_accrual_data(
                company.with_context(**{ACCRUAL_PRODUCT_CTX: valued_products.ids})._get_accrual_data(
                    date=date, post=False
                )
            )
            if accrual:
                account_ids.update(self._get_line_account_ids(accrual["lines"]))
                report_data["accrual"] = accrual

        # -- (B) Stock Variation section ---------------------------------------
        if line_types:
            # Movement Type filter: the variation is broken down per origin. Stock
            # Moves is the unaccounted physical moves; Product Value is the REMAINDER
            # (native total variation minus the stock part), which catches revaluations
            # with and without ``move_id``.
            filtered_balances = self._get_variation_balances_by_account(
                company, valued_products, accounts_by_product, date, line_types, inventory_data, accounting_data
            )
            stock_valuation_account_vals = self._get_variation_aml_vals(company, filtered_balances)
            # Ending Stock is projected as Initial Balance + filtered variation, so the
            # report adds up: filtered per origin it stops being the real state of the
            # stock and becomes the booked value it would have if ONLY that portion were
            # booked, which is exactly what the entry generated with this filter books.
            # Initial Balance is left alone: it is the already booked starting point, a
            # balance with no origin (historical entries do not record which origin they
            # come from), not a flow.
            ending_stock["value"] = 0
            ending_stock["lines_by_account_id"] = defaultdict(lambda: {"value": 0})
            for account in accounts | filtered_balances.keys():
                projected = accounting_data.get(account, 0) + filtered_balances.get(account, 0)
                if not projected:
                    continue
                account_ids.add(account.id)
                ending_stock["value"] += projected
                ending_stock["lines_by_account_id"][account.id]["value"] += projected
        else:
            # With a product filter the variation is built from the attributable balance
            # computed above, not by delegating to the standard: that one recomputes the
            # balance on its own, so it would bring back the whole account balance and the
            # report would not add up.
            # The pending COGS of the accruals are netted as in the standard report.
            stock_valuation_account_vals = self._get_variation_aml_vals(
                company,
                self._get_total_variation_balance(
                    company,
                    date,
                    inventory_data,
                    accounting_data,
                    extra_aml_vals_list=company._get_location_valuation_vals(date) + pending_cogs_vals,
                ),
            )

        account_ids.update(vals["account_id"] for vals in stock_valuation_account_vals)
        stock_variation = {
            "label": _("Stock Variation"),
            "value": sum(
                vals["balance"] for vals in stock_valuation_account_vals if vals["account_id"] in valuation_account_ids
            ),
            "lines": self._get_balance_lines_by_account(stock_valuation_account_vals),
        }

        accounts_read_data = self.env["account.account"].search_read(
            [("id", "in", list(account_ids))],
            ["id", "name", "code", "display_name"],
        )
        report_data.update(
            accounts_by_id={acc_data["id"]: acc_data for acc_data in accounts_read_data},
            stock_variation=stock_variation,
        )
        return report_data

    def _get_inventory_loss_section(self, date):
        """The standard Inventory Loss section, which ``stock_account`` only adds in its own
        ``_get_report_data`` and so the filtered path does not reach. ``False`` when the
        company has no inventory loss location with a valuation account."""
        if not self._must_include_inventory_loss():
            return False
        lines_by_account_id = defaultdict(lambda: {"debit": 0, "credit": 0})
        value = 0
        for vals in self._get_inventory_loss_aml_vals(date):
            debit = vals["balance"] if vals["balance"] > 0 else 0
            credit = -vals["balance"] if vals["balance"] < 0 else 0
            value -= debit
            lines_by_account_id[vals["account_id"]]["debit"] += debit
            lines_by_account_id[vals["account_id"]]["credit"] += credit
        return {
            "label": _("Inventory Loss"),
            "value": value,
            "lines": [
                {"account_id": account_id, "debit": vals["debit"], "credit": vals["credit"]}
                for account_id, vals in lines_by_account_id.items()
            ],
        }

    # -- Drill-down ------------------------------------------------------------
    @api.model
    def action_open_account_ledger(self, account_id, date=False, filters=None):
        """Initial Balance to the General Ledger of that account, up to the report date.

        The General Ledger lives in ``account_reports`` (enterprise). The module does
        not declare it in ``depends``, so it is resolved at runtime and falls back to
        the journal items list when it is not installed.

        With a product filter on, it opens the journal items of the filtered products
        instead, the ones that add up to the line: the General Ledger cannot be filtered
        by product.
        """
        account = self.env["account.account"].browse(int(account_id)).exists()
        if not account:
            raise UserError(self.env._("The account no longer exists."))
        filters = filters or {}
        product_filters = [filters.get(key) for key in ("product_ids", "categ_ids", "cost_methods", "valuations")]
        products = None
        if any(product_filters):
            products = self._get_filtered_valued_products(
                self.env.company, self._normalize_report_date(date), *product_filters
            )
        else:
            general_ledger = self.env.ref(
                "account_reports.action_account_report_general_ledger", raise_if_not_found=False
            )
            if general_ledger:
                return self._get_account_ledger_action(account, date)
        # Journal items filtered by account and date (and by product, when filtered). An
        # account can be shared by several companies, the report is built for one.
        domain = [
            ("account_id", "=", account.id),
            ("company_id", "=", self.env.company.id),
            ("parent_state", "=", "posted"),
        ]
        if products is not None:
            domain.append(("product_id", "in", products.ids))
        if date:
            domain.append(("date", "<=", date))
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Journal Items - %(account)s", account=account.display_name),
            "res_model": "account.move.line",
            "domain": domain,
            "views": [(False, "list"), (False, "form")],
            "context": {"search_default_group_by_account": 1},
        }

    def _get_account_ledger_action(self, account, date=False):
        """General Ledger action scoped to the account and the report date, following
        enterprise's own pattern
        (``account_journal_dashboard.action_open_bank_balance_in_gl``).

        The action's ``context`` carries ``report_id``, which the ``account_reports``
        client action reads to know which report to open
        (``AccountReportController.setup``: ``this.action.context.report_id``). It has
        to be MERGED into: replacing it leaves the General Ledger with no ``report_id``
        and the view breaks on open. The account is scoped with
        ``default_filter_accounts`` (the report's own accounts filter, by code) and the
        date through the report ``options``, since the General Ledger looks at neither
        ``search_default_*`` nor ``date_to`` from the context.
        """
        action = self.env["ir.actions.actions"]._for_xml_id("account_reports.action_account_report_general_ledger")
        action_context = action.get("context") or {}
        if isinstance(action_context, str):
            action_context = literal_eval(action_context)
        action["context"] = dict(action_context, default_filter_accounts=account.code)
        if date:
            gl_report = self.env.ref("account_reports.general_ledger_report", raise_if_not_found=False)
            if gl_report:
                # The General Ledger is a range report: a 'single' cut-off takes it to
                # date_to = report date and date_from = start of the fiscal year (see
                # ``_init_options_date``), with the previous balance on its own initial
                # balance line.
                options = gl_report.get_options({"date": {"mode": "single", "filter": "custom", "date_to": date}})
                action["params"] = {"options": options, "ignore_session": True}
        return action

    @api.model
    def action_open_variation_stock_moves(self, account_id, date=False, filters=None):
        """Variation to the unaccounted stock moves booked to that account.

        Same scope as the variation's Stock Moves component: products whose valuation
        account is the one on the line, done moves inside the valued perimeter, with no
        entry and up to the report date. Honours the report's active filters."""
        stock_move_types = self._normalize_stock_move_types((filters or {}).get("stock_move_types"))
        if stock_move_types:
            self = self.with_context(**{STOCK_MOVE_TYPES_CTX: stock_move_types})
        company, products, account = self._get_drilldown_scope(account_id, date, filters)
        if not products:
            return self._empty_drilldown_action("stock.move", account)
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Unaccounted Stock Moves - %(account)s", account=account.display_name),
            "res_model": "stock.move",
            "domain": list(self._get_variation_stock_moves_domain(company, products, date)),
            "views": [
                (self.env.ref("stock_account.stock_move_view_list_valuation").id, "list"),
                (False, "form"),
            ],
            "context": {"search_default_groupby_product_id": 1},
        }

    @api.model
    def action_open_variation_product_values(self, account_id, date=False, filters=None):
        """Variation to the unaccounted value adjustments (``product.value``) of the
        products booked to that account. It is the other origin of the variation: cost
        changes on the product and manual adjustments of a move's value."""
        company, products, account = self._get_drilldown_scope(account_id, date, filters)
        if not products:
            return self._empty_drilldown_action("product.value", account)
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Unaccounted Value Adjustments - %(account)s", account=account.display_name),
            "res_model": "product.value",
            "domain": list(self._get_variation_product_values_domain(company, products, date)),
            "views": [(False, "list"), (False, "form")],
        }

    # -- Drill-down domains (shared with the three-dots menu count) -------------
    def _get_variation_stock_moves_domain(self, company, products, date):
        """Unaccounted moves of those products, inside the valued perimeter and up to
        the report date."""
        domain = self._get_unaccounted_moves_base_domain(company, products, date)
        domain &= self._get_valued_directions_domain()
        if self.env.context.get(STOCK_MOVE_TYPES_CTX):
            # Same scope as the Stock Moves component: the selected types.
            domain &= self._get_line_type_move_domain(products, [LINE_TYPE_STOCK_MOVE])
        return domain

    def _get_variation_product_values_domain(self, company, products, date):
        """Unaccounted value adjustments of those products, up to the report date: the
        ones making up the Product Value component.

        Left out:

        - The adjustments of unaccounted moves: they are part of the move's value, in
          the Stock Moves component.
        - The adjustments with nothing to book (``product.value._get_booking_value``),
          such as a cost change with no stock on hand. A product with only those gets
          no drill-down.
        """
        domain = self._get_unaccounted_product_values_base_domain(company, products, date)
        # ``adjustment`` is computed, and so is the booking value: neither can be a domain
        # leaf. In ``sudo()``, as the drill-down runs for accounting users.
        currency = company.currency_id
        product_values = self.env["product.value"].sudo().search(domain)
<<<<<<< 5ff67feb702a3aed28065a4161d0ab8718dca38e
        product_values = product_values.filtered(lambda value: not currency.is_zero(value._get_booking_value()))
        return Domain([("id", "in", product_values.ids)])
||||||| 9942fd248f8c8f5a4465523aad9c8b2003896a18
        product_values = product_values.filtered(
            lambda value: not currency.is_zero(value.delta) and not currency.is_zero(value._get_booking_value())
        )
        return Domain([("id", "in", product_values.ids)])
=======
        product_values = product_values.filtered(lambda value: not currency.is_zero(value.delta))
        booking_values = product_values._get_booking_values()
        return Domain(
            [("id", "in", [value_id for value_id, amount in booking_values.items() if not currency.is_zero(amount)])]
        )
>>>>>>> 737cc8bfd1e79b8a2d40f1a59e9ff9b23770c313

    def _get_unaccounted_product_values_base_domain(self, company, products, date):
        """Unaccounted value adjustments of those products up to the report date, before
        leaving out the ones with nothing to book. An adjustment points either at the
        product (price change) or at one of its moves; the latter only when the move is
        already booked."""
        domain = Domain(
            [
                ("account_move_id", "=", False),
                ("company_id", "=", company.id),
            ]
        ) & (
            Domain([("move_id", "=", False), ("product_id", "in", products.ids)])
            | Domain([("move_id.product_id", "in", products.ids), ("move_id.related_account_move_id", "!=", False)])
        )
        if date:
            domain &= Domain([("date", "<=", date)])
        return domain

    def _add_variation_drilldown_types(self, data, date, filters):
        """Flag on each variation line which drill-downs have records to show, under the
        ``drilldown_types`` key.

        A line with none gets no three-dots menu from the client action: nothing to show,
        no menu. That is the case of the counterpart account line —which shows up in the
        section because the variation entry has two legs
        (``_prepare_inventory_aml_vals``) but has no products booked to it— and also of a
        valuation account whose difference has no pending detail left.
        """
        lines = (data.get("stock_variation") or {}).get("lines") or []
        if not lines:
            return
        company = self.env.company
        date = self._normalize_report_date(date)
        products_by_account = self._get_products_by_valuation_account(company, date, filters)
        all_products = self.env["product.product"].union(products_by_account.values())
        product_ids_by_type = self._get_variation_drilldown_product_ids(company, all_products, date)
        for line in lines:
            account = self.env["account.account"].browse(line["account_id"])
            account_product_ids = set(products_by_account.get(account, self.env["product.product"]).ids)
            line["drilldown_types"] = [
                line_type for line_type, product_ids in product_ids_by_type.items() if product_ids & account_product_ids
            ]

    def _get_variation_drilldown_product_ids(self, company, products, date):
        """``{line_type: product ids}``: for each drill-down type, the products with at
        least one record to show. Resolved once for the products of every line, instead
        of one search per line and type.

        It runs in ``sudo``: the report is read by accounting users, who may have no read
        access on ``stock.move``, and an ``AccessError`` here would break the whole
        report. Access is evaluated as usual when the action is opened.
        """
        if not products:
            return {}
        return {
            line_type: get_product_ids(company, products, date)
            for line_type, get_product_ids in self._get_drilldown_checks()
        }

    def _get_drilldown_checks(self):
        """``(line_type, product ids getter)`` of every origin the variation drills down
        to. A method so a module adding an origin extends the list instead of rewriting
        ``_get_variation_drilldown_product_ids``; keep it aligned with
        ``_get_valid_line_types`` and with the ``_variationDrilldowns`` map on the JS side."""
        return [
            (LINE_TYPE_STOCK_MOVE, self._get_variation_stock_moves_product_ids),
            (LINE_TYPE_PRODUCT_VALUE, self._get_variation_product_values_product_ids),
        ]

    def _get_variation_stock_moves_product_ids(self, company, products, date):
        """Products with unaccounted moves, same scope as
        ``_get_variation_stock_moves_domain``."""
        domain = self._get_variation_stock_moves_domain(company, products, date)
        groups = self.env["stock.move"].sudo()._read_group(list(domain), ["product_id"])
        return {product.id for (product,) in groups}

    def _get_variation_product_values_product_ids(self, company, products, date):
        """Products with unaccounted value adjustments, same scope as
<<<<<<< 5ff67feb702a3aed28065a4161d0ab8718dca38e
        ``_get_variation_product_values_domain``, in SQL: it runs for every product of the
        report. ``adjustment`` is computed, so it is rebuilt from the stored columns the way
        ``product.value._compute_adjustment`` does, and ``is_zero`` means below half the
        currency rounding. A move adjustment books something only when the move is
        incoming or outgoing (``product.value._get_booking_value``)."""
||||||| 9942fd248f8c8f5a4465523aad9c8b2003896a18
        ``_get_variation_product_values_domain``, resolved in SQL as far as possible: it
        runs for every product of the report.

        The ``delta`` filter goes to SQL: it is ``value - previous_value``, both stored,
        and ``is_zero`` means below half the currency rounding. A missing
        ``previous_value`` reads as zero, as in the ORM. A move adjustment books its
        ``delta`` when the move is incoming or outgoing and nothing otherwise
        (``product.value._get_booking_value``), so it is settled in SQL too. Only price
        changes need the quantity on hand at their date: that is checked in Python, for
        the products not found yet, stopping at the first one with something to book.
        """
=======
        ``_get_variation_product_values_domain``, resolved in SQL as far as possible: it
        runs for every product of the report.

        The ``delta`` filter goes to SQL: it is ``value - previous_value``, both stored,
        and ``is_zero`` means below half the currency rounding. A missing
        ``previous_value`` reads as zero, as in the ORM. A move adjustment books its
        ``delta`` when the move is incoming or outgoing and nothing otherwise
        (``product.value._get_booking_value``), so it is settled in SQL too. Only price
        changes need the quantity on hand at their date: for the products not found yet,
        product price changes are resolved in one batch
        (``product.value._get_booking_values``) and lot price changes one by one, stopping
        at the first one with something to book.
        """
>>>>>>> 737cc8bfd1e79b8a2d40f1a59e9ff9b23770c313
        ProductValue = self.env["product.value"].sudo()
        query = ProductValue._search(self._get_unaccounted_product_values_base_domain(company, products, date))
        table = query.table
        query.add_where(
            SQL(
                "ABS(CASE WHEN %(move_id)s IS NULL THEN (COALESCE(%(new_cost)s, 0) - COALESCE(%(old_cost)s, 0)) "
                "* COALESCE(%(quantity)s, 0) ELSE COALESCE(%(new_value)s, 0) - COALESCE(%(old_value)s, 0) END) >= %(half)s",
                move_id=table["move_id"],
                new_cost=table["new_cost"],
                old_cost=table["old_cost"],
                quantity=table["quantity"],
                new_value=table["new_value"],
                old_value=table["old_value"],
                half=company.currency_id.rounding / 2,
            )
        )
        query.add_where(
            SQL("(%s IS NULL OR %s OR %s)", table["move_id"], table["move_id"]["is_in"], table["move_id"]["is_out"])
        )
<<<<<<< 5ff67feb702a3aed28065a4161d0ab8718dca38e
        rows = self.env.execute_query(query.select(table["product_id"], table["move_id"]["product_id"]))
        return {product_id for row in rows for product_id in row if product_id} & set(products.ids)
||||||| 9942fd248f8c8f5a4465523aad9c8b2003896a18
        rows = self.env.execute_query(
            query.select(
                SQL.identifier(table, "id"),
                SQL.identifier(table, "product_id"),
                SQL.identifier(move_alias, "product_id"),
            )
        )
        product_ids = {move_product_id for __, __, move_product_id in rows if move_product_id}
        price_change_ids = defaultdict(list)
        for value_id, product_id, move_product_id in rows:
            if not move_product_id and product_id not in product_ids:
                price_change_ids[product_id].append(value_id)
        currency = company.currency_id
        for product_id, value_ids in price_change_ids.items():
            if any(not currency.is_zero(value._get_booking_value()) for value in ProductValue.browse(value_ids)):
                product_ids.add(product_id)
        return product_ids & set(products.ids)
=======
        rows = self.env.execute_query(
            query.select(
                SQL.identifier(table, "id"),
                SQL.identifier(table, "product_id"),
                SQL.identifier(move_alias, "product_id"),
            )
        )
        product_ids = {move_product_id for __, __, move_product_id in rows if move_product_id}
        price_change_ids = defaultdict(list)
        for value_id, product_id, move_product_id in rows:
            if not move_product_id and product_id not in product_ids:
                price_change_ids[product_id].append(value_id)
        currency = company.currency_id
        price_changes = ProductValue.browse(
            [value_id for value_ids in price_change_ids.values() for value_id in value_ids]
        )
        # Product price changes go in one batch. Lot price changes read the lot's
        # quantity record by record, so they keep stopping at the first one with
        # something to book, and only for the products the batch did not find.
        lot_price_changes = price_changes.filtered("lot_id")
        product_price_changes = price_changes - lot_price_changes
        booking_values = product_price_changes._get_booking_values()
        for value in product_price_changes:
            if not currency.is_zero(booking_values[value.id]):
                product_ids.add(value.product_id.id)
        for value in lot_price_changes:
            if value.product_id.id not in product_ids and not currency.is_zero(value._get_booking_value()):
                product_ids.add(value.product_id.id)
        return product_ids & set(products.ids)
>>>>>>> 737cc8bfd1e79b8a2d40f1a59e9ff9b23770c313

    def _get_drilldown_scope(self, account_id, date, filters):
        """Company, products and account of the drill-down. The products are the
        report's, with the active filters applied, narrowed down to the ones whose
        valuation account is THAT one."""
        company = self.env.company
        account = self.env["account.account"].browse(int(account_id)).exists()
        if not account:
            raise UserError(self.env._("The account no longer exists."))
        date = self._normalize_report_date(date)
        products_by_account = self._get_products_by_valuation_account(company, date, filters)
        scoped = products_by_account.get(account, self.env["product.product"])
        return company, scoped, account

    def _get_products_by_valuation_account(self, company, date, filters):
        """The report's products grouped by their valuation account.

        Resolved once per call: the three-dots count needs the scope of EVERY line, and
        recomputing the products line by line would be the same search over and over.
        """
        filters = filters or {}
        products = self._get_filtered_valued_products(
            company,
            date,
            filters.get("product_ids"),
            filters.get("categ_ids"),
            filters.get("cost_methods"),
            filters.get("valuations"),
        )
        accounts_by_product = (
            company._with_valuation_products(products)._get_accounts_by_product(date or None) if products else {}
        )
        products_by_account = {}
        for product, accounts in accounts_by_product.items():
            account = accounts.get("valuation")
            if not account:
                continue
            products_by_account[account] = products_by_account.get(account, self.env["product.product"]) | product
        return products_by_account

    def _get_report_accounting_data(self, company, accounts_by_product, products, at_date, product_scope):
        """Booked value per valuation account: the Initial Balance the report starts from.

        With a product filter on, only the journal items of THOSE products: several
        products share a valuation account, so the whole account balance would drag in
        the value already booked for the other ones (task 64440). The portion with no
        product is left out, not estimated.

        Without it, the standard's account balance, portion with no product included: the
        Movement Type filter scopes no product, and dropping the no-product balance there
        would break the starting point of the breakdown per origin.

        ``company`` has to be scoped to ``products`` (``_with_valuation_products``) for the
        standard balance to cover their accounts only.

        Shared with the closing entry (``res.company``), which has to book exactly the
        variation the report shows.
        """
        if product_scope:
            return company._get_attributable_accounting_value(
                self._get_valuation_accounts(accounts_by_product), products, at_date=at_date or None
            )
        return company.get_inventory_accounting_value(at_date=at_date or None)

    def _get_valuation_accounts(self, accounts_by_product):
        """Valuation accounts involved in that set of products."""
        return self.env["account.account"].browse(
            {accounts["valuation"].id for accounts in accounts_by_product.values() if accounts.get("valuation")}
        )

    def _normalize_report_date(self, date):
        """Cut-off date as the report handles it: ``date``, or ``False`` when it is
        today (the standard treats today as no cut-off)."""
        if isinstance(date, str):
            date = fields.Date.from_string(date)
        if date == fields.Date.context_today(self):
            return False
        return date

    def _empty_drilldown_action(self, res_model, account):
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("No records - %(account)s", account=account.display_name),
            "res_model": res_model,
            "domain": [("id", "=", False)],
            "views": [(False, "list"), (False, "form")],
        }

    # -- Filtering helpers -----------------------------------------------------
    def _empty_valuation_report_data(self, company):
        """A report at zero, for a filter matching no product, with the shape the client
        action expects."""
        return {
            "company_id": company.id,
            "currency_id": company.currency_id.id,
            "company_inventory_valuation": company.inventory_valuation,
            "ending_stock": {"label": _("Ending Stock"), "value": 0, "lines_by_account_id": {}},
            "initial_balance": {"label": _("Initial Balance"), "value": 0, "lines_by_account_id": {}},
            "stock_variation": {"label": _("Stock Variation"), "value": 0, "lines": []},
            "accounts_by_id": {},
        }

    def _normalize_line_types(self, line_types):
        """Keep the valid types only. Both of them (or none that is useful) means no
        Movement Type filter at all."""
        if not line_types:
            return []
        valid = self._get_valid_line_types()
        selected = [lt for lt in line_types if lt in valid]
        if set(selected) >= set(valid):
            return []
        return selected

    def _normalize_stock_move_types(self, stock_move_types):
        """Keep the valid types only. Unlike Movement Type, selecting all of them is
        still a filter: internal moves and dropshipping belong to no type."""
        if not stock_move_types:
            return []
        valid = self._get_stock_move_type_domains()
        return [move_type for move_type in stock_move_types if move_type in valid]

    def _get_stock_move_type_domains(self):
        """``{type: stock.move domain}`` of the Stock Move Types filter. Keep it aligned
        with ``stockMoveTypeOptions`` on the JS side."""
        return {
            "purchase": Domain("is_dropship", "=", False)
            & (Domain("location_usage", "=", "supplier") | Domain("location_dest_usage", "=", "supplier")),
            "sale": Domain("is_dropship", "=", False)
            & (Domain("location_usage", "=", "customer") | Domain("location_dest_usage", "=", "customer")),
            # Any move against an adjustment or loss location; scraps have their own type.
            "inventory": Domain("is_scrap", "=", False)
            & (Domain("location_usage", "=", "inventory") | Domain("location_dest_usage", "=", "inventory")),
            "scrap": Domain("is_scrap", "=", True),
            "production": Domain("location_usage", "=", "production")
            | Domain("location_dest_usage", "=", "production"),
            # Only the standard inter-company transit location, which has no company.
            "intercompany_transit": (
                Domain("location_usage", "=", "transit") & Domain("location_id.company_id", "=", False)
            )
            | (Domain("location_dest_usage", "=", "transit") & Domain("location_dest_id.company_id", "=", False)),
        }

    def _get_stock_move_types_domain(self):
        """Moves of the types selected in the context, or no restriction without it."""
        stock_move_types = self.env.context.get(STOCK_MOVE_TYPES_CTX)
        if not stock_move_types:
            return Domain.TRUE
        domains = self._get_stock_move_type_domains()
        return Domain.OR(domains[move_type] for move_type in stock_move_types)

    def _get_valid_line_types(self):
        """The origins the variation can be broken down into. A method and not the module
        constant so a third origin can be added by inheritance — a currency revaluation,
        for one (task 58212) — without rewriting ``_normalize_line_types``. Keep it aligned
        with ``_get_drilldown_checks`` and with ``lineTypeOptions`` on the JS side."""
        return VALID_LINE_TYPES

    def _get_filtered_valued_products(self, company, date, product_ids, categ_ids, cost_methods, valuations):
        """The standard ``valued_products`` search plus the product/category domain, and
        the costing method / valuation type filtered in Python (compute fields with no
        usable ``search``).

        With any of those filters on, the products with a booked balance on their
        valuation account are added (``_get_booked_products``), even with no stock at the
        date or archived: the filtered Initial Balance has to bring their journal items.

        With the Stock Move Types filter on, the products with pending moves of those
        types are added too (``_get_pending_move_products``).
        """
        # sudo and valuation context as in the standard: ``qty_available`` expands kit
        # BoMs that an accounting user cannot read, and kits are never valued on their own.
        valued_product_context = (
            self.env["product.product"]
            .sudo()
            .with_company(company)
            .with_context(skip_kit_qty_available=True)
            ._with_valuation_context()
        )
        if date:
            valued_product_context = valued_product_context.with_context(at_date=date, to_date=date)
        domain = Domain(company._get_inventory_valuation_products_domain())
        domain &= self._get_valuation_report_extra_domain(product_ids, categ_ids)
        valued_products = valued_product_context.search(domain)
        if any([product_ids, categ_ids, cost_methods, valuations]):
            valued_products |= self._get_booked_products(company, date, product_ids, categ_ids).with_env(
                valued_products.env
            )
        if self.env.context.get(STOCK_MOVE_TYPES_CTX):
            valued_products |= self._get_pending_move_products(company, date, product_ids, categ_ids).with_env(
                valued_products.env
            )

        # ``cost_method`` is a compute with no search, and ``valuation.search`` only
        # takes ``=`` with a single value, hence the filtering in Python. Reading the
        # fields keeps the fallback to the company defaults when the category has no
        # property set.
        if cost_methods:
            valued_products = valued_products.filtered(lambda p: p.cost_method in cost_methods)
        if valuations:
            valued_products = valued_products.filtered(lambda p: p.valuation in valuations)
        return valued_products

    def _get_booked_products(self, company, date, product_ids, categ_ids):
        """Storable products matching the Product / Category filters, archived ones
        included, with a posted balance on their own valuation account up to the date.

        Non-storable products are left out on purpose: their journal items on a
        valuation account belong to no product line of the report, like the ones with
        no product.
        """
        products = (
            self.env["product.product"]
            .sudo()
            .with_company(company)
            .with_context(active_test=False)
            .search(
                Domain([("is_storable", "=", True)]) & self._get_valuation_report_extra_domain(product_ids, categ_ids)
            )
        )
        if not products:
            return products
        # Only the valuation accounts: with no Product / Category filter ``products`` is
        # the whole catalog, and grouping every journal item with a product would scan
        # the whole history. The account comes from the category, so one product each.
        valuation_accounts = self.env["account.account"]
        for categ_products in products.grouped("categ_id").values():
            valuation_accounts |= categ_products[:1].with_company(company)._get_product_accounts()["stock_valuation"]
        domain = Domain(
            [
                ("account_id", "in", valuation_accounts.ids),
                ("product_id", "in", products.ids),
                ("company_id", "=", company.id),
                ("parent_state", "=", "posted"),
            ]
        )
        if date:
            domain &= Domain([("date", "<=", date)])
        groups = self.env["account.move.line"].sudo()._read_group(domain, ["account_id", "product_id"], ["balance:sum"])
        booked = products.browse()
        for account, product, balance in groups:
            if company.currency_id.is_zero(balance) or product in booked:
                continue
            if product.with_company(company)._get_product_accounts()["stock_valuation"] == account:
                booked |= product
        return booked

    def _get_pending_move_products(self, company, date, product_ids, categ_ids):
        """Valued products matching the Product / Category filters, archived ones
        included, with unaccounted moves of the selected Stock Move Types up to the date.

        They may have no stock at the date: a receipt and a sale of the same quantity
        leave the product at zero and net out, but filtered by type they no longer do.
        """
        product_domain = Domain(company._get_inventory_valuation_products_domain())
        product_domain &= self._get_valuation_report_extra_domain(product_ids, categ_ids)
        domain = Domain(
            [
                ("related_account_move_id", "=", False),
                ("company_id", "=", company.id),
                ("state", "=", "done"),
            ]
        ) & Domain("product_id", "any", product_domain)
        if date:
            domain &= Domain([("date", "<=", date)])
        domain &= self._get_valued_directions_domain() & self._get_stock_move_types_domain()
        groups = self.env["stock.move"].sudo()._read_group(domain, ["product_id"])
        return self.env["product.product"].sudo().with_company(company).browse([product.id for (product,) in groups])

    def _get_valuation_report_extra_domain(self, product_ids, categ_ids):
        """Extra ``product.product`` domain for the Product and Category filters, the
        latter including subcategories via ``child_of``."""
        domain = Domain.TRUE
        if product_ids:
            domain &= Domain([("id", "in", product_ids)])
        if categ_ids:
            domain &= Domain([("categ_id", "child_of", categ_ids)])
        return domain

    # -- Movement Type filter (breakdown of the variation) ---------------------
    def _get_valuation_report_variation_components(
        self, company, products, accounts_by_product, at_date, line_types, inventory_data, accounting_data
    ):
        """The filtered component of the variation, as AML vals.

        Returns the same structure as ``res.company._get_stock_valuation_account_vals``,
        so both the report section and the per-origin closing entry consume it unchanged.
        """
        balances_by_account = self._get_variation_balances_by_account(
            company, products, accounts_by_product, at_date, line_types, inventory_data, accounting_data
        )
        return self._get_variation_aml_vals(company, balances_by_account)

    def _get_variation_balances_by_account(
        self, company, products, accounts_by_product, at_date, line_types, inventory_data, accounting_data
    ):
        """Balance of the filtered component, per valuation account. The two components
        add up to the native total variation, to the cent:

        - ``stock_move``: what the unaccounted physical moves contribute, revalued ones
          included with their final value (``stock.move._get_inventory_value``; in adds,
          out subtracts).
        - ``product_value``: the REMAINDER, i.e. total variation minus the stock
          component. Taking it as a remainder is what catches the adjustments with no
          unaccounted move (standard price or lot price changes, which store the new unit
          price and not a delta, so they cannot be added up directly, and adjustments of
          moves already booked), plus location reclassifications and FIFO/AVCO rounding.

        What the accruals cover belongs to neither: see ``_get_accrual_coverage``.

        Kept apart from the conversion to AML vals because the balances also feed the
        projected Ending Stock and the per-origin closing entry (``res.company``).
        """
        stock_move_balance = self._get_unaccounted_move_balances(
            company, products, accounts_by_product, at_date, [LINE_TYPE_STOCK_MOVE]
        )
        if line_types == [LINE_TYPE_STOCK_MOVE]:
            return stock_move_balance
        total_balance = self._get_total_variation_balance(company, at_date, inventory_data, accounting_data)
        for (account_id, _product_id), balance in self._get_accrual_coverage(company, products, at_date)[1].items():
            account = self.env["account.account"].browse(account_id)
            total_balance[account] -= balance
        balances_by_account = defaultdict(float)
        for account in set(total_balance) | set(stock_move_balance):
            balances_by_account[account] = total_balance.get(account, 0) - stock_move_balance.get(account, 0)
        return balances_by_account

    def _get_accrual_coverage(self, company, products, at_date):
        """What the accruals cover, as ``(line_ids_by_model, balance_by_key)``: the order
        lines Odoo accrues (delivered or received and not invoiced, or the other way
        round) and the stock side of their pending entry per ``(account_id, product_id)``.
        ``products`` None keeps the product scope already in the context.

        Without the Movement Type filter the standard shows that pending entry as an
        accrual and nets it from the variation, so a delivery not invoiced is counted
        once. The breakdown leaves the accruals out, so it leaves out both the moves of
        those lines and that balance: otherwise the delivery is booked as variation and
        still shows up as an accrual afterwards."""
        accrual_date = at_date or fields.Date.context_today(self)
        if products is not None:
            company = company.with_context(**{ACCRUAL_PRODUCT_CTX: products.ids})
        candidates = company._get_accrual_candidate_lines(date=at_date or False)
        line_ids_by_model = defaultdict(set)
        balance_by_key = defaultdict(float)
        for accrual_type, lines in candidates.items():
            if not lines:
                continue
            wizard = (
                self.env["account.accrued.orders.wizard"]
                .with_context(
                    active_model=lines._name,
                    active_ids=lines.ids,
                    accrual_entry_date=fields.Date.to_string(accrual_date),
                    accrual_allow_mixed_currencies=True,
                )
                .new({"company_id": company.id, "date": accrual_date, "accrual_type": accrual_type})
            )
            for line in lines:
                line_ids_by_model[line._name].add(line.id)
                vals_list, __ = wizard._get_accrual_pending_cogs_vals(line, accrual_date)
                for vals in vals_list:
                    balance_by_key[vals["account_id"], line.product_id.id] += vals["debit"] - vals["credit"]
        return line_ids_by_model, balance_by_key

    def _get_accrual_covered_moves_domain(self, company, products, at_date):
        """Moves NOT on an order line the accruals cover (``_get_accrual_coverage``)."""
        line_ids_by_model = self._get_accrual_coverage(company, products, at_date)[0]
        Move = self.env["stock.move"]
        domain = Domain.TRUE
        for field in ("sale_line_id", "purchase_line_id"):
            if field not in Move._fields:
                continue
            line_ids = line_ids_by_model.get(Move._fields[field].comodel_name)
            if line_ids:
                domain &= Domain(field, "not in", list(line_ids))
        return domain

    def _get_variation_aml_vals(self, company, balances_by_account):
        """Turn the balances per account into AML vals, with the valuation account and its
        counterpart as the standard does."""
        vals_list = []
        for account, balance in balances_by_account.items():
            if company.currency_id.is_zero(balance):
                continue
            account_variation = account.account_stock_variation_id or company.expense_account_id
            if not account_variation:
                continue
            vals_list += company._prepare_inventory_aml_vals(
                account,
                account_variation,
                balance,
                _("Stock Variation (filtered)"),
            )
        return vals_list

    def _get_total_variation_balance(self, company, at_date, inventory_data, accounting_data, extra_aml_vals_list=None):
        """Net variation per valuation account, replicating the standard computation in
        ``res.company._get_stock_valuation_account_vals``: inventory value minus booked
        value, net of the location reclassifications (``_get_location_valuation_vals``).
        It is the base of the Product Value remainder.

        ``extra_aml_vals_list`` is the vals already built by the caller whose balance has
        to be netted; the closing passes the ones of its own entry instead of having them
        searched again.
        """
        if extra_aml_vals_list is None:
            extra_aml_vals_list = company._get_location_valuation_vals(at_date)
        extra_balance = company._get_extra_balance(extra_aml_vals_list)
        total_balance = defaultdict(float)
        for account in set(inventory_data) | set(accounting_data):
            total_balance[account] = (
                inventory_data.get(account, 0) - accounting_data.get(account, 0) - extra_balance.get(account.id, 0)
            )
        return total_balance

    def _get_unaccounted_move_balances(
        self, company, products, accounts_by_product, at_date, line_types, by_product=None
    ):
        """Net value variation per valuation account contributed by the unaccounted
        ``stock.move`` records, replicating the in/out logic of
        ``res.company._get_location_valuation_vals``: valued incoming moves (``is_in``,
        destination in a valued location) add and valued outgoing ones (``is_out``,
        origin in a valued location) subtract. ``value`` is always positive; the
        direction gives the sign.

        The valuation account is resolved PER PRODUCT from ``accounts_by_product`` —the
        one the three sections use— and not from the category property, so it also works
        when the account is set on the product and neither on
        ``category.property_stock_valuation_account_id`` nor on the company.

        Pass ``by_product`` (an accumulator dict) to get the same balance broken down per
        ``(account, product)``, which the per-origin closing needs to attribute its lines.
        """
        Move = self.env["stock.move"].sudo()
        valued_locations = self.env["stock.location"].sudo().search([("is_valued", "=", True)])
        if not (products and valued_locations):
            return {}

        account_by_product_id = {
            product.id: accounts["valuation"]
            for product, accounts in accounts_by_product.items()
            if accounts.get("valuation")
        }

        base_domain = self._get_unaccounted_moves_base_domain(company, products, at_date)
        base_domain &= self._get_line_type_move_domain(products, line_types)
        base_domain &= self._get_accrual_covered_moves_domain(company, products, at_date)

        account_balance = defaultdict(float)
        directions = (
            # (sign, direction domain): the ``value`` of an outgoing move is already negative
            (1, Domain([("is_in", "=", True), ("location_dest_id", "in", valued_locations.ids)])),
            (1, Domain([("is_out", "=", True), ("location_id", "in", valued_locations.ids)])),
        )
        # What a move contributes is its ``value`` (see
        # ``stock.move._get_inventory_value``), the criterion the inventory is valued
        # with in the three costing methods, so it is aggregated with one _read_group per
        # direction instead of walking move by move.
        for sign, direction_domain in directions:
            grouped = Move._read_group(
                base_domain & direction_domain,
                ["product_id"],
                self._get_unaccounted_move_aggregates(),
            )
            for product, *aggregates in grouped:
                account = account_by_product_id.get(product.id)
                if account:
                    self._accumulate_move_balance(account, product, sign, aggregates, account_balance, by_product)
            for move, correction in self._get_inventory_value_corrections(
                company, products, base_domain & direction_domain
            ).items():
                account = account_by_product_id.get(move.product_id.id)
                if account:
                    account_balance[account] += sign * correction
                    if by_product is not None:
                        by_product[account.id, move.product_id.id] += sign * correction
        return account_balance

    def _get_inventory_value_corrections(self, company, products, domain):
        """``{move: amount}`` to add to the ``value`` aggregated for the moves of that
        domain, so each one counts what it contributes to the inventory
        (``stock.move._get_inventory_value``). They only differ on revalued moves of
        standard cost products, whose adjustment does not move the inventory."""
        reval_move_ids = self._get_revalued_move_ids(products)
        if not reval_move_ids:
            return {}
        moves = self.env["stock.move"].sudo().search(domain & Domain([("id", "in", reval_move_ids)]))
        corrections = {}
        for move in moves:
            correction = move._get_inventory_value() - move.value
            if not company.currency_id.is_zero(correction):
                corrections[move] = correction
        return corrections

    def _get_unaccounted_move_aggregates(self):
        """Aggregate specs read per product to build the variation.

        The FIRST one is what a move contributes to the balance in company currency (see
        ``stock.move._get_inventory_value``). A module needing another amount —the same
        moves valued in a second currency, task 58212— appends its spec here and reads it
        back in ``_accumulate_move_balance``, instead of running the ``_read_group`` a
        second time over the same domain.
        """
        return ["value:sum"]

    def _accumulate_move_balance(self, account, product, sign, aggregates, account_balance, by_product):
        """Add one grouped row to the accumulators. ``aggregates`` arrives in the order of
        ``_get_unaccounted_move_aggregates``; ``sign`` is +1: an outgoing move carries
        a negative ``value``."""
        value = aggregates[0]
        account_balance[account] += sign * value
        if by_product is not None:
            by_product[account.id, product.id] += sign * value

    def _get_unaccounted_move_balances_by_product(self, company, products, accounts_by_product, at_date, line_types):
        """``_get_unaccounted_move_balances`` broken down per ``(account, product)``."""
        by_product = defaultdict(float)
        self._get_unaccounted_move_balances(
            company, products, accounts_by_product, at_date, line_types, by_product=by_product
        )
        return by_product

    def _get_line_type_deltas_by_product(self, company, products, accounts_by_product, at_date, line_types):
        """What the filtered origin contributes per ``(account, product)``, so that a
        closing filtered by Movement Type is attributed per product as the full one is.

        - ``stock_move``: comes from the moves, which already carry a product, so the
          attribution is exact and leaves no remainder.
        - ``product_value``: the REMAINDER, with the same criterion as the report section
          — the product's pending difference minus what its moves contribute. What is
          attributable to no product (the booked balance with no product) stays out, and
          the split's no-product line nets it.
        """
        stock_by_product = self._get_unaccounted_move_balances_by_product(
            company, products, accounts_by_product, at_date, [LINE_TYPE_STOCK_MOVE]
        )
        if line_types == [LINE_TYPE_STOCK_MOVE]:
            return stock_by_product
        products_by_account = company._get_products_by_valuation_account(accounts_by_product)
        pending = company._get_pending_valuation_deltas(products_by_account, at_date)
        accrued = self._get_accrual_coverage(company, products, at_date)[1]
        return {
            key: balance - accrued.get(key, 0.0) - stock_by_product.get(key, 0.0) for key, balance in pending.items()
        }

    def _get_unaccounted_moves_base_domain(self, company, products, at_date):
        """Done moves of those products, still unaccounted and up to the cut-off date.
        Common base of the variation computation and of the drill-down; the caller adds
        the in/out direction."""
        domain = Domain(
            [
                ("related_account_move_id", "=", False),
                ("company_id", "=", company.id),
                ("product_id", "in", products.ids),
                ("state", "=", "done"),
            ]
        )
        if at_date:
            domain &= Domain([("date", "<=", at_date)])
        return domain

    def _get_valued_directions_domain(self):
        """Moves inside the valued perimeter, in either direction."""
        valued_locations = self.env["stock.location"].sudo().search([("is_valued", "=", True)])
        return Domain([("is_in", "=", True), ("location_dest_id", "in", valued_locations.ids)]) | Domain(
            [("is_out", "=", True), ("location_id", "in", valued_locations.ids)]
        )

    def _get_line_type_move_domain(self, products, line_types):
        """Narrow the Stock Moves component down to the Stock Move Types filter. Only
        called with ``[stock_move]``; any other case restricts nothing.

        A revalued move stays in: it is shown in its type with its final value
        (``stock.move._get_inventory_value``), adjustment included. Product Value is left
        with the adjustments that have no unaccounted move to belong to."""
        if line_types != [LINE_TYPE_STOCK_MOVE]:
            return Domain.TRUE
        return self._get_stock_move_types_domain()

    def _get_revalued_move_ids(self, products):
        """Moves of those products carrying an adjustment that CHANGED their value: the
        ones whose ``value`` may differ from what they contribute to the inventory (see
        ``_get_inventory_value_corrections``).

        Split so the criterion —``_is_revaluation``— can be refined without touching the
        query, and so a module can widen the search."""
        product_values = (
            self.env["product.value"]
            .sudo()
            .search(
                [
                    ("move_id", "!=", False),
                    ("move_id.product_id", "in", products.ids),
                ]
            )
        )
        return product_values.filtered(self._is_revaluation).move_id.ids

    def _is_revaluation(self, product_value):
        """Did this adjustment change the value of its move?

        Only if it moved the value IN COMPANY CURRENCY. Merely pointing at a move is not
        enough: a module can record an adjustment that leaves ``value`` untouched —a
        secondary-currency correction, task 58212.

        Compared with the currency's own rounding, not against ``0``.
        """
        currency = product_value.company_id.currency_id
        return not currency.is_zero(product_value.adjustment)
