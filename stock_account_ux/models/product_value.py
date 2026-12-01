<<<<<<< 5ff67feb702a3aed28065a4161d0ab8718dca38e
from odoo import fields, models
||||||| 9942fd248f8c8f5a4465523aad9c8b2003896a18
from odoo import api, fields, models
=======
from bisect import bisect_right
from collections import defaultdict

from odoo import api, fields, models
>>>>>>> 737cc8bfd1e79b8a2d40f1a59e9ff9b23770c313
from odoo.exceptions import UserError
from odoo.fields import Domain


class ProductValue(models.Model):
    _inherit = "product.value"

    def write(self, vals):
        # The adjustment and the booked amount are set on create only, so a new value
        # would not be followed by them.
        if "value" in vals and any(pv.currency_id.compare_amounts(pv.value, vals["value"] or 0.0) for pv in self):
            raise UserError(
                self.env._("A value adjustment cannot be changed once created: create a new adjustment to correct it.")
            )
        return super().write(vals)

    def _get_booking_value(self):
        """Value this adjustment added to the inventory: what booking it on its own
        posts.

        ``adjustment`` is already a total, for a move and for a price change alike. The value
        of an outgoing move is negative, so its adjustment already has the direction of the
        inventory: an outgoing move worth more (more negative) takes more out. An internal
        move does not change it.
        """
        self.ensure_one()
        if self.move_id:
            if self.move_id.is_in or self.move_id.is_out:
                return self.adjustment
            return 0.0
        return self.currency_id.round(self.adjustment)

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
