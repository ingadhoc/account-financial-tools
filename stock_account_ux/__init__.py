from odoo.tools.translate import TranslationImporter

from . import models
from . import report
from . import wizard


def overwrite_extra_terms(env):
    """Force the terms of i18n_extra, and only those: Odoo keeps the ones already stored."""
    importer = TranslationImporter(env.cr, verbose=False)
    for lang, _name in env["res.lang"].get_installed():
        if lang.startswith("es"):
            importer.load_file("stock_account_ux/i18n_extra/es.po", lang)
    importer.save(overwrite=True)


def post_init_hook(env):
    """Limpia ``account_stock_expense_id`` en las cuentas existentes al instalar."""
    accounts = env["account.account"].sudo().search([("account_stock_expense_id", "!=", False)])
    accounts.write({"account_stock_expense_id": False})
    overwrite_extra_terms(env)
