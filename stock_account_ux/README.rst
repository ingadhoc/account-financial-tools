.. |company| replace:: ADHOC SA

.. |company_logo| image:: https://raw.githubusercontent.com/ingadhoc/maintainer-tools/master/resources/adhoc-logo.png
   :alt: ADHOC SA
   :target: https://www.adhoc.com.ar

.. |icon| image:: https://raw.githubusercontent.com/ingadhoc/maintainer-tools/master/resources/adhoc-icon.png

.. image:: https://img.shields.io/badge/license-AGPL--3-blue.png
   :target: https://www.gnu.org/licenses/agpl
   :alt: License: AGPL-3

=============
Stock Move UX
=============

This module improves the inventory valuation UX in five areas:

Journal entry link on stock moves
---------------------------------

Adds a direct link to the accounting entry on stock moves reports, so users can
audit inventory valuation from the same product movement view.

* Adds the "Asiento Contable" column on Inventory > Reporting > Moves Analysis.
* Adds the same column on inventory valuation moves list.
* Uses the Odoo 20 native link between stock moves and journal entries
  (``stock.move.account_move_id`` from ``stock_account``) and, via a
  ``res.company.action_close_stock_valuation`` override, also links the periodic
  closing entry to the moves it values. This unifies perpetual and periodic
  valuation behind the computed, searchable ``stock.move.related_account_move_id``
  field and the "With/Without Journal Entry" filters.
* The link follows what the entry actually books, with **no lower date bound**: the
  closing books the *cumulative* difference (inventory value minus booked value), so
  a move an earlier closing left out — because that closing was filtered by product
  or by Movement Type — is booked by the next full closing and is linked to it,
  however old it is. Moves already booked by a posted entry keep it.
* A perpetual move with no entry of its own is booked by the invoice of its own sale
  or purchase line that bills its quantity, net of credit notes: a down payment
  invoice, the invoice of another product or of an earlier partial delivery, or an
  invoice cancelled by a credit note do not book it. A move invoiced in part takes the
  invoice of that part. Kit components follow the delivered quantity of the whole line.
  When a move has more than one entry (invoiced in parts, an invoice cancelled and made
  again, a value adjustment), the Journal Entry column shows a button with the count
  that opens all of them.

Filters on the Inventory Valuation report
------------------------------------------

Adds five optional, multi-select, combinable filters to the Inventory Valuation
report (``account.stock.valuation.report``):

* **Product** and **Product Categories** (categories include their subcategories).
* **Valuation Method** (standard / FIFO / average).
* **Valuation Type** (manual/periodic or automated/perpetual).
* **Movement Type** (Stock Moves and/or Product Value), which only affects the
  Stock Variation section and is limited to *unaccounted* records.

Product, Category, Valuation Method and Valuation Type scope the three sections
(Initial Balance, Stock Variation, Ending Stock) and the Accruals section. Movement
Type leaves the Accruals out: they are neither stock moves nor value adjustments.
It also leaves out what they cover, the moves of a line delivered or received and
not invoiced yet, which the standard shows as an accrual and not as a variation: the
next closing with no Movement Type books them. With no filters selected the report
behaves exactly like the standard one.

**Movement Type keeps the report balanced.** It breaks the Stock Variation down by
origin, and Ending Stock is then projected as *Initial Balance + filtered
variation*: with the filter on it stops being the real state of the stock and
becomes the accounted value the stock would have if only that portion were booked
— which is exactly what the entry generated with the filter on does book. Initial
Balance is left untouched: it is the already-booked starting point, a balance with
no origin (historical entries do not record which origin they came from), not a
flow. The two projections are complementary and add up to the real state.

**The journal entry respects the active filters.** Generating the entry from the
report posts what is on screen:

* Product / Category / Method / Valuation Type → a *partial closing* limited to
  those products, with the accruals of those products; the rest stays open.
* Movement Type → a closing limited to that *origin* of the variation (only the
  stock moves portion, or only the value adjustments one), leaving the other one
  pending. Both origins are complementary and add up to the full closing, and each
  entry links only the records it actually booked, so whatever stays open keeps
  showing up in the report's variation.

The valuation leg of that entry is split into **one line per product**, and each
line **names its product in the label**. The valuation account belongs to the
category, so a global entry has several lines on the same account and the label is
what tells the user which line is whose. The counterpart keeps the generic label:
it is attributed to no product.

**The filters survive the drill-down.** The report is a client action, so it is
unmounted when navigating to the detail and mounted again when coming back through
the breadcrumb, which used to reset the filters and the date. They are now exported
via the action service's ``getLocalState`` and restored before the first render.

