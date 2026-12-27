# Design documents

How each part of Tomato Live is designed, and why. For a short overview read
[ARCHITECTURE.md](../ARCHITECTURE.md) first; to run the application, see the [README](../README.md).

| # | Document | About |
|---|---|---|
| 01 | [System architecture](01-system-architecture.md) | Modules, processes, and which store owns which data |
| 02 | [Database design](02-database-design.md) | Tables, indexes, constraints, and transactions |
| 03 | [Order and payment lifecycle](03-order-and-payment-lifecycle.md) | Status changes, cancellation, pricing, webhooks, and refunds |
| 04 | [Dispatch and concurrency](04-dispatch-engine-and-concurrency.md) | Finding riders, offers, expiry, batching, surge, and locks |
| 05 | [Location and tracking](05-location-and-tracking.md) | Rider pings, offline detection, live streams, and ETA |
| 06 | [API contracts](06-api-contracts.md) | Endpoints, errors, limits, and AI support |
| 07 | [Deployment, testing, and operations](07-deployment-testing-and-operations.md) | Settings, tests, and running it |
| 11 | [Accounts and roles](11-accounts-and-roles.md) | Sign-in, approval, sessions, and staff levels |

Comments in the code refer to these documents by number, which is why the numbers have a gap. Where a
document and the code differ, the code decides. The live reference for the API is `/docs` on a running copy.
