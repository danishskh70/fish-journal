# Fish Journal API contract (v2.1.0)

Base URL `/api/v1`. All examples below are real responses from the test suite scenario.
Machine-readable version: `openapi.json` (regenerate with `ENABLE_DOCS=true`, see README).

## 1. Conventions (read once)

| Topic | Rule |
|---|---|
| Auth | `POST /auth/login` -> `access_token` (15 min) + `refresh_token` (365 days, **sliding**). Send `Authorization: Bearer <access>`. On 401 call `POST /auth/refresh`, store the NEW refresh token. A refresh token sent twice within 60 s (lost response) is answered again, so a flaky network never logs the owner out. Public, no login: `GET /meta`, `GET /app-update`, `GET /health`, `GET /health/ready`. |
| Numbers | JSON numbers (never strings). Quantity max 3 decimals, money max 2 decimals. |
| Dates | `YYYY-MM-DD`. "Today" is the shop's day (`BUSINESS_TZ`, default Asia/Kolkata), not the phone's or server's clock. Timestamps end with `Z` (UTC). |
| Updates | `PUT` and `PATCH` are both **partial**: send only the fields that change. Unknown fields are ignored. |
| Notes | Almost every record has an optional `note` (max 500). Edits/deletes accept `reason` (body) / `?reason=` (delete) and are kept in `GET /audit-log`. |
| Idempotency | Send `Idempotency-Key: <uuid>` on **every write** the app might retry (see section 4). |
| Errors | Always `{"detail", "code", "message", "errors": []}`. Branch on `code`. `errors[]` points at the failing field / batch line (`index`). |

### Error codes
`validation_error` (422, `errors[].field`), `invalid`, `insufficient_stock` (422, `errors[].available`), `batch_invalid` (422, `errors[].index`), `close_invalid` (422, `detail` = list of strings, `errors[].code`), `overpayment`, `payment_mode_required`, `no_rate`, `no_suggestion`, `reason_required`, `inactive`, `bill_line`, `not_found` (404), `journal_closed` (409), `journal_exists` (409, `journal`), **`older_open_journal` (409, `open_journal`, `open_journals`)**, `confirmation_required` (409), `duplicate_name`, `idempotency_key_reused` (409), `idempotency_in_progress`, `invalid_idempotency_key`, `unauthorized` (401), `rate_limited` (429), `database_unavailable` (503, retry), `internal_error` (500).

## 2. App start

`GET /bootstrap` returns in ONE call: `business_date`, active `fish`, `suppliers`, `hotels` (with agreed rates), `normal_rates` (today, with `needs_confirmation`), `open_journals` (oldest first), `today_journal`, `dashboard`, `savings_balance`.
`GET /meta` -> `api_version`, `features[]` (check a feature name instead of guessing versions).
`GET /app-update?current_version=1.3.0` -> `update_available`, `update_required`, `download_url`, `release_notes` (set `LATEST_APP_VERSION` etc. on the server per APK release).

## 3. Daily flow

