# 11. Accounts and Roles

Four kinds of user, each with its own way in, its own steps before it can work, and its own functions. The assignment's
endpoints and test hooks do not change.

## 1. Four separate front doors

An account belongs to one door. The same email can be used at several, as separate accounts, because
a rider also orders dinner. A session from one door never works at another.

| | Customer | Restaurant | Rider | Staff |
|---|---|---|---|---|
| Page | `/login` | `/restaurant` | `/rider` | `/ops` |
| Who can join | Anyone | Anyone may apply | Anyone may apply | Invited by a super admin |
| Sign in with | Google, or a code sent by email | Google, or email and password | Google, or email and password | Password, then an authenticator app |
| Before working | Nothing | Confirm email, send business details, be approved | Confirm email, send vehicle details, be approved | Set a password and link the app |
| Devices | Any number | Any number | One; signing in on a new phone signs out the old | Any number |
| Session length without use | 30 days | 30 days | 30 days | 12 hours |

## 2. What each role can do

| Role | Functions |
|---|---|
| Customer | Profile, saved addresses, order, pay, track, support, see and sign out devices |
| Restaurant | Apply, fix and resend a rejected application, prepare the menu while waiting, take orders once approved |
| Rider | Apply, fix and resend, go online and take offers once approved |
| Staff: support | See operations, look up accounts and applications |
| Staff: operations | Also approve, reject, suspend, block customers, override an order, manage coupons, retry refunds |
| Staff: super admin | Also invite staff, change their access, reset their second step, read the audit log |

## 3. Onboarding states

```text
                 +----------- resubmit ------------+
                 v                                 |
(no profile) -> PENDING -- approve --> APPROVED    |
                 |                      |   ^      |
                 +-- reject --> REJECTED-+   |------+
                                        |   |
                                 suspend|   |reinstate
                                        v   |
                                     SUSPENDED
```

A restaurant's `is_active` and a rider's `is_enabled` already decide whether they can trade, and
dispatch, ordering, and pings already check them. A database constraint allows them to be true only
when the status is `APPROVED`, so no code path can let an unapproved business trade. Test-hook
actors are created approved.

## 4. Sessions

- **Access token:** a JWT for 15 minutes, held only in the page's memory. It names its session, and
  every request checks that the session is still open, so signing out works at once. Location pings
  check at most every 30 seconds.
- **Refresh token:** random, stored as a hash, sent in an `HttpOnly`, `SameSite=Strict`, `Secure`
  cookie (not `Secure` on localhost) with one cookie per door. It changes at every use. Using an old
  one closes the session, because two holders means one is a thief. The previous token is tolerated
  for 30 seconds, for two tabs refreshing together.
- **Closed when:** the user signs out, the password is reset or changed (a change keeps the current
  device), the account is blocked, a staff member's access or second step is changed, an old refresh
  token is used, or a rider signs in elsewhere.

## 5. Codes, passwords, and the second step

- Codes have 6 digits, live 10 minutes, allow 5 tries, and work once. Only a keyed hash is stored.
- Each request for a code returns a `request_id`, which must come back with the code. A stranger who
  registers someone's email therefore cannot have their own password confirmed by the owner's code.
- No partner account exists until its email is confirmed.
- Registering, resetting, and signing in give the same answer whether or not the account exists.
- Passwords are at least 10 characters, hashed with Argon2id.
- The staff second step is a standard 30-second authenticator code. Its secret is encrypted in the
  database, and a code cannot be used twice.

## 5a. Sign-in with Google

OpenID Connect, authorization code flow with PKCE. The server talks to Google; the browser never
holds a Google token. The button shows only when `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET` are set.

- **One attempt, one browser:** `state`, `nonce`, and the PKCE secret live in an encrypted cookie for
  10 minutes and are used once.
- **Checked in the signed reply:** signature, issuer, audience, expiry, and `nonce`.
- **Which account:** the one with Google's permanent ID; else the one with the same email at that
  door; else a new one. It is not joined by email if another Google account is already linked.
- **Which emails:** only those Google itself runs (Gmail, or a business on Google Workspace). For any
  other, Google knows only that the person could once read that mailbox, so they use the email way.
