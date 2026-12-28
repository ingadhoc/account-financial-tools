# Account Analytic UX - Sale

Bridge between **Account Analytic UX** and **Sale Project**. It keeps the Hours and Materials accounts of a segmented project out of what the sale side creates.

## Features

On a project with segmented analytics:

- A project created from a sale order line gets its **own** Hours and Materials accounts, instead of the ones of the order's project.
- A landed cost billed from the project carries **no** analytic account: it reaches the site inside the delivery of the goods.
- Sale orders and customer invoices keep only the project analytic account.

## Technical Details

### Models

- `sale.order.line`: `_timesheet_create_project_account_vals` no longer copies the segmented plan columns
- `account.move.line`: `_compute_analytic_distribution` drops the project accounts on landed cost lines

## Bug Tracker

Bugs are tracked on [GitHub Issues](https://github.com/ingadhoc/account-financial-tools/issues). In case of trouble, please check there if your issue has already been reported.

## Credits

### Authors

* ADHOC SA

### Contributors

* ADHOC SA <info@adhoc.com.ar>

### Maintainers

This module is maintained by ADHOC SA.

## License

This program is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version.