Known limitations (by design)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* **Shared valuation account.** With a product filter active, Initial Balance is
  read from the journal items **attributable to those products** (``product_id``),
  so it lines up with Ending Stock —which is exact per product— and the report adds
  up: initial + variation = ending.

  For that to hold, the closing entry books **one line per product** instead of a
  single aggregated line per account (the standard books it with
  ``product_id = False``, which is why its balance could not be filtered at all).
  The split happens *inside* the valuation account: each product takes its own
  difference (inventory value minus what is already attributed to it) and whatever
  is left unattributed —the balance coming from previously aggregated closings— goes
  to a no-product line that nets it out. Amount, counterpart and account balance are
  therefore identical to the standard entry: same entry, attributed. Right after the
  closing, each product's booked balance equals its inventory value. The manual
  "Value Stock Moves" wizard groups by account **and product** for the same reason.
  The accrual entries generated with the closing name the product on their stock
  lines too (one per order line); their counterpart stays grouped by account.

  A closing done with the *Movement Type* filter is attributed the same way, but
  with the contribution of **that origin** —the stock moves one is exact, since it
  comes from records that carry a product— because that entry only books a portion:
  splitting the whole pending difference there would over-attribute it.

  **Filtered, the Initial Balance is exactly the journal items of the filter.** It
  brings the journal items whose product is set, storable and matching the filter
  —including products with no stock at the date and archived ones— and nothing
  else, so it matches the journal items grouped by product and its drill-down opens
  those very items. The balance no product can claim (journal items with no
  ``product_id``, as an opening entry of a migrated database or an entry an
  accountant posts by hand, and the ones of non-storable products) is not
  estimated: it only shows up in the unfiltered report.

  Because of that, **an entry filtered by product is refused** while the valuation
  accounts involved carry such a balance: it would be booked again on top of the
  entry it came from. It has to be fixed on the journal items first, or the entry
  generated with no filter.
* **Movement Type is a breakdown, and "Product Value" is the remainder.** The
  Stock Moves component adds up the ``value`` of the unaccounted moves, which is
  what the inventory is worth for the three costing methods. Under standard cost a
  purchase receipt is valued at what was paid (the purchase order price, then the
  bill price), not at the standard cost, as in Odoo 20. A move with a manual
  adjustment stays in its type with its final value, adjustment included; under
  standard cost, where the adjustment does not move the inventory, with the value it
  had before it. "Product Value" is then the remainder: the adjustments with no
  unaccounted move (cost changes, adjustments of moves already booked), plus location
  reclassifications and FIFO/AVCO rounding.
  Both components always add up to the native variation.
* **A cost change revalues the unaccounted moves.** Its difference on stock not
  booked yet stays inside the value of those moves (Stock Moves); "Product Value"
  only gets the difference on stock already booked. In v19 the whole difference
  went to "Product Value".

Drill-down from the report to the underlying detail
---------------------------------------------------

In v20 the report already navigates from Initial Balance, Ending Stock and
Inventory Loss, but the **Stock Variation** section — the unaccounted difference,
i.e. exactly what has to be reviewed and posted — was not clickable at all. This
adds:

* A **"three dots" menu** on each account line of Stock Variation, with the two
  origins of the difference: **Unaccounted Stock Moves** (same scope as the Stock
  Moves component: done moves inside the valued perimeter, with no entry, up to
  the report date) and **Unaccounted Value Adjustments** (the ``product.value``
  records with no entry and something to book, left out the ones of unaccounted
  moves, which are part of the move). Both are scoped to the account of the line and honour
  the report's active filters.
* **Initial Balance** account lines now open the **General Ledger** of *that*
  account up to the report date. The General Ledger lives in ``account_reports``
  (enterprise) and is not a dependency, so it is resolved at runtime and falls
  back to the journal items list filtered by account and date. With a product filter
  active they open the journal items of the filtered products instead, the ones that
  add up to the line.
* The native **Valuation Adjustments** menu (Inventory > Reporting), which Odoo
  shows only in debug mode, is opened to Inventory users, and its list and search
  are extended: a "Journal Entry" column, search by move, journal entry and
  description, "Booked / Not Booked" and "Price Change / Move Adjustment" filters,
  and grouping by journal entry or date. A row opens the adjustment form, which
  also shows the adjustment and its journal entry.
* An adjustment's value cannot be changed once it is created: a wrong one is
  corrected with a new adjustment. Out of the box the form let it be edited, but
  the edit only stored the new value: the adjustment and what gets booked kept the
  old one, and the move took the new value only when something revalued it later.

The domains live in Python (``action_open_variation_stock_moves``,
``action_open_variation_product_values``, ``action_open_account_ledger``), so the
drill-down is covered by regular tests instead of only through the UI.

Manual valuation of selected stock moves
----------------------------------------

Periodic valuation only reaches accounting through the global closing entry: there
is no way to book *some* moves. This adds a **"Value Stock Moves"** action to the
Actions menu of the moves lists, which opens a wizard with the **draft of the
journal entry** before posting it. It is available on:

* **Valuation** (next to the native "Adjust Valuation") and **Inventory >
  Reporting > Moves Analysis** — both list ``stock.move``.
* **Inventory > Reporting > Moves History**, which lists ``stock.move.line``: the
  action resolves the moves of the selected lines (deduplicated). Since the
  valuation unit is the *move*, a move with only some of its lines selected is
  still valued in full, and the wizard says so.

The wizard:

* Journal and date are selectable (journal defaults to the company's Stock
  Journal).
