# 10. Product Plan: From Assignment to Real Product

**Status:** Phase 1 is built ([Document 11](11-accounts-and-roles.md)), except for a public test site.
From Phase 2, nearby restaurants, search, filters, photos, opening hours, and pausing orders are
built, and so are sizes and add-ons, delivery fees, GST, and coupons
([Document 03](03-order-and-payment-lifecycle.md), Section 5.7). Preparation times, declining an order,
timeouts (Section 8.8 there), and paging are built as well. Still open are an alert sound for the kitchen
and search in the past orders. The other phases are proposed. Section 2 describes the product before Phase 1.

## 1. Goal

A food delivery product for one city that customers, restaurants, riders, and staff can use every
day without a developer stepping in. "Done" means a stranger can sign up, order, pay, get help, and
get a refund, and each party gets paid the right amount.

Three rules hold throughout:

1. **The assignment contract does not change.** Existing endpoints, test hooks, and the webhook keep
   their exact shape. A contract test suite is written first and runs on every change.
2. **The dispatch core is extended, not rewritten.** Its locking and race tests stay.
3. **Every phase ends in something usable**, tested on macOS and Linux and in a browser.

## 2. What exists

**Solid, keep:** order state machine, idempotent orders, dispatch with no double assignment, outbox,
rider locations in Redis, live tracking with ETA, signed webhooks, grounded AI support, 447 tests.

**Gaps confirmed in the code:**

| Gap | Effect today | Phase |
|---|---|---|
| `POST /api/payments/checkout` works in every environment | On a production site any customer could mark an order paid without paying | 1 |
| No rate limiting; only the settings exist | Password guessing, and anyone can use up the AI quota | 1 |
| No logout, token revocation, or password reset; the web token sits in `localStorage` | A stolen token works until it expires (60 minutes); a forgotten password means a lost account | 1 |
| Email and phone are never verified | Fake accounts | 1 |
| Restaurants and riders go live the moment they register | Anyone can sell food or collect orders | 1 |
| A restaurant cannot decline a `PLACED` order, and nothing times out | A paid order can wait for ever | 2 |
| No distance check when ordering | A customer can order from another city | 2 |
| Delivery fee and tax are always zero | No revenue and no valid bill | 2 |
| Refunds are only logged as needed, never made | The customer's money is not returned | 3 |
| A rider cannot drop an accepted order | A breakdown strands the order | 4 |
| Every list is capped, with no paging or search | Fails once there are many restaurants or orders | 2 |

## 3. Features by user

**M** = needed for a real launch. **L** = later, after launch.

### Customer

| Area | M | L |
|---|---|---|
| Account | Phone or email code sign-in, password reset, sign-in with Google, profile, saved addresses, delete account | Sign-in with Apple |
| Discover | Restaurants that deliver to me, search by dish or restaurant, filters (veg, cuisine, rating, time), open or closed, photos | Recommendations, collections |
| Order | Menu categories, sizes and add-ons, veg marks, cart kept across devices, itemised bill, coupons, tip, delivery instructions, reorder | Scheduled and group orders |
| Pay | UPI and card through a gateway, retry a failed payment, cash on delivery, refund status, invoice | Wallet, membership |
| Track | Live map, rider name and masked contact, delivery code, push notifications | Chat with the rider |
| After | Rate food and rider, report a missing or wrong item with a photo, AI help that hands over to a person | Loyalty points |

### Restaurant

| Area | M | L |
|---|---|---|
| Joining | Application with licence, tax, and bank details; approval by staff | Several outlets per owner |
| Kitchen | Alert sound on a new order, accept with a preparation time, decline with a reason, automatic timeout, pause orders | Printer support |
| Menu | Categories, sizes and add-ons, photos, veg marks, stock on or off, opening hours, holidays | Bulk import |
| Business | Order history, sales report, payouts with commission shown, own offers, replies to reviews | Advertising |
| Staff | Owner, manager, and kitchen logins | |

### Rider

| Area | M | L |
|---|---|---|
| Joining | Documents and vehicle, approval by staff | Training content |
| Work | Shifts, decline an offer, drop an order safely, turn-by-turn directions link, delivery code, "cannot reach customer" flow | Heat map of demand |
| Money | Earnings per order, tips, cash collected and owed, weekly payout | Incentives |
| Safety | SOS button, masked calling | Insurance |

### Staff

| Area | M | L |
|---|---|---|
| Access | Separate operations, support, finance, and super-admin permissions; two-step sign-in; audit log | Single sign-on |
| Operations | Live map, assign by hand, cancel or refund with a reason, approve restaurants and riders, suspend accounts | Demand forecast |
| Support | Ticket queue with full order history, refund limits per agent | Quality scoring |
| Business | Zones, fees, commission, coupons, payouts, reports | Experiments |

