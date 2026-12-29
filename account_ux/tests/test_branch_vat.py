from odoo.exceptions import AccessError, ValidationError
from odoo.modules.module import load_script
from odoo.tests import Form, TransactionCase, new_test_user, tagged


@tagged("post_install", "-at_install")
class TestBranchVat(TransactionCase):
    """A branch declares the Tax ID of its parent, or none if it is an auxiliary company.

    Companies have no country on purpose: ``base`` only validates the format of a Tax ID when
    it can determine a country, so the test does not depend on a localization.
    """

    PARENT_VAT = "30111111118"
    OTHER_VAT = "30222222227"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.parent = cls.env["res.company"].create({"name": "Head office", "vat": cls.PARENT_VAT})
        cls.branch = cls._create_branch("Branch", cls.parent)
        cls.auxiliary = cls._create_branch("Auxiliary", cls.parent, vat=False)

    @classmethod
    def _create_branch(cls, name, parent, **vals):
        return cls.env["res.company"].create({"name": name, "parent_id": parent.id, **vals})

    def test_a_new_branch_is_born_with_the_vat_of_its_parent(self):
        self.assertEqual(self.branch.vat, self.PARENT_VAT)
        self.assertEqual(self.branch.legal_entity_root_id, self.parent)

    def test_an_explicit_empty_vat_is_respected(self):
        self.assertFalse(self.auxiliary.vat)
        self.assertEqual(self.auxiliary.legal_entity_root_id, self.auxiliary)

    def test_a_given_partner_keeps_its_own_vat(self):
        partner = self.env["res.partner"].create({"name": "Auxiliary with contact"})
        branch = self._create_branch("Auxiliary with contact", self.parent, partner_id=partner.id)
        self.assertFalse(branch.vat)

    def test_the_form_suggests_the_vat_and_lets_you_clear_it(self):
        # as the "Branches" button does: a regular user, with the parent in the context
        user = self.env.ref("base.user_admin")
        user.company_ids |= self.parent
        Company = self.env["res.company"].with_user(user).with_context(default_parent_id=self.parent.id)
        with Form(Company, "base.view_company_form") as form:
            form.name = "Branch by form"
            self.assertEqual(form.vat, self.PARENT_VAT)
        self.assertEqual(form.record.legal_entity_root_id, self.parent)

        with Form(Company, "base.view_company_form") as form:
            form.name = "Auxiliary by form"
            form.vat = False
        self.assertFalse(form.record.vat)

    def test_the_form_does_not_suggest_the_vat_to_a_branch_of_another_country(self):
        country, other_country = self.env.ref("base.ar"), self.env.ref("base.cl")
        self.parent.partner_id.country_id = country
        user = self.env.ref("base.user_admin")
        user.company_ids |= self.parent
        Company = self.env["res.company"].with_user(user).with_context(default_parent_id=self.parent.id)
        with Form(Company, "base.view_company_form") as form:
            form.name = "Branch by form"
            form.country_id = country
            self.assertEqual(form.vat, self.PARENT_VAT)
            form.country_id = other_country
            self.assertFalse(form.vat)
            form.country_id = country
            self.assertFalse(form.vat, "whoever leaves it empty wants an auxiliary")
            # Saved without a country, not to install a localization
            form.country_id = self.env["res.country"]

        # The country may also be there before the parent
        company = self.env["res.company"].new({"parent_id": self.parent.id, "country_id": other_country.id})
        company._onchange_parent_id_vat()
        self.assertFalse(company.vat)

    def test_another_vat_is_rejected(self):
        with self.assertRaises(ValidationError):
            self._create_branch("Another legal entity", self.parent, vat=self.OTHER_VAT)
        for company in (self.branch, self.auxiliary):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                company.vat = self.OTHER_VAT
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.auxiliary.partner_id.vat = self.OTHER_VAT

    def test_another_vat_is_rejected_through_the_contact(self):
        partner = self.env["res.partner"].create({"name": "Another legal entity", "vat": self.OTHER_VAT})
        with self.assertRaises(ValidationError):
            self._create_branch("Another legal entity", self.parent, partner_id=partner.id)
        with self.assertRaises(ValidationError):
            self.auxiliary.partner_id = partner

    def test_a_branch_cannot_have_a_vat_if_its_parent_has_none(self):
        with self.assertRaises(ValidationError):
            self._create_branch("Below the auxiliary", self.auxiliary, vat=self.PARENT_VAT)
        below = self._create_branch("Below the auxiliary", self.auxiliary)
        self.assertFalse(below.vat)

    def test_changing_the_vat_takes_the_legal_entity_along(self):
        grandchild = self._create_branch("Grandchild", self.branch)
        archived = self._create_branch("Archived", self.parent)
        archived.active = False

        self.parent.vat = self.OTHER_VAT

        for company in (self.parent, self.branch, grandchild, archived):
            self.assertEqual(company.vat, self.OTHER_VAT, company.name)
            self.assertEqual(company.legal_entity_root_id, self.parent, company.name)
        self.assertFalse(self.auxiliary.vat, "an auxiliary stays out of the legal entity")

    def test_changing_the_vat_from_the_contact_takes_the_legal_entity_along(self):
        self.parent.partner_id.write({"vat": self.OTHER_VAT, "street": "Main street"})
        self.assertEqual(self.branch.vat, self.OTHER_VAT)
        self.assertFalse(self.branch.street)

    def test_the_change_only_travels_down(self):
        """A branch turned into an auxiliary drops its own branches, never its parent."""
        grandchild = self._create_branch("Grandchild", self.branch)
        self.branch.vat = False
        self.assertFalse(grandchild.vat)
        self.assertEqual(self.parent.vat, self.PARENT_VAT)

    def test_the_format_of_the_vat_does_not_matter(self):
        """With a country Odoo stores the number compacted, but the company keeps what was typed until saved."""
        vals = {"country_id": self.env.ref("base.ar").id, "currency_id": self.env.ref("base.ARS").id}
        self.env.ref("base.ARS").active = True
        parent = self.env["res.company"].create({"name": "AR head office", "vat": "30714295698", **vals})
        branch = self._create_branch("AR branch", parent, vat="30-71429569-8", **vals)
        self.assertEqual(branch.legal_entity_root_id, parent)

        without_country = self._create_branch("Without country", parent, vat="30-71429569-8")
        self.assertEqual(without_country.legal_entity_root_id, parent)

        parent.vat = "30-71101707-7"
        self.assertEqual((parent | branch).partner_id.mapped("vat"), ["30711017077"] * 2)
        self.assertEqual(without_country.vat, "30711017077")
        self.assertEqual(branch.legal_entity_root_id, parent)

        parent.vat = "30714295698"
        parent.vat = "30-71101707-7"
        self.assertEqual((parent | branch).partner_id.mapped("vat"), ["30711017077"] * 2)

    def test_archived_companies_follow_the_rule_too(self):
        self.branch.active = False
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.branch.vat = self.OTHER_VAT
        self.branch.active = True

        self.parent.active = False
        self.parent.vat = self.OTHER_VAT
        self.assertEqual(self.branch.vat, self.OTHER_VAT)

    def test_a_company_whose_contact_hangs_from_another_one_takes_its_branches_along(self):
        """Odoo itself copies the Tax ID to the child contact, whatever company it belongs to."""
        other = self.env["res.company"].create({"name": "Other head office", "vat": self.PARENT_VAT})
        other_branch = self._create_branch("Other branch", other)
        other.partner_id.write({"is_company": False, "parent_id": self.parent.partner_id.id})

        self.parent.vat = self.OTHER_VAT

        self.assertEqual(other.vat, self.OTHER_VAT)
        self.assertEqual(other_branch.vat, self.OTHER_VAT)

    def test_a_parent_without_country_still_gives_its_vat(self):
        ars = self.env.ref("base.ARS")
        ars.active = True
        branch = self._create_branch(
            "With country",
            self.env["res.company"].create({"name": "No country", "vat": "30714295698", "currency_id": ars.id}),
            country_id=self.env.ref("base.ar").id,
            currency_id=ars.id,
        )
        self.assertEqual(branch.vat, "30714295698")

    def test_the_form_warns_which_branches_change(self):
        self.parent.vat = self.PARENT_VAT
        company = self.env["res.company"].new({"vat": self.OTHER_VAT}, origin=self.parent)
        warning = company._onchange_vat_warn_branches()["warning"]
        self.assertIn(self.branch.name, warning["message"])
        self.assertNotIn(self.auxiliary.name, warning["message"])

        cleared = self.env["res.company"].new({"vat": False}, origin=self.parent)._onchange_vat_warn_branches()
        self.assertIn(self.branch.name, cleared["warning"]["message"])
        self.assertIn("without one", cleared["warning"]["message"])

        same_number = self.env["res.company"].new({"vat": "30-11111111-8"}, origin=self.parent)
        self.assertFalse(same_number._onchange_vat_warn_branches())

        lonely = self.env["res.company"].create({"name": "Lonely", "vat": self.PARENT_VAT})
        self.assertFalse(
            self.env["res.company"].new({"vat": self.OTHER_VAT}, origin=lonely)._onchange_vat_warn_branches()
        )

    def test_the_form_warns_what_an_auxiliary_takes_from_its_parent(self):
        def onchange(vat):
            company = self.env["res.company"].new({"vat": vat}, origin=self.auxiliary)
            return company._onchange_vat_warn_joins_parent()

        self.assertFalse(onchange(self.PARENT_VAT), "nothing changes with the same settings")

        self.auxiliary.write({"fiscalyear_last_day": 30, "fiscalyear_last_month": "6"})
        label = self.env["res.company"].fields_get(["fiscalyear_last_month"])["fiscalyear_last_month"]["string"]
        self.assertIn(label, onchange(self.PARENT_VAT)["warning"]["message"])
        self.assertFalse(onchange(False))

    def test_editing_contacts_is_not_enough_to_change_other_companies(self):
        user = new_test_user(self.env, "branch_vat_contacts", groups="base.group_user,base.group_partner_manager")
        self.auxiliary.write({"fiscalyear_last_day": 30, "fiscalyear_last_month": "6"})
        with self.assertRaises(AccessError):
            self.auxiliary.partner_id.with_user(user).vat = self.PARENT_VAT
        with self.assertRaises(AccessError):
            self.parent.partner_id.with_user(user).vat = self.OTHER_VAT
        self.assertEqual(self.auxiliary.fiscalyear_last_month, "6")
        self.assertEqual(self.branch.vat, self.PARENT_VAT)
        # The same number again changes nothing on other companies
        self.parent.partner_id.with_user(user).vat = self.PARENT_VAT

    def test_the_vat_is_read_when_the_contact_belongs_to_a_company_not_selected(self):
        user = new_test_user(self.env, "branch_vat_admin", groups="base.group_system")
        self.parent.partner_id.company_id = self.parent
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual(self.parent.with_user(user)._normalized_vat(), self.PARENT_VAT)

    def test_the_migration_recomputes_the_head_ignoring_punctuation(self):
        journal = self.env["account.journal"].create(
            {"name": "Auxiliary journal", "code": "AUXJ", "type": "general", "company_id": self.auxiliary.id}
        )
        self.assertEqual(journal.legal_entity_root_id, self.auxiliary)
        self.env.flush_all()
        self.env.cr.execute(
            "UPDATE res_partner SET vat = %s WHERE id = %s", ["30-11111111-8", self.auxiliary.partner_id.id]
        )
        self.env.invalidate_all()
        self.assertEqual(self.auxiliary.legal_entity_root_id, self.auxiliary)

        script = load_script("account_ux/migrations/20.0.1.2.0/post-migration.py", "account_ux_post_migration")
        script.migrate(self.env.cr, "20.0.1.1.0")

        self.assertEqual(self.auxiliary.legal_entity_root_id, self.parent)
        self.assertEqual(journal.legal_entity_root_id, self.parent)

    def test_companies_written_together_take_the_policy_from_top_to_bottom(self):
        below = self._create_branch("Below the auxiliary", self.auxiliary)
        self.auxiliary.write({"fiscalyear_last_day": 30, "fiscalyear_last_month": "6"})
        below.write({"fiscalyear_last_day": 31, "fiscalyear_last_month": "3"})

        (below | self.auxiliary).partner_id.write({"vat": self.PARENT_VAT})

        for company in (self.auxiliary, below):
            self.assertEqual(company.legal_entity_root_id, self.parent)
            self.assertEqual(company.fiscalyear_last_month, self.parent.fiscalyear_last_month)

    def test_another_contact_on_the_parent_cannot_bring_another_vat(self):
        contact = self.env["res.partner"].create({"name": "Another contact", "vat": self.OTHER_VAT})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.parent.partner_id = contact
