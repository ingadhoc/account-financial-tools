from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase


class TestJournalRestriction(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        cls.manager = cls._create_user(
            "journal_restriction_manager",
            [cls.env.ref("account.group_account_manager").id, cls.env.ref("base.group_erp_manager").id],
        )
        cls.user = cls._create_user("journal_restriction_user", [cls.env.ref("account.group_account_user").id])
        cls.journals = cls.env["account.journal"].with_user(cls.manager).with_company(company)

    @classmethod
    def _create_user(cls, login, group_ids):
        company = cls.env.company
        return cls.env["res.users"].create(
            {
                "name": login,
                "login": login,
                "company_id": company.id,
                "company_ids": [Command.set(company.ids)],
                "group_ids": [Command.set(group_ids)],
            }
        )

    def _create_journal(self, code, **vals):
        return self.journals.create({"name": code, "code": code, "type": "general", **vals})

    def _sees(self, user, journal):
        return bool(self.env["account.journal"].with_user(user).search([("id", "=", journal.id)]))

    def _assert_restriction_consistent(self, journals):
        """A journal never has both restrictions, and the selector matches its users."""
        journals.invalidate_recordset()
        for journal in journals.sudo():
            self.assertFalse(
                journal.user_ids and journal.modification_user_ids,
                f"Journal {journal.name} has both total and modification restrictions",
            )
            expected = "total" if journal.user_ids else "modification" if journal.modification_user_ids else "none"
            self.assertEqual(journal.journal_restriction, expected, f"Wrong restriction type on {journal.name}")

    def test_restriction_invariant(self):
        """The consistency check passes on a sane journal and catches one with both restrictions."""
        journal = self._create_journal("JRI", user_ids=[Command.set(self.manager.ids)])
        self._assert_restriction_consistent(journal)
        # Bypass the constraint to build a broken journal
        self.env.cr.execute(
            "INSERT INTO journal_security_journal_modification_users (journal_id, user_id) VALUES (%s, %s)",
            (journal.id, self.manager.id),
        )
        with self.assertRaises(AssertionError):
            self._assert_restriction_consistent(journal)

    def test_restriction_change_applies_now(self):
        """Removing a user from a restricted journal hides it in the same transaction,
        whether the change is made on the journal or on the user (import of users)."""
        for side in ("journal", "user"):
            with self.subTest(side=side):
                journal = self._create_journal(
                    f"JRA{side[0].upper()}", user_ids=[Command.set((self.manager | self.user).ids)]
                )
                with self.subTest("the allowed user sees the journal"):
                    # This read also caches the user's access domain
                    self.assertTrue(self._sees(self.user, journal))
                if side == "journal":
                    journal.write({"user_ids": [Command.unlink(self.user.id)]})
                else:
                    self.user.with_user(self.manager).write({"journal_ids": [Command.unlink(journal.id)]})
                with self.subTest("once removed, the user stops seeing it without a restart"):
                    self.assertFalse(self._sees(self.user, journal))
                self._assert_restriction_consistent(journal)

    def test_restriction_controls(self):
        """The exclusivity and self-inclusion controls apply from the journal and from the user."""
        users = self.env["res.users"].with_user(self.manager)
        for side in ("journal", "user"):
            with self.subTest(side=side):
                journal = self._create_journal(f"JRB{side[0].upper()}", user_ids=[Command.set(self.manager.ids)])
                with self.subTest("a journal can not have both restrictions"), self.assertRaises(ValidationError):
                    if side == "journal":
                        journal.write({"modification_user_ids": [Command.link(self.manager.id)]})
                    else:
                        users.browse(self.manager.id).write({"modification_journal_ids": [Command.link(journal.id)]})
                other = self._create_journal(f"JRC{side[0].upper()}")
                with self.subTest("a journal can not be restricted without including yourself"):
                    with self.assertRaises(ValidationError):
                        if side == "journal":
                            other.write({"user_ids": [Command.set(self.user.ids)]})
                        else:
                            users.browse(self.user.id).write({"journal_ids": [Command.link(other.id)]})
                self._assert_restriction_consistent(journal | other)
        with self.subTest("journals with different restrictions can be created together"):
            created = self.journals.create(
                [
                    {"name": "JRT", "code": "JRT", "type": "general", "user_ids": [Command.set(self.manager.ids)]},
                    {
                        "name": "JRM",
                        "code": "JRM",
                        "type": "general",
                        "modification_user_ids": [Command.set(self.manager.ids)],
                    },
                ]
            )
            self._assert_restriction_consistent(created)

    def test_restriction_selector_write(self):
        """Writing only the restriction type (API or import of journals) moves or clears the users."""
        journal = self._create_journal("JRS", user_ids=[Command.set(self.manager.ids)])
        with self.subTest("switching from total to modification moves the users"):
            journal.write({"journal_restriction": "modification"})
            self.assertFalse(journal.user_ids)
            self.assertEqual(journal.modification_user_ids, self.manager)
        with self.subTest("switching to none clears both lists"):
            journal.write({"journal_restriction": "none"})
            self.assertFalse(journal.user_ids | journal.modification_user_ids)
        with self.subTest("choosing total without users restricts nothing"):
            journal.write({"journal_restriction": "total"})
            journal.invalidate_recordset()
            self.assertEqual(journal.journal_restriction, "none")
        self._assert_restriction_consistent(journal)