1. **Start day** `POST /journals {business_date?, note?}`. Creates NO stock rows. If an older day is still open -> `409 older_open_journal` with `open_journal` (oldest) and `open_journals`: send the owner to that day's close flow. Also `GET /journals/open`.
2. **Opening stock is optional.** `GET /journals/{id}/opening-suggestions` (yesterday's closing; only a suggestion). Confirm with `PUT /journals/{id}/opening-stock`:
   `{"items":[{"fish_id":1,"quantity":4}]}` (explicit `0` is valid; omitted fish are NOT zero), `{"items":[{"fish_id":1}]}` (accept the suggestion for that fish), or `{"accept_all_suggestions":true}`. `DELETE /journals/{id}/opening-stock/{fish_id}` removes a row. Skipping = send nothing.
3. **Purchases**: `POST /purchases` (single) or `POST /purchases/batch` (one supplier bill). A purchase introduces its fish into the day (opening 0 if not confirmed).
4. **Hotel sales**: `POST /hotel-sales` or `POST /hotel-sales/batch`. Never above `opening + purchased - other sales` (per fish, cumulative inside a batch).
5. **Payments** `POST /hotel-payments`, `POST /supplier-payments` (cannot exceed outstanding; `ALLOW_ADVANCE_PAYMENTS=true` lifts this).
6. **Expenses / savings** (not journal-bound): `POST /expenses`, `POST /savings`.
7. **Walk-in rates**: `PUT /normal-rates/day/{date}` (all fish at once) at the start of the day. `GET /normal-rates` flags carried-over/missing rates.
8. **Close**: `POST /journals/{id}/close-preview` (read-only) then `POST /journals/{id}/close`. Only fish that are in the day's stock need a remaining quantity; `stocks: []` is valid for an empty day. Close re-validates everything.
9. **Reopen** `POST /journals/{id}/reopen {"confirm":true,"reason":"..."}` (first call without `confirm` returns the warning text).

Stock row fields: `opening_quantity` (effective), `opening_confirmed`, `opening_source` = `confirmed | purchase_only | legacy`, `purchased`, `available`, `hotel_sold`, `remaining`, `normal_customer`, `normal_rate`, `normal_rate_source`, `normal_customer_value`.

## 4. Idempotency

* New random key per user action (UUID, 8-128 chars `A-Za-z0-9._:-`); **reuse the same key when retrying the same action**.
* Same key + same request -> original response again, header `Idempotent-Replay: true`, nothing is created twice. Works after app restarts for 30 days.
* Same key + different request -> `409 idempotency_key_reused`. Failed (4xx) requests do not use up the key.
* No key = no protection (two identical purchases are two purchases).
* Supported on every POST/PUT/PATCH/DELETE. Typical offline queue: generate the key when the user taps Save, store it with the queued request.

## 5. Batches (all-or-nothing)

Purchase bill: ONE `paid_now` for the bill (never per line). Bill lines show `paid_now: 0, due_created: 0` and `bill_id`; the bill holds the payment. Edit lines + payment with `PUT /purchase-bills/{id}` (`items` = full list; `id` = change line, no id = add, missing = remove), delete with `DELETE /purchase-bills/{id}`. A single line can also be changed with `PUT /purchases/{line_id}`.

`POST /api/v1/purchases/batch`

Request
```json
{
  "journal_id": 1,
  "supplier_id": 1,
  "paid_now": 1500,
  "payment_mode": "cash",
  "note": "morning bill",
  "items": [
    {
      "fish_id": 1,
      "quantity": 10,
      "rate": 100
    },
    {
      "fish_id": 2,
      "quantity": 5,
      "rate": 200
    }
  ]
}
```

Response `201`
```json
{
  "id": 1,
  "journal_id": 1,
  "business_date": "2026-11-27",
  "supplier_id": 1,
  "supplier_name": "Supplier A",
  "lines": [
    {
      "id": 1,
      "fish_name": "Rohu",
      "quantity": 10.0,
      "rate": 100.0,
      "amount": 1000.0,
      "paid_now": 0.0,
      "bill_id": 1
    },
    {
      "id": 2,
      "fish_name": "Katla",
      "quantity": 5.0,
      "rate": 200.0,
      "amount": 1000.0,
      "paid_now": 0.0,
      "bill_id": 1
    }
  ],
  "total_quantity": 15.0,
  "amount": 2000.0,
  "paid_now": 1500.0,
  "payment_mode": "cash",
  "due_created": 500.0,
  "note": "morning bill",
  "created_at": "2026-11-27T12:23:13.166606Z"
}
```

Hotel bill (lines share `batch_ref`; `GET/DELETE /hotel-sales/batches/{batch_ref}`):

`POST /api/v1/hotel-sales/batch`

Request
```json
{
  "journal_id": 1,
  "hotel_id": 1,
  "items": [
    {
      "fish_id": 1,
      "quantity": 6
    },
    {
      "fish_id": 2,
      "quantity": 2,
      "rate": 300
    }
  ]
}
```

Response `201`
```json
{
  "batch_ref": "df3f1dfa8000465a91650a5c8eb7f0a4",
  "journal_id": 1,
  "business_date": "2026-11-27",
  "hotel_id": 1,
  "hotel_name": "Hotel A",
  "lines": [
    {
      "id": 1,
      "fish_name": "Rohu",
      "quantity": 6.0,
      "rate": 240.0,
      "rate_overridden": false,
      "amount": 1440.0,
      "batch_ref": "df3f1dfa8000465a91650a5c8eb7f0a4"
    },
    {
      "id": 2,
      "fish_name": "Katla",
      "quantity": 2.0,
      "rate": 300.0,
      "rate_overridden": true,
      "amount": 600.0,
      "batch_ref": "df3f1dfa8000465a91650a5c8eb7f0a4"
    }
  ],
  "total_quantity": 8.0,
  "total_amount": 2040.0
}
```

A failing line rejects the WHOLE batch and names the line:

`POST /api/v1/hotel-sales/batch`

Request
```json
{
  "journal_id": 1,
  "hotel_id": 1,
  "items": [
    {
      "fish_id": 1,
      "quantity": 5
    },
    {
      "fish_id": 2,
      "quantity": 1
    },
    {
      "fish_id": 1,
      "quantity": 5
    }
  ]
}
```

Response `422`
```json
{
  "detail": "Nothing was saved: 1 problem. Not enough Rohu: 3.000 kg available to sell, 5.000 kg requested",
  "code": "batch_invalid",
  "message": "Nothing was saved: 1 problem. Not enough Rohu: 3.000 kg available to sell, 5.000 kg requested",
  "errors": [
    {
      "index": 2,
      "fish_id": 1,
      "field": "quantity",
      "available": 3.0,
      "requested": 5.0,
      "message": "Not enough Rohu: 3.000 kg available to sell, 5.000 kg requested"
    }
  ]
}
```

## 6. Close preview and reconciliation

`reconciliation` is **information only**: never blocks closing, never creates a receivable or changes a ledger.
`difference = sales_value - (cash + upi)` (positive = less money than walk-in sales value). `difference_after_expenses = (sales_value - expenses_total) - (cash + upi)`. `sales_value_complete=false` + `missing_rate_fish` when a fish with walk-in sales has no rate. Rates used are **frozen on close**; later rate edits never change a closed day (reopen + close again re-prices).

`POST /api/v1/journals/1/close-preview`

Request
```json
{
  "stocks": [
    {
      "fish_id": 1,
      "quantity": 2
    },
    {
      "fish_id": 2,
      "quantity": 0
    }
  ],
  "cash_amount": 2500,
  "upi_amount": 300
}
```

Response `200`
```json
{
  "can_close": true,
  "problems": [],
  "problem_details": [],
  "stock": {
    "rows": [
      {
        "fish_name": "Katla",
        "opening_quantity": 0.0,
        "purchased": 5.0,
        "available": 5.0,
        "hotel_sold": 2.0,
        "normal_customer": 3.0,
        "remaining": 0.0,
        "normal_rate": 320.0,
        "normal_rate_source": "day_override",
        "normal_customer_value": 960.0
      },
      {
        "fish_name": "Rohu",
        "opening_quantity": 4.0,
        "purchased": 10.0,
        "available": 14.0,
        "hotel_sold": 6.0,
        "normal_customer": 6.0,
        "remaining": 2.0,
        "normal_rate": 200.0,
        "normal_rate_source": "day_override",
        "normal_customer_value": 1200.0
      }
    ],
    "totals": "..."
  },
  "sales_normal_customer": [
    {
      "fish_id": 2,
      "fish_name": "Katla",
      "quantity": 3.0,
      "rate": 320.0,
      "rate_source": "day_override",
      "value": 960.0
    },
    {
      "fish_id": 1,
      "fish_name": "Rohu",
      "quantity": 6.0,
      "rate": 200.0,
      "rate_source": "day_override",
      "value": 1200.0
    }
  ],
  "money": {
    "cash_amount": 2500.0,
    "upi_amount": 300.0,
    "total": 2800.0
  },
  "reconciliation": {
    "is_informational": true,
    "sign_convention": "difference = sales_value - (cash + upi)",
    "normal_customer_quantity": 9.0,
    "sales_value": 2160.0,
    "sales_value_complete": true,
    "missing_rate_fish": [],
    "cash_plus_upi": 2800.0,
    "difference": -640.0,
    "expenses_total": 150.0,
    "difference_after_expenses": -790.0,
    "note": "Informational difference only. It is not proof of missing money."
  }
}
```

## 7. Money records, rates

`POST /api/v1/expenses`

Request
```json
{
  "amount": 150,
  "category": "ice",
  "note": "2 blocks"
}
```

Response `201`
```json
{
  "id": 1,
  "expense_date": "2026-11-27",
  "amount": 150.0,
  "category": "ice",
  "description": null,
  "payment_mode": null,
  "note": "2 blocks",
  "created_at": "2026-11-27T12:23:13.243612Z",
  "updated_at": "2026-11-27T12:23:13.243622Z"
}
```

`POST /api/v1/savings`

Request
```json
{
  "amount": 500,
  "payment_mode": "cash"
}
```

Response `201`
```json
{
  "id": 1,
  "entry_date": "2026-11-27",
  "entry_type": "deposit",
  "amount": 500.0,
  "payment_mode": "cash",
  "note": null,
  "created_at": "2026-11-27T12:23:13.251782Z",
  "updated_at": "2026-11-27T12:23:13.251790Z"
}
```

`PUT /api/v1/normal-rates/day/2026-11-27`

Request
```json
{
  "rates": [
    {
      "fish_id": 1,
      "rate": 200
    },
    {
      "fish_id": 2,
      "rate": 320
    }
  ]
}
```

Response `200`
```json
{
  "business_date": "2026-11-27",
  "rates": [
    {
      "fish_id": 2,
      "fish_name": "Katla",
      "rate": 320.0,
      "source": "day_override",
      "effective_from": "2026-11-27",
      "is_carried_over": false
    },
    {
      "fish_id": 1,
      "fish_name": "Rohu",
      "rate": 200.0,
      "source": "day_override",
      "effective_from": "2026-11-27",
      "is_carried_over": false
    }
  ],
  "needs_confirmation": []
}
```

Other rate calls: `GET /normal-rates?business_date=`, `PUT /normal-rates/{fish_id}` (`rate`, `effective_from`, `note`: new default, append-only history), `PUT|DELETE /normal-rates/{fish_id}/day/{date}`, `GET /normal-rates/{fish_id}/history`.
Savings: `entry_type` = `deposit` (default) or `withdrawal`; `GET /savings?from_date&to_date` returns totals and `balance`.

## 8. Conflicts you must handle

`POST /api/v1/journals`

Request
```json
{
  "business_date": "2026-11-28"
}
```

Response `409`
```json
{
  "detail": "The journal for 2026-11-27 is still open. Close it before starting 2026-11-28.",
  "code": "older_open_journal",
  "message": "The journal for 2026-11-27 is still open. Close it before starting 2026-11-28.",
  "errors": [],
  "open_journal": {
    "id": 1,
    "business_date": "2026-11-27"
  },
  "open_journals": [
    {
      "id": 1,
      "business_date": "2026-11-27"
    }
  ]
}
```

`POST /api/v1/journals/1/reopen`

Request
```json
{
  "confirm": true
}
```

Response `409`
```json
{
  "detail": "Journal is already open",
  "code": "journal_open",
  "message": "Journal is already open",
  "errors": []
}
```

## 9. Other lists / filters

`GET /purchases|/hotel-sales?journal_id&supplier_id|hotel_id&from_date&to_date`, `GET /history?from_date&to_date&limit&offset`, `GET /journals/by-date/{date}`, `GET /audit-log?entity&entity_id&limit`, ledgers under `/accounts/...` (entries carry `bill_id`, `batch_ref`, `note`).
Journal detail adds: `opening_suggestions`, `money_summary` (cash/upi, expenses, savings, hotel/supplier payments of the day, reconciliation when closed), `expenses`, `savings`, `purchases.bills`, `events` (opened/closed/reopened + reasons).


## 10. Udhar (credit given to a person)

Not tied to a journal. Shows in the money of the day it was given (`entry_date`). Clear it when the person pays.

| Call | Use |
|---|---|
| `POST /udhar` `{person_name, amount, entry_date?, phone?, note?}` | give credit |
| `GET /udhar?status=open\|cleared\|all&person=&from_date=&to_date=` | list + `total_given/total_paid/total_outstanding` |
| `GET /udhar/people?only_open=true` | who owes, biggest first (names grouped without case) - autocomplete + home screen |
| `POST /udhar/{id}/payments` `{amount, payment_mode, payment_date?, note?}` | part payment (cannot exceed what is left) |
| `POST /udhar/{id}/settle` `{payment_mode, payment_date?}` | **one tap clear**: pays everything left, `status` becomes `cleared` |
| `PUT/PATCH /udhar/{id}`, `DELETE /udhar/{id}?reason=` | fix / remove (amount cannot go below what is already paid) |
| `PUT /udhar-payments/{id}`, `DELETE /udhar-payments/{id}?reason=` | fix / undo a repayment (udhar opens again) |

`UdharOut`: `amount, paid, outstanding, status (open|cleared), cleared_on, payments[]`.

In **journal detail**: `udhar {given[], received[], given_total, received_total, outstanding_total}` and `money_summary.udhar_given_total / udhar_received_total`.
In **close preview / closed day** `reconciliation` adds `udhar_given_total`, `udhar_received_total` and
`difference_adjusted = (sales_value - expenses - udhar_given + udhar_received) - (cash + upi)`.
Meaning: credit given today is sold but not received; udhar paid back today is cash that is not today's sale. `difference_adjusted` 0 = money matches. Still information only, never blocks closing.
`GET /dashboard` adds `udhar_outstanding_total`.
