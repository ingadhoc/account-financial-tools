import logging

from odoo import SUPERUSER_ID, api
from odoo.tools import SQL

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Recompute the legal entity head: the punctuation of the Tax ID no longer matters.

    In SQL because the ORM would validate the constraints and stop the update when a branch
    that joins its parent has another fiscal year. Those are logged, to be reviewed by hand.
    """
    env = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
    companies = env["res.company"].search([]).sorted(lambda company: (company.parent_path or "").count("/"))
    heads = {}
    for company in companies:
        parent = company.parent_id
        joined = parent and company._shares_legal_entity_with(parent)
        heads[company.id] = heads[parent.id] if joined else company.id
        if company.legal_entity_root_id.id == heads[company.id]:
            continue
        cr.execute("UPDATE res_company SET legal_entity_root_id = %s WHERE id = %s", [heads[company.id], company.id])
        fnames = [f for f in company._get_legal_entity_delegated_field_names() if company[f] != parent[f]]
        if joined and fnames:
            _logger.info("Company %s has other values than its parent %s in: %s", company.id, parent.id, fnames)
    for table in ("account_journal", "account_fiscal_position"):
        cr.execute(
            SQL(
                """
            UPDATE %s t
               SET legal_entity_root_id = c.legal_entity_root_id
              FROM res_company c
             WHERE c.id = t.company_id
               AND t.legal_entity_root_id IS DISTINCT FROM c.legal_entity_root_id
            """,
                SQL.identifier(table),
            )
        )
    env.invalidate_all()
