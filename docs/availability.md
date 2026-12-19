# Phase 3 · Availability and booking eligibility

[Issue #16](https://github.com/Solarch1022/Airbnb-like-web-applications/issues/16) · [Notion 05](https://app.notion.com/p/3f48a059477280d3b9f6e761666456a8)

## Public check

Open `/listings?city=Perth`, select a published listing and enter a check-in, check-out and guest count. Both INSTANT and REQUEST listings support this check. Checking dates creates no reservation. The [instant booking transaction](instant-booking.md) revalidates the stay and conditionally allocates each occupied night.

```http
GET /public/properties/{property_id}/availability?start_date=2027-01-10&end_date=2027-01-13&guests=2
```

The route uses the Phase 2 UUID lookup and public visibility checks. An inactive organisation, hidden or incomplete property and unknown ID all return 404. Anyone may check a public listing.

- Submit calendar dates as `YYYY-MM-DD`. The stay includes the check-in night and excludes the check-out date. Same-day check-in is allowed. There must be at least one night.
- The optional `guests` parameter defaults to one. Invalid dates, past check-in, non-positive or fractional guest counts, and ranges longer than 366 nights return 422. The 366-night query limit bounds the read and response size. Each listing still has its own shorter maximum stay.
- A valid query returns 200. `available` reflects the calendar. `unavailable_dates` lists only affected nights in the requested interval, without identifying guests, booking IDs or the underlying reasons for closures.
- `eligible` and `reasons` reflect guest capacity and minimum/maximum stay. A free three-night stay for three people at a two-person property returns `available=true` and `eligible=false`.
- The estimate uses the current nightly rate multiplied by calendar nights. Price and currency come from the listing. The page shows the total only when both checks pass. The API also returns the booking mode, effective time zone, nights and guests.

## Calendar and storage

Admins can enter an IANA time zone such as `Australia/Sydney` in `/management`. The property field is `timezone`. Unset values, including older records, use `DEFAULT_PROPERTY_TIMEZONE` (default `Australia/Perth`). Configure an explicit zone for listings outside that region. A time-zone change follows the same booking-history guard as manual blocks and preparation nights. The runtime needs the IANA time zone database for Python's `zoneinfo`.

The `property_nights` table has a string partition key `property_id` and a string sort key `night` formatted as `YYYY-MM-DD`. Set `DYNAMODB_PROPERTY_NIGHTS_TABLE_NAME` to override its name. Local startup creates the table with `AUTO_CREATE_TABLE=true`. Provision it before deploying in production.

Each entry represents one actual occupied night. The query reads a strongly consistent range with an extra `preparation_nights` on both sides. For a one-night gap and a confirmed stay from Jan 10 to Jan 13, Jan 9 and Jan 13 are also unavailable. Jan 14 can be the next check-in. Manual blocks affect just the selected nights. [Pending requests](booking-lifecycle.md) leave dates open until approval. Cancellation releases only the nights owned by that booking.

The [availability sequence](sequence-diagrams.md#availability) shows the read path. The [API reference](api-reference.md#discovery-and-availability) includes a complete sample response.

## Manual verification

Start DynamoDB Local and run the API from the repository root.

```bash
docker compose up -d dynamodb-local
DYNAMODB_ENDPOINT_URL=http://127.0.0.1:8000 \
AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local AUTO_CREATE_TABLE=true \
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8080
```

Use an active listing with a nightly rate of AUD 120.50, a capacity of two, a stay of 1–14 nights and an open date range. Try these checks with future dates.

| Scenario | Expected result |
| --- | --- |
| Two guests, three open nights | Available, estimated total AUD 361.50 |
| Change to three guests | Old quote clears, recheck reports the two-guest limit |
| Stay 15 nights | Calendar assessed independently, maximum stay exceeded |
| Same check-in and check-out | Validation error |
| Check in today at the property | Accepted if all other rules pass |
| Check out on a manually blocked night | The block does not affect the departing stay |
| Include the blocked night in the stay | Unavailable, affected night shown |
| Take the property offline and recheck its open card | Listing unavailable, no old quote |

The integration test seeds occupied nights in an isolated table and checks both preparation boundaries, property isolation and unchanged records. Verify that the integration test runs without a skip.

```bash
DYNAMODB_ENDPOINT_URL=http://127.0.0.1:8000 .venv/bin/python -m pytest -v -rs \
  tests/test_availability.py tests/integration/test_availability_integration.py
```
