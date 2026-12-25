# Tomato Live — Design Documentation

**Documentation set:** v1.2 reviewed design and implementation baseline  
**Project:** Tomato Live — order dispatch and live tracking backend  
**Scope:** Single-city backend implementation for the supplied engineering assignment

This folder contains the primary design documents, the cross-document consistency review, and the implementation plan. Read them in numeric order. Documents 01–07 define the system; Document 08 reconciles shared decisions and records assumptions; Document 09 freezes the v1 implementation baseline and defines the dependency-aware backlog.

## Document index

| # | File | Purpose |
|---|---|---|
| 01 | [01-system-architecture.md](01-system-architecture.md) | System architecture, module boundaries, runtime processes, and data ownership |
| 02 | [02-database-design.md](02-database-design.md) | PostgreSQL schema, ER relationships, indexes, constraints, migrations, and transaction rules |
| 03 | [03-order-and-payment-lifecycle.md](03-order-and-payment-lifecycle.md) | Order/payment state machines, transition authorization, cancellation, and webhook handling |
| 04 | [04-dispatch-engine-and-concurrency.md](04-dispatch-engine-and-concurrency.md) | Rider selection, dispatch sessions, offers, expiry, assignment, and concurrency protection |
| 05 | [05-location-and-tracking.md](05-location-and-tracking.md) | GPS ingestion, Redis GEO, offline detection, SSE, and ETA |
| 06 | [06-api-contracts.md](06-api-contracts.md) | HTTP/SSE endpoint contracts, authentication, request/response schemas, and errors |
| 07 | [07-deployment-testing-and-operations.md](07-deployment-testing-and-operations.md) | Docker deployment, configuration, migrations, CI, simulator, observability, and runbooks |
| 08 | [08-architecture-consistency-review.md](08-architecture-consistency-review.md) | Cross-document decisions, reconciled inconsistencies, and open assumptions |
| 09 | [09-implementation-plan-and-backlog.md](09-implementation-plan-and-backlog.md) | Design freeze, implementation phases, 49 tasks, dependencies, acceptance criteria, test gates, and definition of done |
| 10 | [10-product-plan.md](10-product-plan.md) | Proposed plan for growing the assignment into a full product: gaps, features by role, security, targets, and phases |
| 11 | [11-accounts-and-roles.md](11-accounts-and-roles.md) | Separate sign-in, approval, sessions, staff levels, and limits for customers, restaurants, riders, and staff |

## Design status

Documents 01–08 describe a **reviewed design baseline**, not a completed implementation. The consistency review has reconciled the shared Redis key names, environment-variable names/defaults, PostgreSQL lock order, rider freshness checks, offer-creation capacity screening, expiry recovery, migration sequence, and document layout.

The remaining assumptions are explicitly recorded in Document 08 and carried into Document 09, including webhook amount units, timestamp tolerance, cancellation policy, dispatch radius, ETA approximation, notification provider, AI provider, admin overrides, evaluation limits, and browser SSE authentication.

## Implementation rule

When implementation reveals that a design decision must change, update the owning document and any dependent documents in the same change. Keep the fixed evaluation paths, payload fields, and webhook-signing contract exactly as specified in the original problem statement.

## Implementation status

Document 09 is a plan, not implementation evidence. Tasks are complete only when the code, tests, and acceptance evidence described by the task exist. Phases A to E (foundation, identity, orders, payments, background events, rider locations, dispatch, the customer stream with ETA, and AI support), the web apps, and the accounts of Document 11 are implemented; [Document 09, Section 6](09-implementation-plan-and-backlog.md) records the evidence. See the repository [README](../README.md) for how to run it.
