# Booking API reference

[Local setup](../README.md#local-setup) · [Sequence diagrams](sequence-diagrams.md) · [Permission matrix](permission-matrix.md) · [Postman guide](phase5-postman.md)

Use `http://127.0.0.1:8080` as the local base URL. Send JSON bodies with
`Content-Type: application/json`. Replace path placeholders with IDs from earlier
responses. The [live schema](http://127.0.0.1:8080/openapi.json) describes field types.
[Swagger UI](http://127.0.0.1:8080/docs) lets you try requests against the running database.
The tables below cover all 36 operations. The 24 organisation, property, listing and
booking operations have [role-by-role expectations](permission-matrix.md#business-operations).

| To follow a particular flow | API | Postman checkpoints |
| --- | --- | --- |
| Register or sign in | [Authentication](#authentication) | B01, C01–C06, A02–A16 |
| Set up a host | [Organisations](#organisations) · [Properties](#properties) | C07–C10, A17–A47 |
| Inspect a listing | [Discovery and availability](#discovery-and-availability) | A48–A51, C11–C13 |
| Reserve, decide or cancel | [Bookings](#bookings) · [Recovery](#errors-and-recovery) | A52–A96 |
| Confirm cleanup | [Properties](#properties) · [Public reads](#discovery-and-availability) | A97–A103 |

## Authentication

The first five calls take a JSON body and require no Bearer header. Authenticated
operations use `Authorization: Bearer <access_token>`. Each actor needs their own session.
Exchange a refresh token at `/auth/refresh` to obtain the access token for this header.
A registration token is valid for a single signup completion.

| Operation | Body or header | Result |
| --- | --- | --- |
| `POST /auth/signup` | `email`. Optional `first_name` and `last_name` are accepted. Set the actual names at completion. | 200 with a generic message. Existing accounts and a resend cooldown can suppress delivery. |
| `POST /auth/verify` | `email`, `code` as a six-digit string | 200. Continue only if `registration_token` is present and non-null. A wrong or expired code can also return 200. Malformed input returns 422. |
| `POST /auth/complete-signup` | `registration_token`, `password`, `first_name`, `last_name` | 200 with `message` and `refresh_token`. An invalid, expired or reused token returns 401. |
| `POST /auth/login` | `email`, `password` | 200 with a new session's `refresh_token`. Invalid credentials return 400. |
| `POST /auth/refresh` | `refresh_token` | 200 with `access_token`. Invalid credentials, an inactive account or an invalid session return 401. |
| `GET /auth/me` | Bearer access token | 200 with `account_id` and `session_id`. Invalid or missing access returns 401. |

For B01 use a new address such as `phase5.signup.001@example.com` and copy the code
from the API terminal. Preserve leading zeros. The code lasts 10 minutes, resends
have a 60-second cooldown and a third incorrect attempt locks the verification.
The verification session lasts 60 minutes. The default lifetimes are 10 minutes
for registration, 30 days for refresh and 15 minutes for access. See
[OTP policy](../app/services/otp_service.py) and [token settings](../app/core/config.py).

C02 creates an active account and session. C03 deliberately reuses the same
registration token and expects 401. C04 signs in again to exercise login. An API
client can exchange C02's refresh token directly. Protected routes recheck the token,
linked session and active account. A valid token alone cannot grant a host role.

## Organisations

All operations below require a signed-in active account. An organisation context
contains `organisation` and the caller's `membership`. Read the ID from
`organisation.organisation_id`. Roles apply only to that organisation.

| Operation | Access and input | Result |
| --- | --- | --- |
| `GET /me/organisations` | Current user | 200 array of active contexts. An outside guest can receive `[]`. |
| `POST /organisations` | Current user, `Idempotency-Key` and `{"name":"Perth Stays"}` | 201 with the new context. Creator becomes admin. |
| `GET /organisations/{organisation_id}` | Member or admin | 200 context |
| `GET /organisations/{organisation_id}/admin` | Admin | 200 context |

A missing or inactive organisation or membership returns 403 on scoped routes.
Names can repeat. Clients cannot set their own roles. The [local setup script](../scripts/phase5_local.py)
adds Guest A to organisation A for testing. The public API has no invitation route.
See [onboarding and recovery](organisation-onboarding.md).

## Properties

The host's members can read private data. Only its admins may write. Use the
organisation path for lists and creation. For individual routes, the server resolves
the host using the stored property ID. A non-member gets 404 and a member attempting
an admin action gets 403.

| Operation | Input | Result |
| --- | --- | --- |
| `POST /organisations/{organisation_id}/properties` | `Idempotency-Key` and at least `title` | 201 with the original `DRAFT` record, `property_id` and `version` |
| `GET /organisations/{organisation_id}/properties` | Optional `limit` and `cursor` | 200 page including drafts and archives |
| `GET /properties/{property_id}` | Property ID | 200 current private record and version |
| `PATCH /properties/{property_id}` | JSON `expected_version` and changes | 200 updated record. ACTIVE properties must remain publishable. |
| `GET /properties/{property_id}/readiness` | Property ID | 200 with `ready`, `can_publish`, `version`, `status` and `issues` |
| `POST /properties/{property_id}/publish` | JSON `expected_version` | 200 ACTIVE. An incomplete listing returns 422. |
| `POST /properties/{property_id}/deactivate` | JSON `expected_version` | 200 INACTIVE. Publish again to reopen. |
| `DELETE /properties/{property_id}` | Query `expected_version` | 200 ARCHIVED. Retains history and prevents republishing. |
| `DELETE /properties/{property_id}/draft` | Query `expected_version` | 204, empty body. Only for a never-published draft or archived draft without booking history. |

### Publishable example

Send this body when creating a property as the host admin. Use `REQUEST` in place of
`INSTANT` to create a separate approval-based listing with a new key.

```json
{
  "title": "Perth apartment",
  "description": "Two guests near the city centre",
  "address": "1 Example Street, Perth",
  "public_location": "Perth, WA",
  "property_type": "Apartment",
  "price_per_night": "120.50",
  "currency": "AUD",
  "max_guests": 2,
  "images": ["https://example.com/apartment.jpg"],
  "booking_mode": "INSTANT",
  "min_nights": 1,
  "max_nights": 14,
  "preparation_nights": 0,
  "blocked_dates": [],
  "timezone": "Australia/Perth"
}
```

The image is a sample URL. Publication checks its format. `timezone` and
`blocked_dates` are optional. Check readiness, then send e.g. `{"expected_version":1}`
to publish **only if the current version is 1**. Readiness takes no lock. Reload on 409.
Successful allocation and release also advance the version. After confirmation,
`has_booking_history` prevents changes to `blocked_dates`, `preparation_nights` and
`timezone`, even after cancellation. See [record updates](property-management.md)
and [publication rules](property-provisioning.md).

## Discovery and availability

These operations are public. Only ready ACTIVE properties of active organisations
appear. Hidden entries are omitted from search and return 404 by ID. The public
projection excludes the private address, ownership and internal history.

| Operation | Query | Result |
| --- | --- | --- |
| `GET /public/properties` | Required `city` such as `Perth`, optional `limit` and `cursor` | 200 page of public listings |
| `GET /public/properties/{property_id}` | None | 200 public listing |
| `GET /public/properties/{property_id}/availability` | Required `start_date` and `end_date`, optional `guests` (default 1) | 200 calendar, eligibility and estimated total. No inventory write. |

Use calendar dates in the property's time zone. The configured fallback is
`DEFAULT_PROPERTY_TIMEZONE`, initially `Australia/Perth`. Same-day check-in is valid. Checkout
is excluded. The query accepts 1–366 nights. A past arrival or invalid interval
returns 422. Manual blocks apply to the specified nights. Preparation gaps apply
on both sides of occupied stays.

For example, use `?start_date=2099-01-10&end_date=2099-01-13&guests=2` with the
published example above and an open calendar. The response for that stay is shown below.

```json
{
  "available": true,
  "eligible": true,
  "unavailable_dates": [],
  "nights": 3,
  "guests": 2,
  "price_per_night": "120.50",
  "total_price": "361.50",
  "currency": "AUD",
  "booking_mode": "INSTANT",
  "timezone": "Australia/Perth",
  "reasons": []
}
```

Both flags matter. With three guests, the dates can be `available` while the stay is
ineligible. An occupied night can make an otherwise eligible stay unavailable.
See [calendar rules](availability.md).

## Bookings

An authenticated active guest may book a visible property unless they actively administer its
host organisation. An ordinary member and an admin of a different organisation can
book as guests. Use `Idempotency-Key` on **both** submission routes. For actions,
the server determines the actor from the Bearer token and the action from the path.

| Operation | Access and input | Result |
| --- | --- | --- |
| `POST /properties/{property_id}/bookings` | Guest, INSTANT stay | 201 CONFIRMED with all occupied nights reserved. Identical retry returns 200. |
| `POST /properties/{property_id}/booking-requests` | Guest, REQUEST stay | 201 PENDING with no nights reserved. Identical retry returns 200. |
| `GET /me/bookings` | Current guest, optional `status`, `limit`, `cursor` | 200 page of own bookings |
| `GET /organisations/{organisation_id}/bookings` | Host admin, same filters. Use `status=PENDING` for the queue. | 200 page of host bookings |
| `GET /bookings/{booking_id}` | Booking owner or host admin | 200 current booking. Unrelated users receive 404. |
| `POST /bookings/{booking_id}/approve` | Host admin other than requester, no body or `{}` | 200 CONFIRMED and inventory allocated |
| `POST /bookings/{booking_id}/reject` | Same approver rules, no body or `{}` | 200 REJECTED, no inventory change |
| `POST /bookings/{booking_id}/cancel` | Owner or host admin, optional `expected_status` | 200 CANCELLED. Withdraw a pending request or release a confirmed stay. |

### Submit a stay

Use the ID returned by public discovery, a separate guest's access token and a fresh
key for each intent. For the example above, send this body to the INSTANT route.

```json
{
  "check_in": "2099-01-10",
  "check_out": "2099-01-13",
  "guests": 2,
  "expected_total_price": "361.50",
  "expected_currency": "AUD"
}
```

The stay must span 1–90 nights within the property's limits. Supply both quote
fields to detect a price change, or omit both to accept the current price.
The response includes `booking_id`, `property_id`, `booking_mode`, `status`, the stay,
price, currency, time zone and creation time. Save `booking_id` for reads and actions.

- **INSTANT** allocates each night in the same transaction as the booking and retry
  receipt. A competing reservation can return 409 even after a positive availability check.
- **REQUEST** allows overlapping pending requests. Approval checks visibility, timezone,
  stay rules, dates and permissions again. The original price and mode remain fixed.
  A date conflict leaves the request pending. The requester cannot approve or reject it.
- **Cancellation** accepts `{"expected_status":"PENDING"}` for withdrawal and
  `{"expected_status":"CONFIRMED"}` for a confirmed stay. Omission acts on the current
  state. A stale withdrawal after approval returns 409. A pending request can be
  withdrawn anytime. A confirmed stay can only be cancelled **before** the check-in
  day in the booking's saved time zone. Only nights owned by that booking are released.

See [INSTANT transactions](instant-booking.md) and [approval and cancellation](booking-lifecycle.md).

## Errors and recovery

### Retry keys

Use 1–128 characters from `A–Z`, `a–z`, `0–9`, `.`, `_`, `:` and `-`.
Preserve the original key, identity, route and normalised body across retries.
A different payload against a successful key returns 409.

| Creation | Scope | Same intent replay |
| --- | --- | --- |
| Organisation | Caller and key | 201 with the current active context of the original organisation |
| Property | Caller, organisation and key | 201 with the original draft snapshot, or 410 after permanent deletion |
| Booking, either mode | Guest and key | 200 with the original receipt. Changing property or mode conflicts. Read by ID for the current status. |

Repeating an authorised booking action in its target state returns 200 without a
second write. After an uncertain outcome, check the booking by ID. For property
mutations, read the current version before deciding whether to try again.

### Pagination

Property lists, city search and booking lists use `limit` (1–100, default 20) and
`cursor`. Return `next_cursor` unchanged as the next `cursor` with the same scope,
city and filters. Continue until it is null, even if a page contains zero items.
Booking lists are newest first and accept `PENDING`, `CONFIRMED`, `REJECTED` or
`CANCELLED`. Indexes can lag after writes. Use the strongly consistent booking
detail for a status check. The caller's organisation list is a plain array.

### HTTP failures

| HTTP | What the client should do |
| --- | --- |
| 400 | Check login credentials. |
| 401 | Check token type, session and account. For invalid registration, check the signup step. Protected routes challenge with `WWW-Authenticate: Bearer`. |
| 403 | Verify organisation scope, admin role and the actor's relationship to the booking. |
| 404 | Check visibility and ID. Private routes can conceal resources outside the caller's scope. |
| 409 | Read the latest version, price, availability or booking status. Reconcile any key conflict before starting another intent. |
| 410 | The original draft was permanently deleted. Use a new creation key only for a new property. |
| 422 | Inspect `detail` for validation or readiness issues. Correct the body, parameters or stay. |
| 503 | On a temporary booking failure, respect `Retry-After: 1`. Retry the same operation with the original submission key and body. |

## Service and example routes

The collection exercises 31 distinct operations across its 117 saved requests. A01
checks service health. The root and four item operations below are outside the
collection. The example items have no tenant protection. Use disposable data.

| Operation | Input | Result |
| --- | --- | --- |
| `GET /` | None | 200 message and documentation path |
| `GET /health` | None | 200 service status, environment and version. Does not test DynamoDB connectivity. |
| `GET /items` | None | 200 array of example items |
| `POST /items` | `name`, non-negative `price` and optional `description` | 201 item with generated `id` |
| `GET /items/{item_id}` | Item ID | 200 item or 404 |
| `DELETE /items/{item_id}` | Item ID | 204 empty body or 404 |

The public HTML pages `GET /management` and `GET /listings` are outside OpenAPI.
They use the same protected API routes for authenticated actions.
