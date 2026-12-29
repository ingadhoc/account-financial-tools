import re

from lxml import etree
from odoo import _, api, fields, models
from odoo.exceptions import ValidationError

# Core already reads the slash as "no Tax ID" (``res.partner.has_vat``). Here it
# also carries an intent: a company
# with ``/`` is explicitly declaring that it is NOT the parent's legal entity.
VAT_NOT_APPLICABLE = "/"


class ResCompany(models.Model):
    _name = "res.company"
    _inherit = ["res.company", "branch.debt.read.mixin"]

    reconcile_on_company_currency = fields.Boolean(
        help="This option enables open documents in the payment report when reconciling debt with secondary currency, "
        "if the account doesn't have a currency configured, then reconcile on company currency. This will avoid all the automatic "
        "exchange rates journal entries by forcing same rate of the original document being reconcile. "
        "IMPORTANT: If you change this setting if you reconcile any previous item and re-reconcile it, "
        "it will be reconciled with the new mechanism"
    )
    block_intercompany_conciliation = fields.Selection(
        [
            ("none", "Don't block"),
            ("all", "Block always"),
            ("other_legal_entity", "Block between different legal entities"),
        ],
        string="Block Inter-Company Reconciliation",
        default="none",
        required=True,
        help="Set on the root of a branch tree. It decides which journal items of different companies can be "
        "reconciled together, and whose debt the users of the 'Read and collect the debt of other branches' group "
        "can read and collect, even from companies they have no access to:\n"
        "* Don't block: every company of the tree.\n"
        "* Block always: none, each company only reconciles its own journal items.\n"
        "* Block between different legal entities: only the companies of the same legal entity.",
    )
    legal_entity_root_id = fields.Many2one(
        "res.company",
        string="Legal Entity Head",
        compute="_compute_legal_entity_root_id",
        store=True,
        index=True,
        recursive=True,
        help="Company at the top of the branch chain that makes up this company's legal entity. Two companies "
        "are the same legal entity only when they explicitly declare the same Tax ID and every company "
        "between them declares it too; a company without a valid Tax ID is always its own legal entity. "
        "Stored and indexed on purpose: unlike the Tax ID itself, this can be used in record rules and in "
        "report filters.",
    )

    def _normalized_vat(self):
        """The Tax ID that identifies this company's legal entity, or an empty string.

        Both an empty Tax ID and ``/`` return empty, which is what makes them behave as
        "I am my own legal entity". They are not synonyms in intent —``/`` is an explicit
        declaration, an empty one is usually data nobody loaded— but neither of them ever
        joins the parent's entity.
        """
        self.ensure_one()
        # The partner has the number as Odoo formats it on save, the related field may still have it as typed
        # Sudo as the related field does: the contact may belong to a company the user has not selected
        vat = ((self.sudo().partner_id.vat if self.id else self.vat) or "").strip()
        return "" if vat == VAT_NOT_APPLICABLE else vat

    def _shares_legal_entity_with(self, other):
        """Whether ``self`` and ``other`` are the same legal entity, compared directly.

        Literal equality of a declared Tax ID, with no inheritance whatsoever: an empty
        Tax ID never takes the parent's one. This is where we diverge from the native
        ``_get_branches_with_same_vat``, whose docstring states that an empty Tax ID
        counts as the closest parent's one — the behaviour that puts an auxiliary company
        inside the parent's VAT book without anyone asking for it.
        """
        self.ensure_one()
        other.ensure_one()
        return other._declares_vat(self._normalized_vat())

    def _declares_vat(self, vat):
        self.ensure_one()
        own_vat = self._compact_vat(self._normalized_vat())
        return bool(own_vat) and own_vat == self._compact_vat(vat)

    @api.model
    def _compact_vat(self, vat):
        """Without a country Odoo stores the number as typed, so its punctuation says nothing."""
        vat = re.sub(r"[\s.\-]", "", str(vat or "")).upper()
        return "" if vat == VAT_NOT_APPLICABLE else vat

    def _join_parent_legal_entity(self, vat):
        """Take the parent's accounting policy when ``vat``, about to be written, is the parent's Tax ID.

        Every company of a legal entity shares it, so an auxiliary with another one could not join.
        Parents go first: their branches may be getting the same Tax ID in this write.
        """
        for company in self.sorted(lambda company: (company.parent_path or "").count("/")):
            parent = company.parent_id
            vals = {
                fname: self._fields[fname].convert_to_write(parent[fname], parent)
                for fname in company._get_fields_taken_from_parent(vat, written_together=self)
            }
            if vals:
                company.write(vals)

    def _get_fields_taken_from_parent(self, vat, written_together=()):
        """Names of the fields that change on ``self`` if ``vat`` makes it join its parent's legal entity.

        ``written_together`` are the companies that are getting that same ``vat``.
        """
        self.ensure_one()
        parent = self.parent_id
        if not parent:
            return []
        if parent in written_together:
            joins = bool(self._compact_vat(vat))
        else:
            joins = parent._declares_vat(vat) and not self._shares_legal_entity_with(parent)
        if not joins:
            return []
        return [
            fname
            for fname in self._get_legal_entity_delegated_field_names()
            # Never empty a value: account_reports fails without an opening date
            if self[fname] != parent[fname] and (parent[fname] or self._fields[fname].type == "boolean")
        ]

    @api.depends(
        "parent_id",
        "partner_id.vat",
        "parent_id.partner_id.vat",
        "parent_id.legal_entity_root_id",
    )
    def _compute_legal_entity_root_id(self):
        """Walk up while the Tax ID keeps matching; stop at the first break.

        ``recursive=True`` does the walking: each company only looks at its parent, and
        the head propagates down the tree. The chain has to be unbroken, so with parent
        ``123`` / child without Tax ID / grandchild ``123``, the grandchild is NOT the
        parent's entity — it is its own. That configuration is rejected by
        ``_check_legal_entity_vat_chain`` anyway, like any Tax ID other than the parent's.
        """
        for company in self:
            parent = company.parent_id
            if parent and company._shares_legal_entity_with(parent):
                company.legal_entity_root_id = parent.legal_entity_root_id
            else:
                company.legal_entity_root_id = company

    def cache_invalidation_fields(self):
        # Both decide the read rules on journal entries (the Tax ID through the legal entity), and those are cached.
        return super().cache_invalidation_fields() | {"block_intercompany_conciliation", "vat"}

    def _get_branch_debt_companies(self):
        """The companies whose debt can be read, collected and reconciled from ``self``.

        It follows ``block_intercompany_conciliation`` of the root of the tree: if documents
        of different companies can be reconciled together, whoever does it has to see and
        reach both sides, whether or not they have access to the other company. The whole
        tree when nothing is blocked, the legal entity of ``self`` when only different legal
        entities are, and nothing when everything is or there is no tree; callers fall back
        to their own scope.
        """
        self.ensure_one()
        root = self.sudo().root_id
        if not root.child_ids or root.block_intercompany_conciliation == "all":
            return self.env["res.company"]
        if root.block_intercompany_conciliation == "other_legal_entity":
            return self._get_legal_entity_companies()
        return self.env["res.company"].sudo().search([("id", "child_of", root.id)]).with_env(self.env)

    def _get_legal_entity_companies(self, accessible_only=False):
        """The companies that make up the same legal entity as ``self``.

        This is the single criterion the whole branch scoping hangs from: reports and
        returns, our own settlement gates, and which records get shared to branches.

        :param accessible_only: exclude companies outside ``self.env.companies``.
        :return: recordset with ``self`` as its first element, same contract as the
            native ``_get_branches_with_same_vat`` (callers use it to restore the
            active company).
        """
        self.ensure_one()
        current = self.sudo()
        candidates = (
            self.env["res.company"].sudo().search([("legal_entity_root_id", "=", current.legal_entity_root_id.id)])
        )
        if accessible_only:
            candidates &= current.root_id._accessible_branches()
        return self.browse([current.id] + (candidates - current).ids)

    def _get_filing_company(self):
        """The one of ``self`` that books an entry for all of them, empty if none can.

        ``self`` must be a single legal entity —an entry never mixes Tax IDs— and one of
        its companies must be an ancestor of all the others: that one files. Two sisters
        without their parent are rejected because an account living only in one branch is
        not reachable from the other (``account.account`` checks companies with
        ``check_companies_domain_parent_of``), so the entry would fail the company check.

        ``parent_ids`` holds the company itself, so a single company is its own filing
        company and at most one company can satisfy it.
        """
        # Sudo: the selector may hold companies whose ancestors the user cannot read.
        companies = self.sudo()
        if len(companies.legal_entity_root_id) != 1:
            return self.browse()
        head = companies.filtered(lambda company: all(company in other.parent_ids for other in companies))
        return self.browse(head.ids)

    def _get_legal_entity_companies_left_out(self, selectable_only=False):
        """The companies of the active company's legal entity that ``self`` leaves out.

        :param selectable_only: keep only the ones the user can tick in the company selector.
        """
        # Sudo: they are outside the selection, so record rules hide them from non-managers.
        missing = self.env.company._get_legal_entity_companies().sudo() - self.sudo()
        if selectable_only:
            missing &= self.env.user.sudo().company_ids
        return missing

    @api.constrains("parent_id", "partner_id")
    def _check_legal_entity_chain_on_hierarchy(self):
        # The branches too: another contact brings another Tax ID, and nothing propagates it
        companies = self.sudo().with_context(active_test=False)
        (companies | companies.child_ids)._check_legal_entity_vat_chain()

    def _check_legal_entity_vat_chain(self):
        """A branch declares its parent's Tax ID or none: another one is another company, not a branch.

        Only looks at the parent. When it is the parent that changes, its branches
        take the new Tax ID right after (``res.partner.write``).
        """
        for company in self:
            parent = company.parent_id
            if not parent or not company._normalized_vat() or company._shares_legal_entity_with(parent):
                continue
            raise ValidationError(
                _(
                    "«%(company)s» is a branch of «%(parent)s» and declares another Tax ID (%(vat)s instead of "
                    "%(parent_vat)s). A branch has to declare the Tax ID of its parent, or none if it is an "
                    "auxiliary company. If it really is another legal entity, create it as a separate company, "
                    "without a parent.",
                    company=company.display_name,
                    parent=parent.display_name,
                    vat=company._normalized_vat(),
                    parent_vat=parent._normalized_vat() or _("none"),
                )
            )

    def _get_branches_following_vat(self):
        """The branches below ``self`` that are its same legal entity, archived ones included."""
        self.ensure_one()
        company = self.sudo().with_context(active_test=False)
        return company.search([("id", "child_of", company.id), ("id", "!=", company.id)]).filtered(
            lambda branch: branch.legal_entity_root_id == company.legal_entity_root_id
        )

    @api.onchange("parent_id")
    def _onchange_parent_id_vat(self):
        """A new branch starts as its parent's legal entity; clearing the Tax ID makes it an auxiliary."""
        if self.parent_id and not self.vat and not self._is_from_another_country_than_parent():
            self.vat = self.parent_id._normalized_vat()

    @api.onchange("country_id")
    def _onchange_country_id_vat(self):
        """The Tax ID of the parent is no suggestion for a new branch of another country, as in ``create``.

        It only removes it: filling it in again would undo the choice of who left it empty.
        """
        if (
            not self._origin
            and self._is_from_another_country_than_parent()
            and self._shares_legal_entity_with(self.parent_id)
        ):
            self.vat = False

    def _is_from_another_country_than_parent(self):
        self.ensure_one()
        countries = self.country_id, self.parent_id.country_id
        return all(countries) and countries[0] != countries[1]

    @api.onchange("vat")
    def _onchange_vat_warn_branches(self):
        company = self._origin
        # The same number with another punctuation changes nothing
        if not company or self._compact_vat(self.vat) == self._compact_vat(company.vat):
            return
        branches = company._get_branches_following_vat()
        if branches:
            names = {"company": company.display_name, "branches": ", ".join(branches.mapped("name"))}
            if self._normalized_vat():
                message = _(
                    "These branches declare the same Tax ID as «%(company)s» and will take the new one when you "
                    "save: %(branches)s.",
                    **names,
                )
            else:
                message = _(
                    "These branches declare the same Tax ID as «%(company)s» and will be left without one when you "
                    "save, as auxiliary companies: %(branches)s. If you set the Tax ID of «%(company)s» again later, "
                    "you will have to set it on each of them too.",
                    **names,
                )
            return {"warning": {"title": _("The Tax ID of the branches changes too"), "message": message}}

    @api.onchange("vat")
    def _onchange_vat_warn_joins_parent(self):
        company = self._origin.sudo()
        fnames = company._get_fields_taken_from_parent(self.vat) if company else []
        if fnames:
            labels = self.fields_get(fnames, ["string"])
            message = _(
                "With the Tax ID of «%(parent)s», «%(company)s» becomes part of its legal entity. When you save, "
                "it will take these settings from «%(parent)s»: %(fields)s.",
                parent=company.parent_id.display_name,
                company=company.display_name,
                fields=", ".join(labels[fname]["string"] for fname in fnames),
            )
            return {"warning": {"title": _("The company takes the settings of its parent"), "message": message}}

    # ------------------------------------------------------------------
    # Fields delegated to the head of the legal entity
    # ------------------------------------------------------------------

    def _get_legal_entity_delegated_field_names(self):
        """Fields that every company of a legal entity has to share, and nothing else.

        Second tier of the delegation core does to the root company
        (``_get_company_root_delegated_field_names``), with the same mechanics and the
        same five enforcement points —the onchange, the copy on ``create``, the
        propagation on ``write``, the constraint and the readonly in the view— except
        that the comparison against the parent only applies while the parent is the same
        legal entity. A company that heads its own entity is free, and becomes the
        reference for its own subtree.

        What lands here is the accounting policy of the legal entity: the fiscal year it
        closes and files with, whether it reverses with storno accounting and whether it
        uses cash basis. All three are decided by whoever signs the return, so two
        entities that happen to hang from the same branch tree have no reason to answer
        them the same way.

        ``currency_id`` is the only one left at the root, and on purpose: under branches
        we do want the currency —and with it the chart of accounts and the stock
        valuation— identical across the whole tree, whatever the Tax ID says.

        What this does NOT fix, so nobody reads more into it than there is: it makes
        these *settable* per legal entity, and nothing else. Two things still break with
        uneven fiscal years, each one its own development —the lock dates, which core
        resolves by walking the whole chain of parents and taking the maximum (so closing
        at the root still blocks a branch, and the hard lock admits no exception), and
        the general ledger's cut of the year result, which uses a single date for every
        selected company and therefore gives a wrong number with no error.
        """
        return [
            "fiscalyear_last_day",
            "fiscalyear_last_month",
            "account_storno",
            "tax_exigibility",
        ]

    def _get_company_root_delegated_field_names(self):
        """Move the fiscal year out of the root tier and into the legal entity tier.

        Taking the names out of this list is what turns off core's five enforcement
        points for them; the ones below put the same five back with the entity scope.
        """
        delegated_to_entity = set(self._get_legal_entity_delegated_field_names())
        return [
            fname for fname in super()._get_company_root_delegated_field_names() if fname not in delegated_to_entity
        ]

    @api.onchange("parent_id")
    def _onchange_parent_id_legal_entity_delegated_fields(self):
        """Show the parent's value as soon as a parent is picked, like core does.

        Deliberately not conditioned on sharing the legal entity: at this point of the
        form the Tax ID may not even be loaded yet, and the parent's calendar is a better
        starting point than the 12/31 default in both cases. If the company turns out to
        be its own legal entity it is free to change it afterwards; if it does not, the
        constraint would have demanded this value anyway.
        """
        if self.parent_id:
            for fname in self._get_legal_entity_delegated_field_names():
                if self[fname] != self.parent_id[fname]:
                    self[fname] = self.parent_id[fname]

    @api.onchange("reconcile_on_company_currency")
    def _onchange_reconcile_on_company_currency(self):
        if self._origin.reconcile_on_company_currency and not self.reconcile_on_company_currency:
            return {
                "warning": {
                    "title": _("Warning for %s", self.name),
                    "message": _(
                        "You are deactivating 'Reconcile on company currency'. "
                        "Future reconciliations will no longer use the company currency, "
                        "which could reintroduce exchange rate differences."
                    ),
                }
            }

    @api.model_create_multi
    def create(self, vals_list):
        """Keep the parent's value as the default of a new branch.

        Core does this for every root-delegated field (``res_company.create``) and these
        are no longer part of that list, so the copy has to be restored: a branch born
        inside its parent's legal entity has to match it —
        ``_check_legal_entity_delegated_fields`` demands it, and without the copy creating
        a branch of a company that closes in June would fail against the 12/31 default—
        and one born as its own legal entity is better off starting from its parent's
        policy, which it is free to change afterwards.
        """
        delegated_fnames = self._get_legal_entity_delegated_field_names()
        for vals in vals_list:
            if parent := self.browse(vals.get("parent_id")):
                # An explicit Tax ID (even an empty one), partner or country is the caller's choice
                other_country = parent.country_id and vals.get("country_id") not in (None, False, parent.country_id.id)
                if "vat" not in vals and not vals.get("partner_id") and not other_country:
                    vals["vat"] = parent._normalized_vat()
                for fname in delegated_fnames:
                    vals.setdefault(fname, self._fields[fname].convert_to_write(parent[fname], parent))
        return super().create(vals_list)

    def write(self, vals):
        """Propagate a change made on the head of a legal entity to the rest of it.

        Core propagates from the root to every branch below it; here the value travels
        only inside the legal entity, so the branches that are another entity keep
        theirs. Only a head propagates, which is also what stops the recursion: the
        companies written below are not heads, so their own ``write`` propagates nothing.
        """
        changed = sorted(set(vals) & set(self._get_legal_entity_delegated_field_names()))
        if changed:
            # Recomputing a stored field validates its constraints, so a pending entity head
            # must be settled before the head's value changes and not halfway the propagation.
            self.env["res.company"].sudo().flush_model(["legal_entity_root_id"])
        res = super().write(vals)
        if changed:
            for company in self:
                if company.legal_entity_root_id != company:
                    continue
                entity_branches = (company._get_legal_entity_companies() - company).sudo()
                if entity_branches:
                    entity_branches.write(
                        {
                            fname: self._fields[fname].convert_to_write(company[fname], entity_branches)
                            for fname in changed
                        }
                    )
        return res

    @api.constrains(lambda self: self._get_legal_entity_delegated_field_names() + ["parent_id", "legal_entity_root_id"])
    def _check_legal_entity_delegated_fields(self):
        """Demand the parent's value, but only up to the boundary of the legal entity.

        Core's constraint (``_check_root_delegated_fields``) demands it across the whole
        branch tree; stopping at the boundary is exactly what lets two legal entities
        under the same tree close their year on different days.

        ``legal_entity_root_id`` is watched, and not ``vat``: the Tax ID is a non-stored
        related field so it cannot be watched directly, but every change to it recomputes
        the stored head. A company that is given the Tax ID of its parent takes these values
        first (``_join_parent_legal_entity``), so this only rejects what could not be taken,
        such as a value the parent does not have.
        """
        for company in self:
            parent = company.parent_id
            if not parent or not company._shares_legal_entity_with(parent):
                continue
            for fname in company._get_legal_entity_delegated_field_names():
                if company[fname] == parent[fname]:
                    continue
                description = self.env["ir.model.fields"]._get("res.company", fname).field_description
                raise ValidationError(
                    _(
                        "«%(company)s» and «%(parent)s» declare the same Tax ID (%(vat)s), so they are the "
                        "same legal entity and their «%(field)s» has to be the same. Either change it on "
                        "«%(parent)s», which applies it to the whole legal entity, or clear the Tax ID of "
                        "«%(company)s» if it is an auxiliary company.",
                        company=company.display_name,
                        parent=parent.display_name,
                        vat=company._normalized_vat(),
                        field=description,
                    )
                )

    @api.model
    def _get_view(self, view_id=None, view_type="form", **options):
        """Readonly inside a legal entity, instead of on every branch.

        Core marks the root-delegated fields readonly with a flat ``parent_id != False``
        (``res_company._get_view``), and the fiscal year left that list, so it needs its
        own modifier. Comparing the stored head against the record covers the three
        cases: the head of an entity stays editable, a company inside somebody else's
        entity is readonly, and a branch being created —no ``id`` yet, head already
        computed from the parent by the onchange— is readonly too.
        """
        arch, view = super()._get_view(view_id, view_type, **options)
        delegated_fnames = set(self._get_legal_entity_delegated_field_names())
        delegated_nodes = [node for node in arch.iter("field") if node.get("name") in delegated_fnames]
        if delegated_nodes:
            for node in delegated_nodes:
                node.set("readonly", "legal_entity_root_id != id")
            if not any(node.get("name") == "legal_entity_root_id" for node in arch.iter("field")):
                # The modifier is evaluated client side, so the field it reads has to be
                # in the view. Our own form view already carries it; any other view that
                # shows a delegated field gets it added here.
                delegated_nodes[0].addprevious(
                    etree.Element("field", {"name": "legal_entity_root_id", "invisible": "1"})
                )
        return arch, view

    def get_next_batch_payment_communication(self):
        """Create the batch payment sequence when the company has none.

        Core creates it on company creation and on ``account`` install, but not for a company
        that reaches an update without it (e.g. a database migrated from a version where the
        field did not exist). Then ``next_by_id()`` runs on an empty recordset, and since
        ``use_date_range`` reads False the no-gap branch queries ``ir_sequence`` with
        ``id=false``, crashing with "operator does not exist: integer = boolean".

        Only paying several customer invoices at once reaches this code: outbound payments build
        the communication from the moves references instead.
        """
        self.ensure_one()
        self.sudo()._create_batch_payment_sequence()
        return super().get_next_batch_payment_communication()
