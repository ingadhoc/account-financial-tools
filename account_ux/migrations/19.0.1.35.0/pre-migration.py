from openupgradelib import openupgrade


@openupgrade.migrate()
def migrate(env, version):
    """Keep the fiscal positions that already exist reaching every branch.

    A new fiscal position now defaults to *same legal entity*. When the column does not exist
    yet (a database coming from 18), the ORM would create it and fill every existing position
    with that new default, so they would stop autodetecting in the branches where they
    autodetect today. Creating it here first, with *all branches*, keeps what they did before
    the field existed. On a database that already has the column there is nothing to do.
    """
    if openupgrade.column_exists(env.cr, "account_fiscal_position", "shared_to_branches"):
        return
    openupgrade.logged_query(
        env.cr,
        "ALTER TABLE account_fiscal_position ADD COLUMN shared_to_branches varchar",
    )
    openupgrade.logged_query(
        env.cr,
        "UPDATE account_fiscal_position SET shared_to_branches = 'all'",
    )
