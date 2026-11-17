from unittest.mock import patch

from odoo import Command, fields
from odoo.tests import new_test_user, tagged

from .common import TestStockValuationUXCommon


@tagged("post_install", "-at_install")
class TestRelatedEntrySearch(TestStockValuationUXCommon):
    """``related_account_move_id`` is stored: searching it set / not set reads the column,
    which has to agree with what the compute gives, as the valuation report and the
    closing use it to find the unaccounted moves. The compute runs on the dependencies,
    the related invoices included, so a posted invoice has to show up without any
    recompute from the test."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # exception rules of other modules leave the order in draft on action_confirm
        if "exception.rule" in cls.env:
            cls.env["exception.rule"].sudo().search([("active", "=", True)]).active = False

    def _assert_search_matches_field(self, moves):
        Move = self.env["stock.move"]
        self.env.invalidate_all()
        with_entry = Move.search([("id", "in", moves.ids), ("related_account_move_id", "!=", False)])
        without_entry = Move.search([("id", "in", moves.ids), ("related_account_move_id", "=", False)])
        self.env.invalidate_all()
        self.assertEqual(with_entry, moves.filtered("related_account_move_id"))
        self.assertEqual(without_entry, moves - with_entry)

    def _related_entry_state(self, move):
        """What the compute sees for ``move``, to tell why an assertion failed on a base
        with more modules installed."""
        self.env.flush_all()
        category_column = None
        if move.product_id.categ_id:
            self.env.cr.execute(
                "SELECT category.property_valuation FROM product_category category WHERE category.id = %s",
                [move.product_id.categ_id.id],
            )
            category_column = self.env.cr.fetchone()[0]
        return (
            f"company={move.company_id.id} env_company={self.env.company.id}"
            f" product_company={move.product_id.company_id.id}"
            f" valuation={move.product_id.with_company(move.company_id).valuation}"
            f" category_column={category_column}"
            f" real_time={bool(move._filter_real_time_valuation())}"
            f" invoice_by_move={move._get_related_invoice_by_move()}"
            f" account_move={move.account_move_id.id} picking={move.picking_id.id}"
        )

    def _deliver(self, picking):
        picking.move_ids.write({"quantity": 1.0, "picked": True})
        picking._action_done()
        return picking.move_ids

    def _sale_delivery(self, product):
        if "sale_id" not in self.env["stock.picking"]._fields:
            self.skipTest("sale_stock is not installed")
        self._make_in_move(product, 1, 10)
        customer = self.env["res.partner"].create({"name": "Customer"})
        order = self.env["sale.order"].create(
            {
                "partner_id": customer.id,
                "order_line": [Command.create({"product_id": product.id, "product_uom_qty": 1.0, "price_unit": 20.0})],
            }
        )
        order.action_confirm()
        self.assertEqual(len(order.picking_ids.move_ids), 1, f"No delivery move for the order: state={order.state}")
        return order, self._deliver(order.picking_ids)

    def _invoice_order(self, order):
        """Posted invoice linked to the order lines. Not through ``_create_invoices``: other
        modules change when an order has something to invoice, which is not under test."""
        line = order.order_line
        invoice = self._create_invoice(product=line.product_id, price_unit=line.price_unit, post=False)
        invoice.invoice_line_ids.sale_line_ids = line
        invoice.action_post()
        return invoice

    def _purchase_receipt(self, product, validate=True):
        PurchaseOrder = self.env.get("purchase.order")
        if PurchaseOrder is None or "picking_ids" not in PurchaseOrder._fields:
            self.skipTest("purchase_stock is not installed")
        order = self.env["purchase.order"].create(
            {
                "partner_id": self.vendor.id,
                "order_line": [Command.create({"product_id": product.id, "product_qty": 1.0, "price_unit": 10.0})],
            }
        )
        order.button_confirm()
        if not validate:
            return order, order.picking_ids
        return order, self._deliver(order.picking_ids)

    def test_closing_entry_and_revaluation(self):
        move_standard = self._make_in_move(self.product_standard, 10, 10)
        move_avco = self._make_in_move(self.product_avco, 4, 25)
        moves = move_standard | move_avco
        self._assert_search_matches_field(moves)
        self.assertFalse(moves.filtered("related_account_move_id"))

        closing = self._close()
        self._assert_search_matches_field(moves)
        self.assertEqual(moves.filtered("related_account_move_id"), moves)

        # A closing sent back to draft books nothing, a booked revaluation does.
        move_avco.value_manual = 130.0
        revaluation = self._close()
        closing.button_draft()
        self._assert_search_matches_field(moves)
        self.assertEqual(moves.filtered("related_account_move_id"), move_avco)
        revaluation.button_draft()
        self._assert_search_matches_field(moves)
        self.assertFalse(moves.filtered("related_account_move_id"))

    def test_purchase_bill_books_real_time_receipt(self):
        order, receipt = self._purchase_receipt(self.product_standard_auto)
        self._assert_search_matches_field(receipt)

        order.action_create_invoice()
        bill = order.invoice_ids
        bill.invoice_date = fields.Date.today()
        self._assert_search_matches_field(receipt)
        self.assertFalse(receipt.related_account_move_id, "A draft bill books nothing")

        bill.action_post()
        self._assert_search_matches_field(receipt)
        self.assertEqual(receipt.related_account_move_id, bill)
        self.assertEqual(self.env["stock.move"].search([("related_account_move_id", "=", bill.id)]), receipt)

    def test_purchase_down_payment_bill_does_not_book_the_receipt(self):
        """A vendor bill with only a down payment line of the order does not bill the
        received product: its move stays not booked until the bill of its own line."""
        order, receipt = self._purchase_receipt(self.product_standard_auto)
        product_line = order.order_line
        down_payment_line = self.env["purchase.order.line"].create(
            {
                "order_id": order.id,
                "name": "Down payment",
                "is_downpayment": True,
                "product_qty": 0.0,
                "price_unit": 0.0,
            }
        )
        down_payment_bill = self.env["account.move"].create(
            {
                "partner_id": order.partner_id.id,
                "move_type": "in_invoice",
                "invoice_date": fields.Date.today(),
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Down payment",
                            "quantity": 1.0,
                            "price_unit": 100.0,
                            "tax_ids": [Command.clear()],
                            "purchase_line_id": down_payment_line.id,
                            "is_downpayment": True,
                        }
                    )
                ],
            }
        )
        down_payment_bill.action_post()

        self._assert_search_matches_field(receipt)
        self.assertFalse(receipt.related_account_move_id, self._related_entry_state(receipt))

        bill = self._create_bill(product=product_line.product_id, price_unit=product_line.price_unit, post=False)
        bill.invoice_line_ids.purchase_line_id = product_line
        bill.action_post()
        self._assert_search_matches_field(receipt)
        self.assertEqual(receipt.related_account_move_id, bill, self._related_entry_state(receipt))

    def test_purchase_bill_books_only_the_moves_of_its_order(self):
        """A receipt can gather moves of several orders. The bill is reached through the
        move's own purchase line, so posting the bill of one order leaves the moves of
        the others not booked."""
        order, receipt = self._purchase_receipt(self.product_standard_auto, validate=False)
        other_order, other_receipt = self._purchase_receipt(self.product_fifo_auto, validate=False)
        other_move = other_receipt.move_ids
        other_move.picking_id = receipt
        moves = self._deliver(receipt)
        self.assertEqual(moves, receipt.move_ids)
        own_move = moves - other_move

        order.action_create_invoice()
        bill = order.invoice_ids
        bill.invoice_date = fields.Date.today()
        bill.action_post()
        self._assert_search_matches_field(moves)
        self.assertEqual(own_move.related_account_move_id, bill, self._related_entry_state(own_move))
        self.assertFalse(other_move.related_account_move_id, "Its own order is not billed")

        other_order.action_create_invoice()
        other_bill = other_order.invoice_ids
        other_bill.invoice_date = fields.Date.today()
        other_bill.action_post()
        self._assert_search_matches_field(moves)
        self.assertEqual(other_move.related_account_move_id, other_bill, self._related_entry_state(other_move))

        other_bill.button_draft()
        self._assert_search_matches_field(moves)
        self.assertFalse(other_move.related_account_move_id, "A bill back to draft books nothing")

    def test_sale_invoice_books_only_the_invoiced_line(self):
        """A delivery of two products with only one of them invoiced: the move of the
        other product stays not booked, instead of taking the invoice of the first."""
        if "sale_id" not in self.env["stock.picking"]._fields:
            self.skipTest("sale_stock is not installed")
        products = self.product_standard_auto | self.product_fifo_auto
        for product in products:
            self._make_in_move(product, 1, 10)
        customer = self.env["res.partner"].create({"name": "Customer"})
        order = self.env["sale.order"].create(
            {
                "partner_id": customer.id,
                "order_line": [
                    Command.create({"product_id": product.id, "product_uom_qty": 1.0, "price_unit": 20.0})
                    for product in products
                ],
            }
        )
        order.action_confirm()
        moves = self._deliver(order.picking_ids)
        self.assertEqual(moves.product_id, products)
        invoiced_line = order.order_line.filtered(lambda line: line.product_id == self.product_standard_auto)
        invoice = self._create_invoice(
            product=invoiced_line.product_id, price_unit=invoiced_line.price_unit, post=False
        )
        invoice.invoice_line_ids.sale_line_ids = invoiced_line
        invoice.action_post()

        self._assert_search_matches_field(moves)
        invoiced_move = moves.filtered(lambda move: move.product_id == self.product_standard_auto)
        self.assertEqual(invoiced_move.related_account_move_id, invoice, self._related_entry_state(invoiced_move))
        self.assertFalse((moves - invoiced_move).related_account_move_id, "Its product is not invoiced")

    def test_sale_down_payment_invoice_does_not_book_the_delivery(self):
        """An invoice with only a down payment line of the order does not invoice the
        delivered product: its move stays not booked, so the valuation wizard and the
        closing still see it as unaccounted."""
        order, move = self._sale_delivery(self.product_standard_auto)
        down_payment_line = self.env["sale.order.line"].create(
            {
                "order_id": order.id,
                "name": "Down payment",
                "is_downpayment": True,
                "product_uom_qty": 0.0,
                "price_unit": 0.0,
            }
        )
        invoice = self.env["account.move"].create(
            {
                "partner_id": order.partner_id.id,
                "move_type": "out_invoice",
                "invoice_date": fields.Date.today(),
                "invoice_line_ids": [
                    Command.create(
                        {
                            "name": "Down payment",
                            "quantity": 1.0,
                            "price_unit": 100.0,
                            "tax_ids": [Command.clear()],
                            "sale_line_ids": [Command.set(down_payment_line.ids)],
                        }
                    )
                ],
            }
        )
        invoice.action_post()

        self._assert_search_matches_field(move)
        self.assertFalse(move.related_account_move_id, self._related_entry_state(move))

        product_line = order.order_line - down_payment_line
        product_invoice = self._create_invoice(
            product=product_line.product_id, price_unit=product_line.price_unit, post=False
        )
        product_invoice.invoice_line_ids.sale_line_ids = product_line
        product_invoice.action_post()
        self._assert_search_matches_field(move)
        self.assertEqual(move.related_account_move_id, product_invoice, self._related_entry_state(move))

    def _sale_line_invoice(self, line, quantity, move_type="out_invoice"):
        """Posted invoice (or credit note) of ``quantity`` of ``line``."""
        invoice = self._create_account_move(move_type, line.product_id, quantity, line.price_unit, post=False)
        invoice.invoice_line_ids.sale_line_ids = line
        invoice.action_post()
        return invoice

    def _deliver_part(self, line, quantity, field="sale_line_id"):
        """Validate ``quantity`` of the pending move of ``line``; the rest goes to a
        backorder. Returns the move done."""
        pending = self.env["stock.move"].search([(field, "=", line.id), ("state", "not in", ("done", "cancel"))])
        self.assertEqual(len(pending), 1, "One pending move for the line")
        pending.write({"quantity": quantity, "picked": True})
        pending.picking_id._action_done()
        self.assertEqual(pending.state, "done")
        return pending

    def _sale_line(self, product, quantity):
        if "sale_id" not in self.env["stock.picking"]._fields:
            self.skipTest("sale_stock is not installed")
        self._make_in_move(product, quantity, 10)
        order = self.env["sale.order"].create(
            {
                "partner_id": self.env["res.partner"].create({"name": "Customer"}).id,
                "order_line": [
                    Command.create({"product_id": product.id, "product_uom_qty": quantity, "price_unit": 20.0})
                ],
            }
        )
        order.action_confirm()
        return order.order_line

    def test_sale_partial_delivery_is_booked_by_the_invoice_of_its_quantity(self):
        """Invoicing by delivered quantity: the second delivery is not booked by the
        invoice of the first one, but by its own once it is posted."""
        line = self._sale_line(self.product_standard_auto, 2.0)
        first_move = self._deliver_part(line, 1.0)
        first_invoice = self._sale_line_invoice(line, 1.0)
        self._assert_search_matches_field(first_move)
        self.assertEqual(first_move.related_account_move_id, first_invoice, self._related_entry_state(first_move))

        second_move = self._deliver_part(line, 1.0)
        moves = first_move | second_move
        self._assert_search_matches_field(moves)
        self.assertEqual(first_move.related_account_move_id, first_invoice)
        self.assertFalse(second_move.related_account_move_id, "Its quantity is not invoiced yet")

        second_invoice = self._sale_line_invoice(line, 1.0)
        self._assert_search_matches_field(moves)
        self.assertEqual(first_move.related_account_move_id, first_invoice)
        self.assertEqual(second_move.related_account_move_id, second_invoice, self._related_entry_state(second_move))

    def test_sale_invoice_cancelled_by_credit_note_books_nothing(self):
        """An invoice cancelled with a credit note leaves the move not booked, until the
        line is invoiced again."""
        line = self._sale_line(self.product_standard_auto, 1.0)
        move = self._deliver_part(line, 1.0)
        invoice = self._sale_line_invoice(line, 1.0)
        self._assert_search_matches_field(move)
        self.assertEqual(move.related_account_move_id, invoice)

        self._sale_line_invoice(line, 1.0, move_type="out_refund")
        self._assert_search_matches_field(move)
        self.assertFalse(move.related_account_move_id, "The invoice was cancelled by the credit note")

        new_invoice = self._sale_line_invoice(line, 1.0)
        self._assert_search_matches_field(move)
        self.assertEqual(move.related_account_move_id, new_invoice, self._related_entry_state(move))

    def test_sale_move_invoiced_in_part_takes_the_standing_invoice(self):
        """A delivery invoiced in two invoices, the second cancelled by a credit note:
        the move takes the invoice still standing, and the column lists all three."""
        line = self._sale_line(self.product_standard_auto, 3.0)
        move = self._deliver_part(line, 3.0)
        first_invoice = self._sale_line_invoice(line, 1.0)
        second_invoice = self._sale_line_invoice(line, 2.0)
        self._assert_search_matches_field(move)
        self.assertEqual(move.related_account_move_id, second_invoice, "The line covers the move")

        credit_note = self._sale_line_invoice(line, 2.0, move_type="out_refund")
        self._assert_search_matches_field(move)
        self.assertEqual(move.related_account_move_id, first_invoice, self._related_entry_state(move))
        self.env.invalidate_all()
        self.assertEqual(move.all_account_move_ids, first_invoice | second_invoice | credit_note)
        self.assertEqual(move.account_move_count, 3)

    def test_partial_deliveries_list_only_the_invoices_of_their_quantity(self):
        """Each partial delivery lists the invoice of its own quantity only."""
        line = self._sale_line(self.product_standard_auto, 2.0)
        first_move = self._deliver_part(line, 1.0)
        second_move = self._deliver_part(line, 1.0)
        first_invoice = self._sale_line_invoice(line, 1.0)
        second_invoice = self._sale_line_invoice(line, 1.0)
        self.env.invalidate_all()
        self.assertEqual(first_move.all_account_move_ids, first_invoice)
        self.assertEqual(second_move.all_account_move_ids, second_invoice)
        self.assertEqual((first_move | second_move).mapped("account_move_count"), [1, 1])

    def test_purchase_partial_receipt_is_booked_by_the_bill_of_its_quantity(self):
        """Same as the sale case for a receipt received and billed in two parts."""
        PurchaseOrder = self.env.get("purchase.order")
        if PurchaseOrder is None or "picking_ids" not in PurchaseOrder._fields:
            self.skipTest("purchase_stock is not installed")
        order = self.env["purchase.order"].create(
            {
                "partner_id": self.vendor.id,
                "order_line": [
                    Command.create(
                        {"product_id": self.product_standard_auto.id, "product_qty": 2.0, "price_unit": 10.0}
                    )
                ],
            }
        )
        order.button_confirm()
        line = order.order_line

        def bill(quantity):
            bill = self._create_bill(product=line.product_id, quantity=quantity, price_unit=line.price_unit, post=False)
            bill.invoice_line_ids.purchase_line_id = line
            bill.action_post()
            return bill

        first_move = self._deliver_part(line, 1.0, field="purchase_line_id")
        first_bill = bill(1.0)
        second_move = self._deliver_part(line, 1.0, field="purchase_line_id")
        moves = first_move | second_move
        self._assert_search_matches_field(moves)
        self.assertEqual(first_move.related_account_move_id, first_bill, self._related_entry_state(first_move))
        self.assertFalse(second_move.related_account_move_id, "Its quantity is not billed yet")

        second_bill = bill(1.0)
        self._assert_search_matches_field(moves)
        self.assertEqual(first_move.related_account_move_id, first_bill)
        self.assertEqual(second_move.related_account_move_id, second_bill, self._related_entry_state(second_move))

    def test_set_not_set_search_does_not_compute_the_field(self):
        """Resolving the related invoices move by move ran a big base out of memory: the
        set / not set search reads the stored column and must not compute anything."""
        self._make_in_move(self.product_standard_auto, 1, 10)
        move_class = type(self.env["stock.move"])
        self.env.flush_all()

        def _forbidden(moves):
            raise AssertionError("computed")

        with patch.object(move_class, "_compute_related_account_move_id", _forbidden):
            self.env["stock.move"].search([("related_account_move_id", "=", False)])
            self.env["stock.move"].search([("related_account_move_id", "!=", False)])

    def test_stock_user_opens_the_moves_lists(self):
        """The Journal Entry column of the moves lists reads ``account_move_count``: a user
        with Inventory only, who cannot read journal entries, still opens those lists."""
        order, move = self._purchase_receipt(self.product_standard_auto)
        order.action_create_invoice()
        order.invoice_ids.invoice_date = fields.Date.today()
        order.invoice_ids.action_post()
        stock_user = new_test_user(self.env, login="stock_only_user", groups="stock.group_stock_user")
        self.env.invalidate_all()
        result = move.with_user(stock_user).web_read({"account_move_count": {}})
        self.assertEqual(result[0]["account_move_count"], 1)