## 4. Security and privacy

| Risk | Control |
|---|---|
| Account takeover | One-time codes, rate limits per account and IP, short access tokens with rotating refresh tokens in secure cookies, sign out everywhere, two-step sign-in for staff |
| Seeing someone else's data | One ownership check used by all routes, plus a test that tries every route as every wrong user |
| Payment fraud | Gateway-hosted payment page so card data never reaches us, signed webhooks, mock payment refused in production, daily reconciliation |
| Internal misuse | Least-privilege staff roles, audit log that cannot be edited, reason required for refunds and overrides |
| Malicious uploads | Type and size checks, images re-encoded, private storage with expiring links |
| Web attacks | HTTPS only, content security policy, strict origins, CSRF protection for cookie sessions |
| Personal data | Masked phone numbers, documents and bank details encrypted, exact rider location deleted after delivery, account deletion and export |
| Supply chain and secrets | Secret manager, dependency and secret scanning in CI, key rotation |

## 5. Speed and reliability targets

These are targets to test against, not current results.

| Measure | Target |
|---|---|
| Orders | 50,000 a day, tested at 10 a second |
| Browse and search | 95% under 300 ms |
| Place an order | 95% under 500 ms |
| Ready order to first offer | 95% under 2 seconds |
| Availability | 99.9% a month |
| Lost paid orders after any single process crash | 0 |
| Data loss after a database failure | 5 minutes at most, proven by a restore drill |

How: PostgreSQL remains the source of truth, with cached menus, indexed search in PostgreSQL, paged
lists, images from a CDN, several API processes behind a load balancer, separate queues so
notifications never delay dispatch, and alerts on the targets above. The code stays one application
with clear modules; splitting it into microservices would add failure modes without a need at this size.

## 6. Phases

| Phase | Delivers | Done when |
|---|---|---|
| **1. Secure base** | Contract tests; sessions, codes, password reset; rate limits; staff permissions and audit log; approval of restaurants and riders; file uploads; mock payment locked out of production | Every route is tested against every wrong user, and an unapproved restaurant or rider cannot trade |
| **2. Real ordering** | Categories, sizes, add-ons, photos, opening hours; delivery area; search, filters, paging; addresses; cart; fees, tax, coupons; preparation time, decline, timeout | A customer finds food nearby and gets a correct bill; no order can wait for ever |
| **3. Money** | Gateway in test mode, retries, automatic refunds, cash on delivery, invoices, a double-entry ledger, commission, restaurant and rider payouts | The ledger balances for every order, refund, and tip in a simulated day |
| **4. Delivery quality** | Decline and drop, reassignment, delivery code, road-based ETA, notifications, ratings, issue reports, support tickets, two-order batching, surge-aware assignment | Every failure (rider gone, customer absent, wrong item) has a path that ends properly |
| **5. Apps and polish** | Redesigned customer, restaurant, rider, and staff apps; installable on phones; accessibility; browser tests of every main journey | Each role completes its journeys on a phone without help |
| **6. Launch** | Hosting, staging, monitoring, alerts, backups and restore drill, simulator and load test, security review | Section 5 targets are met on the hosted system |

Screens are built with each phase; phase 5 is for consistency and finish. A staging site goes up at
the end of phase 1, so hosting problems show up early.

## 7. New data, in outline

- **Identity:** sessions, one-time codes, staff permissions, audit log, addresses, documents
- **Catalogue:** categories, option groups and options, opening hours, zones, photos
- **Orders:** carts, chosen options, bill lines, coupons and uses, preparation time
- **Money:** payment attempts, refunds, ledger accounts and entries, payouts, cash balances
- **Service:** shifts, notifications, reviews, issues, tickets and messages

## 8. Decisions

| Decision | Recommendation | Why |
|---|---|---|
| Phone apps | Installable web apps first | One codebase. Limit: a web page cannot reliably send rider location with the screen off, so the rider app is the first to need a native version |
| Payments | Razorpay in test mode | Covers UPI and cards; to be confirmed against its current terms in phase 3 |
| Sign-in codes | Email first, SMS later | SMS costs money per message, and India requires sender registration |
| City | Hyderabad, with zones | One city to start; more cities later only need more zones |
| Search | PostgreSQL | Enough for one city, and nothing extra to run |
| Hosting | One provider with managed PostgreSQL and Redis | Backups and failover handled for us; provider and cost compared before phase 1 ends |

## 9. What code cannot provide

A real launch with real customers also needs a registered business, a payment gateway account with
identity checks, food licence (FSSAI) and GST handling, terms and a privacy policy checked by a
lawyer, and people to run support. Until then the product runs in test mode with no real money.