* The draft is grouped by the valuation accounts defined on the products'
  categories, with the counterpart taken from the account itself
  (``account_stock_variation_id``, falling back to the company expense account) —
  the same account resolution the native closing uses.
* Each move contributes what it adds to the *valuation*
  (``stock.move._get_inventory_value``, shared with the Movement Type filter):
  incoming moves add, outgoing moves subtract.
* On post, the entry is linked to the moves, which both blocks a second valuation
  and takes them out of the report's pending variation and of the periodic
  closing's scope.
* Every line of the valuation account **names its product in the label**. The
  account belongs to the category, so an entry over moves of several products has
  several lines on it and the label is what tells them apart. The counterpart keeps
  the generic label: it is attributed to no product.
* **Moves that already have a valuation entry are left out** of the selection, to
  avoid duplicating the product's accounted value. The wizard says which ones and
  why; if none is left to value, it refuses to open.
* A move's ``value`` already carries its value adjustments, so on post the
  move's pending adjustments are linked to the entry too.

Manual booking of selected value adjustments
--------------------------------------------

The **"Book Value Adjustments"** action on the Actions menu of **Inventory >
Reporting > Valuation Adjustments** opens the same wizard to book **only the selected
adjustments**, instead of every pending one as the closing filtered by Movement
Type does.

* Each adjustment books what it added to the inventory
  (``product.value._get_booking_value``): its native ``adjustment``, which is
  already a total (new minus old value) for a move adjustment and for a price
  change alike. An adjustment of an internal move books nothing.
* The lines carry the product, so the booked amount is part of the filtered
  Initial Balance and leaves the pending variation.
* On post, the entry is linked to the selected adjustments only.
* Left out, with a warning: adjustments already booked, adjustments with nothing
  to book, and adjustments of a move not booked yet (valuing the move books its
  adjusted value).
* The entry date cannot be earlier than the adjustments it books.

Revaluation entry traceability
------------------------------

When the inventory variation comes from a value change (``product.value``) rather
than from a stock movement, the revalued ``stock.move`` keeps pointing to its
*original* valuation entry through ``account_move_id`` (a Many2one that is already
taken). There was no way to tell an adjustment that had already been booked from
one that still produces the difference shown by the report.

This module adds:

* The closing entry that booked the adjustment, written by the
  ``res.company.action_close_stock_valuation`` override on the native
  ``product.value.account_move_id``. Empty means *not booked yet*, i.e. the
  adjustment is still part of the Stock Variation to be posted. Partial closings
  (see the filters above) only mark the adjustments of the products in scope.
* The variation an adjustment introduced is read from the native
  ``product.value`` fields: ``old_value``, ``new_value`` and ``adjustment`` (new
  minus old value, a total).
* ``stock.move.related_account_move_id`` now also covers the revaluation: when the
  move has a booked value adjustment, the "Journal Entry" column (and the search)
  point to *that* entry, since it is the one reflecting the move's current
  valuation. It falls back to the original entry when there is no booked
  adjustment. The original entry always stays available in the native
  ``account_move_id``.
* A "Revaluation Not Booked" filter on the moves search view, for the moves whose
  value adjustment is still pending — the difference to be posted. The
  "With/Without Journal Entry" pair cannot express this, since it looks at the
  move's current entry.
* Read access on ``product.value`` for Inventory users and Accounting readers (the
  native ACL only grants it to Inventory and Accounting managers, which would break
  the columns above for the accountants that actually audit valuation).

Known limitations of the traceability (by design)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* **Price changes are not tied to a movement.** A standard-price or lot-price
  change creates a ``product.value`` with no ``move_id``: it revalues the stock on
  hand, not a specific movement, so it is traced on ``product.value`` only and the
  moves of that product keep showing their original entry.
* **One column, one entry.** A revalued move has two entries and
  ``related_account_move_id`` is a Many2one, so the column shows the revaluation
  one; use the native ``account_move_id`` to reach the original.

Installation
============

To install this module, you need to:

#. Just install this module.

Configuration
=============

No additional configuration is required.

Usage
=====

To use this module, you need to:

#. Go to Inventory > Reporting > Moves Analysis.
#. Enable the "Asiento Contable" column if it is hidden in optional fields.
#. Open any move with accounting impact and click the linked journal entry.

Applies to valuation entries generated by:

* Automatic inventory valuation flows.
* Internal transfers with accounting impact.
* Scrap operations generating accounting entries.
* Manual valuation adjustments linked to stock moves.

.. image:: https://odoo-community.org/website/image/ir.attachment/5784_f2813bd/datas
   :alt: Try me on Runbot
   :target: http://runbot.adhoc.com.ar/

Bug Tracker
===========

Bugs are tracked on `GitHub Issues
<https://github.com/ingadhoc/account-financial-tools/issues>`_. In case of trouble, please
check there if your issue has already been reported. If you spotted it first,
help us smashing it by providing a detailed and welcomed feedback.

Credits
=======

Images
------

* |company| |icon|

Contributors
------------

Maintainer
----------

|company_logo|

This module is maintained by the |company|.

To contribute to this module, please visit https://www.adhoc.com.ar.
