# Backend change and debug report (v1.1 -> v2.0)

Source of truth: `fish-journal-backend-plan.md` (sections referenced as §n) plus the decisions already agreed in earlier chats.

## What was built
| Plan | Done |
|---|---|
| §2, §4 Optional opening stock, dynamic varieties | New journal creates **zero** stock rows. Stock rows = confirmed opening (even 0) + fish bought today. Purchase-only fish: effective opening 0. Fish master changes never add stock. Legacy unconfirmed rows kept in DB, never counted. Suggestions are a separate list (`opening_suggestions`), accepted with no typing (`accept_all_suggestions` or items without quantity). Opening rows can be removed. |
| §2, §4.3 Stock guard | Sales can never exceed `opening + purchased - other sales`: single, edit (own sale excluded, target fish checked), cumulative inside a batch, and the reverse direction too (lowering/removing opening or purchases below what hotels already took is refused). Row lock on the journal + post-write assertion, so two simultaneous requests cannot oversell. |
| §3 Batch APIs | `POST /purchases/batch` (one bill, ONE `paid_now`, one payment record, lines carry 0 so nothing is counted twice), `POST /hotel-sales/batch`. One transaction, line-level errors (`errors[].index`), nothing partial. Bill edit/delete, hotel batch get/delete. |
| §5 Normal rates | Default per fish (append-only history, `effective_from`) + day override (one per fish/day, old values in audit log), bulk set per day, history endpoint, carried-over/missing flags. Rates are **frozen into the closing record**, so later changes never alter a closed day. |
| §6, §11 Close preview | Per fish: opening, purchased, available, hotel sold, remaining, walk-in qty, rate, value. Totals, `difference = sales_value - (cash+upi)`, plus `difference_after_expenses`. Informational only. Preview rolls back; final close revalidates. |
| §7 Expenses, savings | Separate tables/endpoints, list/edit/delete with audit. Savings has deposit/withdrawal and balance, not journal-bound. Day `money_summary` keeps cash/UPI, expenses, savings, hotel receipts and supplier payments apart. |
| §8 Lifecycle | Create/read/update/delete audited for purchases, bills, sales, payments, expenses, savings, rates; PUT and PATCH are partial. |
| §9 Idempotency | `Idempotency-Key` on all writes; key row commits in the same transaction as the change; unique constraint decides races; mismatch -> 409; 30-day retention. |
| §10 Older open journal | `409 older_open_journal` with the oldest open day and the full list (deterministic). Back-filling a day older than every open day is allowed. `GET /journals/open`. |
| §12 Errors | One envelope everywhere (`detail`, `code`, `message`, `errors`); no internal exception text leaks (500 returns a generic message, details only in the server log). |
| §13 Migrations | `0002` additive, reversible, verified on SQLite and PostgreSQL 16, with a copy of the real v1 database and a synthetic v1 fixture; model/migration drift test. |

## Extras added because the app is in production
* Notes on records; `reason` on edits/deletes; audit log (`GET /audit-log`); journal event log (opened/closed/reopened + reason). Reopen needs a reason (switch: `REQUIRE_REOPEN_REASON`).
* `GET /bootstrap`, `GET /meta` (feature list), `GET /app-update` (APK update notice).
* **Business-day time zone** (`BUSINESS_TZ`): before, "today" followed the server clock, which is wrong for 5.5 h every night on a UTC server.
* **Permanent login**: 365-day sliding refresh token + 60 s retry grace, so a lost response no longer logs the owner out; expired tokens are purged.
* SQLite WAL + busy timeout, Postgres pool settings, request log with `X-Request-ID`, `/health/ready`, Dockerfile, `.env.example`.

## Behaviour changes the Flutter app must know
1. `POST /journals` can return `409 older_open_journal`.
2. New journals have empty `stock.rows`; `suggested_opening` moved to `opening_suggestions` (the old row fields still exist for fish in stock).
3. Closing no longer asks for every active fish, only for fish in `stock.rows`; "opening not confirmed" problem is gone.
4. Reopen needs `reason`.
5. `closed_at` and all new timestamps end with `Z`.
6. Bill lines: `paid_now` and `due_created` are 0, the bill holds them (`purchases.bills`, totals are correct).
7. Hotel sale / purchase `PUT` is partial now (omitted = keep). Before, an omitted `paid_now` meant 0.

## Decisions I took where the plan was silent (change if you disagree)
* Duplicate fish lines in one batch are allowed (separate lines; stock is cumulative).
* Walk-in rate must be > 0. Default rate may be back-dated; closed days are protected by the frozen rate.
* Missing walk-in rate: value left out, `sales_value_complete=false`, nothing guessed.
* Expenses are by date, never locked by a closed journal; every edit/delete is audited.
* Savings balance may go negative (no opening savings exists in the data); it is only reported.
* Payments above outstanding stay refused (your earlier decision) behind `ALLOW_ADVANCE_PAYMENTS`.

## Verification (this build)
* Full suite: **146 tests pass on SQLite and on PostgreSQL 16** (old 81 tests kept; 10 adapted to the new rules, 65 new).
* Migration 0001 -> 0002 -> 0001 -> 0002 on PostgreSQL; upgrade of a copy of the real database: all rows kept, both journals render, open day 2026-11-25 detected.
* Race tests on a real database: 4 simultaneous identical keyed requests -> exactly 1 record; 3 simultaneous sales for 6 kg of 10 kg -> exactly 1 accepted.
* Ruff clean, `compileall` clean, drift test clean, `openapi.json` regenerated (61 paths).

## Not done / limits
* No production deploy, no data operation, no git push (as the plan says). The `.db` files were NOT included in the zip: keep your live database file where it is.
* Login throttling is per process (fine for one worker; use one uvicorn worker or add Redis for more).
* Not load-tested beyond the race tests; shop-size data only.


## v2.1.0 - Udhar
* Tables `udhar_entry`, `udhar_payment` (migration `0003`, additive). Endpoints in API_CONTRACT section 10.
* Part payments, one-tap settle, undo, audit, idempotency keys. Overpayment refused.
* Added to the money of the day and to reconciliation (`difference_adjusted`), plus dashboard total.
* Tests: 152 pass on SQLite and PostgreSQL 16 (6 new). Upgrade of a copy of the real DB 0002 -> 0003 checked.
* Assumption: udhar is for walk-in/people credit, kept apart from hotel and supplier ledgers. Hotel credit stays in hotel accounts.
