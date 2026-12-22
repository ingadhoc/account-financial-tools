##############################################################################
#
#    Copyright (C) 2015  ADHOC SA  (http://www.adhoc.com.ar)
#    All Rights Reserved.
#
#    This program is free software: you can redistribute it and/or modify
#    it under the terms of the GNU Affero General Public License as
#    published by the Free Software Foundation, either version 3 of the
#    License, or (at your option) any later version.
#
#    This program is distributed in the hope that it will be useful,
#    but WITHOUT ANY WARRANTY; without even the implied warranty of
#    MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#    GNU Affero General Public License for more details.
#
#    You should have received a copy of the GNU Affero General Public License
#    along with this program.  If not, see <http://www.gnu.org/licenses/>.
#
##############################################################################
{
    "name": "Account UX",
<<<<<<< 6f944f7fc0dc28554541fc6c06a294b69824477f
    "version": "20.0.1.1.0",
||||||| 66fa5b01f770ab30f13a44f748fc4d2df70d4192
    "version": "19.0.1.34.0",
=======
    "version": "19.0.1.35.0",
>>>>>>> 77684181c81fc9b202cd220f67a3a9d750b7616f
    "category": "Accounting",
    "sequence": 14,
    "summary": "",
    "author": "ADHOC SA",
    "website": "www.adhoc.com.ar",
    "license": "AGPL-3",
    "images": [],
    "depends": [
        "account_background_post",
        "sale",
        "account_debit_note",
    ],
    "data": [
        "security/account_ux_security.xml",
        "security/ir.access.csv",
        "data/mail_template_data.xml",
        "data/ir_config_parameter_data.xml",
        "data/account_automatic_entry_actions.xml",
        "wizards/account_change_currency_views.xml",
        "views/account_account_views.xml",
        "views/account_fiscal_position_views.xml",
        "views/account_journal_views.xml",
        "views/account_move_line_views.xml",
        "views/account_reconcile_views.xml",
        "views/res_partner_views.xml",
        "views/account_partial_reconcile_views.xml",
        "views/account_move_views.xml",
        "views/account_payment_views.xml",
        "views/res_config_settings_views.xml",
        "views/res_currency_views.xml",
        "views/report_payment_receipt_templates.xml",
        "views/account_tax_view.xml",
        "views/res_company_views.xml",
        "reports/account_invoice_report_view.xml",
        "wizards/account_automatic_entry_wizard_views.xml",
    ],
    "demo": [],
    "installable": True,
    # lo hacemos auto install porque este repo no lo podemos agregar en otros
    # por build de travis (ej sipreco) y queremos que para runbot se auto
    # instale
    "auto_install": True,
    "application": False,
    "post_init_hook": "_change_receipt_name",
    "post_load": "monkey_patches",
    "uninstall_hook": "uninstall_hook",
}
