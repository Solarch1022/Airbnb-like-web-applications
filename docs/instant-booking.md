# Phase 3 · Instant booking

[Issue #16](https://github.com/Solarch1022/Airbnb-like-web-applications/issues/16) · [Notion 06](https://app.notion.com/p/3f48a059477280c9947de9e999d4bd81) · [Related Notion card](https://app.notion.com/p/3f48a059477280e3bd31db554ad63573)

## Guest flow

Open `/listings?city=Perth` and use [Check availability](availability.md). Anyone can check public listings. **Book now** appears for an available, eligible INSTANT stay. Sign in, review the guest account, dates, guest count and price, then choose **Confirm booking**. Signing in alone creates no reservation.

An active member of the host organisation or a guest outside it can book. Active admins of that organisation cannot book its own listings. Admins of other organisations can book. For REQUEST listings, use the [booking request and approval API](booking-lifecycle.md).

The page keeps the access token in memory. Copy the confirmation ID before changing dates, rechecking or leaving the page. A successful booking occupies real calendar nights in the selected database. The [booking lifecycle API](booking-lifecycle.md) supports history, approvals and cancellations. There is no payment integration.

## Create a booking

```http
POST /properties/{property_id}/bookings
Authorization: Bearer <access_token>
Idempotency-Key: 1c348e6c-db69-4a9a-ab00-67d380555fc0
Content-Type: application/json

{
  "check_in": "2027-01-10",
  "check_out": "2027-01-13",
  "guests": 2,
  "expected_total_price": "361.50",
  "expected_currency": "AUD"
}
```

Use future dates or check in today in the property's time zone. The server applies the same calendar and guest rules as the public check. A stay lasts 1–90 nights within the property's limits. The server obtains the guest from the authenticated session, the organisation from the property, and the total from the current rate. Send both expected price fields to protect a reviewed quote. Omitting both accepts the current server price.

Use a fresh key of 1–128 characters from `A-Z a-z 0-9 . _ : -` for each new booking intent. A successful request stores a receipt under a hash of the guest ID and key. The fingerprint covers the property and normalised request body, including any expected price. The receipt survives later changes to the listing.

| HTTP | Meaning and action |
| --- | --- |
| 201 | Created a CONFIRMED booking. Save the booking ID, dates and price. |
| 200 | Same guest, key and details. The original confirmation is returned. |
| 401 / 403 | Sign in again for 401. For 403 the account cannot book this property. |
| 404 | Listing missing, hidden, incomplete or in an inactive organisation. |
| 409 | Dates unavailable, mode or price changed, or successful key reused with different details. Recheck before starting a different booking. |
| 422 | Check the request, key, dates, guest count and length of stay. |
| 503 | Wait for `Retry-After` and resend the same body and key as the same guest. |

If the connection fails after submission, use **Retry booking** in the same dialog. The page reuses the original key and body so the server can return an existing confirmation.

## Atomic write

Local startup with `AUTO_CREATE_TABLE=true` creates two tables with string partition keys. Provision them separately for production.

| Setting | Default table | Partition key |
| --- | --- | --- |
| `DYNAMODB_BOOKINGS_TABLE_NAME` | `bookings` | `booking_id` |
| `DYNAMODB_BOOKING_REQUESTS_TABLE_NAME` | `booking_requests` | `request_id` |

The service reads the listing version and checks the calendar, including preparation nights on both sides. One DynamoDB transaction then checks the account, organisation and role, verifies ACTIVE status, INSTANT mode and the property version, advances that version and sets `has_booking_history`. It inserts the booking snapshot, replay receipt and one conditional `property_nights` row for each night in `[check_in, check_out)`. A 90-night stay uses 96 actions. A failed condition leaves no partial reservation.

Preparation gaps are derived from occupied nights. Both allocation and release advance the same property version atomically. That way a concurrent stay on an adjacent date forces a fresh check. The service retries contention up to four attempts. The saved booking retains its original guest, organisation, mode, dates, price, time zone and stay rules. Public checks reveal only which requested nights are unavailable.

The [A56 sequence](sequence-diagrams.md#instant-booking) shows competing writes. Follow [A64–A71](sequence-diagrams.md#cancellation-and-rebooking) to check cancellation retries after rebooking.

## Manual checks

Start the [local API and DynamoDB](availability.md#manual-verification). Use an open INSTANT listing at AUD 120.50 per night, two guests and zero preparation nights.

1. Confirm as an admin of the host organisation. Expect a permission message. Check the dates again to see that they are still open.
2. In two tabs, use an ordinary member and an outside guest. Check the same three nights in both tabs before confirming. Both should show AUD 361.50.
3. Confirm in one tab and save the booking ID. Confirm the older quote in the other tab. Expect a conflict. Recheck to see all three nights unavailable. A new stay starting on checkout day remains possible.
4. Reload the management view. The property version has advanced and calendar edits are restricted by the booking history guard. Check a REQUEST listing to verify it still offers date checks without **Book now**.

Run the focused tests with DynamoDB Local running. Verify the integration suite runs without skips. It uses isolated tables to test competing writes, retries, rollback, permissions and preparation gaps.

```bash
DYNAMODB_ENDPOINT_URL=http://127.0.0.1:8000 \
AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local AUTO_CREATE_TABLE=false \
.venv/bin/python -m pytest -v -rs tests/test_booking.py tests/integration/test_booking_integration.py
```
