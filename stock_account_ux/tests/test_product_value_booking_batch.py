from datetime import timedelta

from odoo import fields
from odoo.addons.stock_account.tests.common import TestStockValuationCommon
from odoo.tests import tagged


@tagged("post_install", "-at_install")
class TestProductValueBookingBatch(TestStockValuationCommon):
    """``product.value._get_booking_values`` books the same as ``_get_booking_value``
    record by record, but reads the quantity at the date of every price change in a
    fixed number of queries: the valuation report runs it on every opening, over all the
    unaccounted price changes (ticket 134352, thousands of them took minutes)."""

    def setUp(self):
        super().setUp()
        self.now = fields.Datetime.now()

    def _backdate(self, move, hours):
        move.date = move.move_line_ids.date = self.now - timedelta(hours=hours)

    def _price_change(self, product, price, hours):
        product.standard_price = price
        value = self.env["product.value"].search(
            [("product_id", "=", product.id), ("move_id", "=", False)], order="id desc", limit=1
        )
        value.date = self.now - timedelta(hours=hours)
        return value

    def _price_changes(self, product, count, first_hours):
        """``count`` price changes one hour apart, the first one ``first_hours`` ago."""
        values = self.env["product.value"]
        for index in range(count):
            values |= self._price_change(product, 10.0 + index + 1, first_hours - index)
        return values

    def test_batch_matches_record_by_record(self):
        """Price changes before any stock, between receipts and deliveries, and after
        the last move, on two products: each one books what it books on its own."""
        values = self._price_change(self.product_standard, 11.0, 10)
        self._backdate(self._make_in_move(self.product_standard, 10, 11), 9)
        values |= self._price_change(self.product_standard, 12.0, 8)
        self._backdate(self._make_out_move(self.product_standard, 4), 7)
        values |= self._price_change(self.product_standard, 13.0, 6)
        self._backdate(self._make_in_move(self.product_avco, 5, 20), 5)
        values |= self._price_change(self.product_avco, 22.0, 4)
        values |= self._price_change(self.product_standard, 14.0, 0)
        expected = {value.id: value._get_booking_value() for value in values}
        self.assertEqual(expected[values[0].id], 0.0, "No stock before the first receipt")
        self.assertTrue(any(expected.values()), "The scenario has amounts to book")
        self.env.invalidate_all()
        batch = values._get_booking_values()
        self.assertEqual(batch.keys(), expected.keys())
        for value in values:
            self.assertEqual(batch[value.id], expected[value.id], msg=value.date)

    def test_batch_queries_do_not_grow_with_the_records(self):
        self._backdate(self._make_in_move(self.product_standard, 10, 10), 100)
        self._backdate(self._make_out_move(self.product_standard, 3), 50)
        few = self._price_changes(self.product_standard, 2, 90)
        many = few | self._price_changes(self.product_standard, 20, 40)

        def count_queries(values):
            self.env.invalidate_all()
            start = self.cr.sql_log_count
            values._get_booking_values()
            return self.cr.sql_log_count - start

        # The first call also fills registry caches (record rules and the like) that
        # ``invalidate_all`` does not clear: warm them before measuring.
        count_queries(few)
        self.assertEqual(count_queries(many), count_queries(few))
