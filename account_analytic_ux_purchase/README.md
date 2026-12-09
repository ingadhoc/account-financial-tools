# Account Analytic UX - Purchase

Bridge between **Account Analytic UX** and **Project Purchase**. It keeps the cost of what enters the warehouse out of the project, so it is counted once, when the material is delivered to the site.

## Features

On a project with segmented analytics:

- A purchase line of goods that enter the warehouse, and the vendor bill that copies its distribution, carry **no** analytic account.
- A landed cost (freight, for example) carries no analytic account either: it is added to the cost of the goods and reaches the site with the delivery. This rule needs *Landed Costs* (`stock_landed_costs`) installed; the module does not require it.
- Dropshipped goods and services keep the project analytic account.

## Technical Details

### Models

- `purchase.order.line`: `_compute_analytic_distribution` drops the project accounts on exempt lines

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
