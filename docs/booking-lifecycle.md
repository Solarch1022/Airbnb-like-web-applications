# Phase 4 · Booking requests, decisions and cancellations

[Issue #17](https://github.com/Solarch1022/Airbnb-like-web-applications/issues/17) · [07 REQUEST approval](https://app.notion.com/p/3f48a059477280d59b2dc91bc420572f) · [08 Cancellation](https://app.notion.com/p/3f48a059477280338df0d65530d0568d)

## Decisions

A pending request **does not reserve dates**. A guest can submit an application for an eligible, open REQUEST stay. Multiple applications may overlap. The host admin confirms one only if the dates are still available. A failed approval leaves the request pending. The admin can retry after a conflict clears or reject the request.

There is no expiry job or payment flow. Approval is allowed on the check-in date but never later, using the property time zone. A pending request can still be withdrawn or rejected after check-in. For a confirmed booking, cancellation ends at **00:00 on check-in day** in the booking's saved time zone. This applies to guests and admins, including same-day bookings and both modes.

```mermaid
stateDiagram-v2
    [*] --> PENDING: REQUEST submission
    [*] --> CONFIRMED: INSTANT booking
    PENDING --> CONFIRMED: Host admin approves and allocates nights
    PENDING --> REJECTED: Host admin rejects
    PENDING --> CANCELLED: Withdraw
    CONFIRMED --> CANCELLED: Cancel and release before check-in day
```

## API and permission matrix

Use the JWT access token from `POST /auth/refresh` as a Bearer token. The server resolves the guest, host and booking from the login and stored records. Public availability remains anonymous.

| Operation | Who can perform it | Success |
| --- | --- | --- |
| `POST /properties/{property_id}/booking-requests` | Active guest, including ordinary members, excluding admins of the host | 201 PENDING |
| `POST /properties/{property_id}/bookings` | Same guest rules, INSTANT only | 201 CONFIRMED |
| `GET /me/bookings` | Current guest | 200 guest's bookings |
| `GET /organisations/{organisation_id}/bookings?status=PENDING` | Active admin of this active organisation | 200 approval queue |
| `GET /bookings/{booking_id}` | Booking guest or host admin | 200 current snapshot |
| `POST /bookings/{booking_id}/approve` | Host admin, excluding the requester | 200 CONFIRMED |
| `POST /bookings/{booking_id}/reject` | Host admin, excluding the requester | 200 REJECTED |
| `POST /bookings/{booking_id}/cancel` | Booking guest or host admin | 200 CANCELLED |

Both submissions use the [same body and Idempotency-Key rules](instant-booking.md#create-a-booking). A retry with the same guest, mode, key and details returns the **original receipt** with HTTP 200. A key reused for different details or another mode returns 409. To see current status after an action, use GET by booking ID.

Approval and rejection accept an omitted body or `{}`. Extra fields return 422. For cancellation, send the last status seen by the caller, for example `{"expected_status":"PENDING"}` to withdraw or `{"expected_status":"CONFIRMED"}` to cancel a stay. This optional guard prevents an old withdrawal from cancelling a request already approved by the time it reaches the API. Omitting it acts on the current state. A retry of an already completed transition returns 200 while the booking is in the requested target state. A conflicting transition returns 409. Repeated cancellation never releases nights again.

Both lists support `status`, `limit` (1–100, default 20) and `cursor`. They return `items` and `next_cursor` in newest-first order. Reuse the cursor only for the same guest or host scope and status filter. Continue until `next_cursor` is null, even if a filtered page is empty. New bookings may briefly lag in the index. Detail reads are strongly consistent. Guest and admin IDs are excluded from receipts.

| Status | Meaning |
| --- | --- |
| 401 | Missing or invalid login |
| 403 / 404 | Insufficient permission, hidden or missing resource. Unrelated callers cannot discover a booking by ID. |
| 409 | Conflicting dates, stale state, elapsed deadline, invalid transition, changed eligibility, quote or mode conflict, or allocation ownership mismatch |
| 422 | Invalid body, key, pagination parameters or invalid stay at submission |
| 503 | Transient failure or exhausted conflict retries. Respect Retry-After, retain the same submission key, and check current state before retrying actions. |

## Persistence

The existing `bookings` table stores both modes. The existing `booking_requests` table stores idempotency receipts. With development auto-creation enabled, startup adds two KEYS_ONLY global secondary indexes to new and existing bookings tables. In production, provision `guest-created-at-index` on `guest_id` and `organisation-created-at-index` on `organisation_id`, both sorted by `created_at`. All three attributes are strings. Each index query is restricted to the authorised identity or organisation, followed by reads of the current rows.

Submission checks the property version and mode. Pending requests leave the calendar and allocation history unchanged. Approval retains the original price, currency and request mode, including after a mode or rate change. It rechecks listing visibility, capacity, stay length, dates and preparation rules. A change of time zone requires a new request. The transaction checks permissions, the PENDING record and property version, conditionally inserts the nights and marks the booking CONFIRMED. A 90-night approval uses 97 actions.

Cancellation of a confirmed stay advances the property version, updates the booking and deletes each occupied night only if its `booking_id` still matches. One failed condition rolls back the entire transaction. The booking history guard stays set. Rejection and withdrawal of pending requests do not touch nights. The calendar continues to respect manual blocks and preparation rules.

See the [REQUEST sequence](sequence-diagrams.md#request-approval) and [cancellation sequence](sequence-diagrams.md#cancellation-and-rebooking) for the corresponding Postman steps.

## Local acceptance

1. [Start DynamoDB Local and the API](availability.md#manual-verification). Open [Swagger UI](http://127.0.0.1:8080/docs). Use separate guest and host accounts with an active REQUEST listing and future dates.
2. Submit two overlapping requests with different keys. Confirm both are PENDING and neither blocks the calendar. Check the admin queue. Try self-approval and access from another organisation.
3. Approve A and retry it. Approving B must fail with 409. GET B still shows PENDING. Reject B.
4. Cancel A before check-in. Verify that the dates reopen. Rebook those dates, retry the original cancellation and check that the replacement booking still holds the dates.
5. Withdraw another pending request. Repeat cancellation for an INSTANT booking. Check the local midnight boundary and race behaviour in isolated tests.

```bash
DYNAMODB_ENDPOINT_URL=http://127.0.0.1:8000 \
AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local AUTO_CREATE_TABLE=false \
.venv/bin/python -m pytest -v -rs tests/test_booking_lifecycle.py \
  tests/integration/test_booking_lifecycle.py tests/integration/test_booking_index.py
```
