from bisect import bisect_right
from collections import defaultdict

from odoo import api, fields, models
from odoo.exceptions import UserError
from odoo.fields import Domain


class ProductValue(models.Model):
    _inherit = "product.value"

    # Out of the box ``product.value`` keeps no reference to the entry that booked the
    # adjustment: a cost change enters the closing entry aggregated per account and the
    # adjustment is left orphaned, with no way to tell whether it was booked, or where.
    # With this field the valuation closing (see
    # ``res.company.action_close_stock_valuation``) marks the adjustments it books, and
    # "no entry" identifies exactly the ones still making up the difference to adjust.
    account_move_id = fields.Many2one(
        comodel_name="account.move",
        string="Journal Entry",
        readonly=True,
        copy=False,
        index="btree_not_null",
        help="Inventory valuation closing entry that booked this value adjustment. Empty "
        "means the adjustment is not booked yet: it is part of the difference to adjust "
        "shown by the valuation report's variation.",
    )
    previous_value = fields.Monetary(
        currency_field="currency_id",
        readonly=True,
        copy=False,
        help="Value in force right before this adjustment. Captured when it is recorded, "
        "because afterwards it can no longer be rebuilt.",
    )
    delta = fields.Monetary(
        currency_field="currency_id",
        compute="_compute_delta",
        help="Variation this adjustment introduced, in the SAME unit as the Value field: "
        "the move total value when the adjustment is on a move, the unit price when it is "
        "a product or lot price change.",
    )

    @api.depends("value", "previous_value")
    def _compute_delta(self):
        """The model stores the NEW value, not the delta, and ``current_value`` is no
        use to compute it: it is ``related='move_id.value'``, and since
        ``product.value.create`` already ran ``_set_value()`` on the move, once the record
        is saved ``current_value == value`` and the subtraction is always zero. Hence
        ``previous_value``, captured when the adjustment is created."""
        for product_value in self:
            product_value.delta = product_value.value - product_value.previous_value

    @api.model_create_multi
    def create(self, vals_list):
        vals_list = [
            vals if "previous_value" in vals else dict(vals, previous_value=self._get_previous_value(vals))
            for vals in vals_list
        ]
        return super().create(vals_list)

    @api.model
    def _get_previous_value(self, vals):
        """Value in force right before the adjustment about to be created.

        It has to be resolved BEFORE delegating to the standard ``create``, which triggers
        ``_set_value()`` / ``_update_standard_price()`` and leaves the new value both on the
        move and on the product. Recomputing it afterwards with
        ``stock.move._get_value_data(ignore_manual_update=True)`` is no use either: under
        AVCO/FIFO the adjustment already moved the product's ``standard_price``, so that
        "computed value" returns the NEW value and the delta would be zero.
        """
        if vals.get("move_id"):
            return self._get_previous_move_value(vals)
        return self._get_previous_product_value(vals).value

    @api.model
    def _get_previous_move_value(self, vals):
        """Value in force right before an adjustment ON A MOVE: the move's own, as there
        is no earlier adjustment to read it off.

        Its own method, symmetrical to ``_get_previous_product_value`` below, so a module
        extending ``product.value`` with another amount resolves ITS previous value here
        instead of overriding ``create``. A secondary-currency valuation needs exactly
        that (task 58212, ``stock_currency_valuation``: the previous twin of
        ``value_in_currency`` is the move's ``value_in_currency``).
        """
        return self.env["stock.move"].browse(vals["move_id"]).value

    @api.model
    def _get_previous_product_value(self, vals):
        """The adjustment in force right before a product or lot price change — the
        RECORD, not just its value, so a module that extends ``product.value`` with
        another amount reads its own field off it instead of repeating this search. A
        secondary-currency valuation needs exactly that (task 58212,
        ``stock_currency_valuation``: ``value_in_currency`` has no previous twin).

        By the time this create runs, the write on ``standard_price`` has already been
        applied, so the previous price comes from the previous adjustment. Creating a
        product with an initial price already generates a ``product.value``, so in practice
        there almost always is one, and the zero of the very first one is right: the
        variation goes from 0 to the initial price.
        """
        # Scoped to the COMPANY: ``standard_price`` is company-dependent, so a product
        # shared between companies has a different adjustment history in each one, and the
        # search runs in ``sudo()`` (the multi-company record rule does not scope it either),
        # so without this the previous value could come from another company's history and
        # the delta would be wrong. Both standard paths that record a price change pass
        # ``company_id`` (``product.product._change_standard_price``,
        # ``stock.lot._change_standard_price``); the fallback covers a manual create.
        domain = [
            ("move_id", "=", False),
            ("product_id", "=", vals.get("product_id")),
            ("lot_id", "=", vals.get("lot_id", False)),
            ("company_id", "=", vals.get("company_id") or self.env.company.id),
        ]
        # A backdated adjustment (``valuation_date`` in the context of
        # ``_change_standard_price``) is not the last one on record: without this bound the
        # "previous" value would be taken from an adjustment that comes AFTER it.
        if vals.get("date"):
            domain.append(("date", "<=", vals["date"]))
        return self.sudo().search(domain, order="date desc, id desc", limit=1)

    def _get_booking_value(self):
        """Value this adjustment added to the inventory: what booking it on its own
        posts.

        A move adjustment stores the move's total value, so its ``delta`` already is that
        value, with the move's direction: the value is positive both ways, and an outgoing
        move worth more takes more out of the inventory. An internal move does not change
        it. A product or lot price change stores a UNIT price, so its ``delta`` is
        applied to the quantity on hand when it was recorded, as the standard valuation
        does (``product.product._run_average_batch``).
        """
        self.ensure_one()
        if self.move_id:
            if self.move_id.is_in:
                return self.delta
            if self.move_id.is_out:
                return -self.delta
            return 0.0
        if self.lot_id:
            quantity = self.lot_id.with_context(to_date=self.date, skip_in_progress=True).product_qty
        else:
            product = self.product_id.with_company(self.company_id)._with_valuation_context()
            quantity = product.with_context(to_date=self.date).qty_available
        return self.currency_id.round(self.delta * quantity)

    def _get_booking_values(self):
        """``{product.value id: booking value}`` for the whole recordset: the batch twin
        of ``_get_booking_value``, with the same result.

        Record by record, a product price change reads the quantity on hand at its date
        with ``qty_available``, about ten queries each, and the valuation report and the
        closing check thousands of them. Here those quantities come out of a fixed number
        of queries per company: the quantity on hand now, minus what came in and plus what
        went out after each date, the same rebuild ``product.product._compute_quantities_dict``
        does for a date in the past and with its very domains. Lot price changes keep the
        record-by-record path: they read the lot's quantity, not the product's.
        """
        price_changes = self.filtered(lambda value: not value.move_id and not value.lot_id)
        result = {value.id: value._get_booking_value() for value in self - price_changes}
        for company in price_changes.company_id:
            company_values = price_changes.filtered(lambda value, company=company: value.company_id == company)
            quantities = company_values._get_quantities_at_date(company)
            for value in company_values:
                result[value.id] = value.currency_id.round(value.delta * quantities[value.id])
        return result

    def _get_quantities_at_date(self, company):
        """``{product.value id: quantity on hand of its product at its date}`` for price
        changes of one company, valued as ``_get_booking_value`` does
        (``_with_valuation_context``)."""
        products = self.product_id.with_company(company)._with_valuation_context()
        now = fields.Datetime.now()
        upper_bounds = {value.id: company._to_datetime_upper_bound(value.date) for value in self}
        quantities_now = {product.id: product.qty_available for product in products}
        past = [bound for bound in upper_bounds.values() if bound < now]
        # Signed quantity moved by each done move after the earliest date, sorted by date:
        # the quantity at a date is the one now minus what moved after it.
        moved = defaultdict(list)
        if past:
            __, domain_in, domain_out = products.with_context(skip_in_progress=True)._get_domain_locations()
            common = Domain(
                [
                    ("product_id", "in", products.ids),
                    ("state", "=", "done"),
                    ("move_id.date", ">", min(past)),
                ]
            )
            owners = products.env.context.get("owners")
            common &= Domain("owner_id", "in", owners) if owners else Domain("owner_id", "=", False)
            MoveLine = self.env["stock.move.line"].with_context(active_test=False)
            for domain, sign in ((domain_in, 1), (domain_out, -1)):
                groups = MoveLine._read_group(common & domain, ["product_id", "move_id"], ["quantity_product_uom:sum"])
                for product, move, quantity in groups:
                    moved[product.id].append((move.date, sign * quantity))
        suffix_by_product = {}
        for product_id, entries in moved.items():
            entries.sort(key=lambda entry: entry[0])
            dates = [date for date, __ in entries]
            # suffix[i]: quantity moved by the entries from i on.
            suffix = [0.0] * (len(entries) + 1)
            for index in range(len(entries) - 1, -1, -1):
                suffix[index] = suffix[index + 1] + entries[index][1]
            suffix_by_product[product_id] = (dates, suffix)
        result = {}
        for value in self:
            quantity = quantities_now.get(value.product_id.id, 0.0)
            bound = upper_bounds[value.id]
            if bound < now and value.product_id.id in suffix_by_product:
                dates, suffix = suffix_by_product[value.product_id.id]
                quantity -= suffix[bisect_right(dates, bound)]
            # Rounded like ``_compute_quantities_dict`` does, so that a float residue
            # never moves the booking value across half a cent.
            result[value.id] = value.product_id.uom_id.round(quantity)
        return result

    def _get_valuation_product(self):
        self.ensure_one()
        return self.product_id or self.move_id.product_id

    def _get_valuation_labels(self):
        """Labels to name adjustments in user messages: the model has no name field."""
        return [f"{pv._get_valuation_product().display_name} ({fields.Date.to_string(pv.date.date())})" for pv in self]

    def action_value_product_values(self):
        """Open the manual valuation wizard to book the selected adjustments only."""
        # The wizard books in the current company, with its journal and accounts.
        if self.company_id != self.env.company:
            raise UserError(self.env._("Select value adjustments of the current company only."))
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Book Value Adjustments"),
            "res_model": "stock.move.valuation",
            "view_mode": "form",
            "target": "new",
            "context": {**self.env.context, "default_product_value_ids": self.ids},
        }