- **Staff cannot use it.** They always need the password and the authenticator app.
- **Names:** Google's name is used when the account has none. Customers without a name are asked for
  one before their first order. Restaurants and riders cannot apply without a name and a phone number.

## 6. Limits

| Limit | Value |
|---|---|
| Sign-in requests from one address | 30 a minute |
| Codes for one email at one door | 5 an hour, 20 a day |
| Wrong passwords for one account | 10 in 15 minutes, then wait |
| Everything else | Document 06, Section 21.1 |

If Redis is down, ordinary requests are allowed, but sign-in is refused, because guesses could not
be counted. Tokens from the evaluation hook get ten times the general and location limits.

## 7. Data

| Table | Change |
|---|---|
| `users` | Google ID (one account per door), name, staff role, encrypted second-step secret; email unique per role; phone no longer unique |
| `restaurants`, `riders` | Approval status, licence and tax or vehicle details, reviewer, note |
| `auth_sessions` | New: hashed refresh token, device, last use, expiry, revocation |
| `auth_codes` | New: hashed code, purpose, tries, details waiting for confirmation |
| `customer_addresses` | New |
| `audit_log` | New: staff actions; the database refuses updates and deletes |

Existing restaurants and riders become `APPROVED`, and existing admins become super admins.

## 8. Endpoints

| Path under `/api` | For |
|---|---|
| `POST /auth/customer/code`, `/auth/customer/verify` | Customer sign-in and sign-up |
| `POST /auth/{restaurant,rider}/register`, `/confirm`, `/login` | Partner accounts |
| `POST /auth/{restaurant,rider,staff}/forgot-password`, `/reset-password` | Passwords |
| `POST /auth/staff/login`, `/auth/staff/two-step` | Staff sign-in |
| `POST /auth/refresh`, `/auth/logout` | Sessions |
| `GET /auth/options`, `/auth/google/start`, `/auth/google/callback` | Sign-in with Google |
| `GET`, `PATCH /auth/me`; `POST /auth/change-password` | Own account |
| `GET /auth/sessions`; `DELETE /auth/sessions/{id}`; `POST /auth/sessions/close-others` | Devices |
| `GET`, `POST /customer/addresses`; `PUT`, `DELETE /customer/addresses/{id}` | Addresses |
| `GET`, `PUT /restaurant/application`, `/rider/application` | Onboarding |
| `GET /staff/applications`; `POST /staff/applications/{kind}/{id}` | Approvals |
| `GET /staff/customers`; `POST /staff/customers/{id}/block`, `/unblock` | Customers |
| `GET`, `POST /staff/team`; `PATCH /staff/team/{id}`; `POST /staff/team/{id}/reset-two-step` | Staff |
| `GET /staff/audit` | Audit log |

`POST /api/auth/register` and `/api/auth/login` are replaced. They were never part of the
assignment's contract.

## 9. Other protections

- With `APP_ENV=production` the Pay button's endpoint exists only when Razorpay is set up, so no order
  is approved without a payment.
- Every page gets a content security policy and the usual protective headers.
- The general rate limits of Document 06 are enforced.

## 10. Email

`EMAIL_PROVIDER=smtp` sends through any SMTP service. Compose includes Mailpit, a local inbox at
<http://localhost:8025> that shows every email and delivers none. `EMAIL_PROVIDER=log` writes them
to the log, for development without Compose. Production requires SMTP with TLS.

## 11. What the tests cover

1. Each door's whole journey, and each door's session refused at the other three.
2. Every route called by every wrong role and with no token, generated from the route list, so a
   new route cannot be forgotten.
3. Codes: wrong, expired, reused, guessed, and confirmed with someone else's request.
4. Sessions: rotation, theft, sign-out, password reset, two tabs at once.
5. Unapproved, rejected, and suspended partners cannot trade, also by direct database writes.
6. Each staff level refused what is above it.

## 12. Not built

Document photos, SMS codes, bank details and payouts,
staff logins inside one restaurant, and deleting an account. Licence numbers are
collected but checked by a person, not against a government register.
