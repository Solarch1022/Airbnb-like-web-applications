# Phase 5 · Permission matrix

[Issue #18](https://github.com/Solarch1022/Airbnb-like-web-applications/issues/18) · [01 Authentication and Permission Dependencies](https://app.notion.com/p/3f48a059477280e3bd31db554ad63573) · [09 Integration Verification and Documentation](https://app.notion.com/p/3f48a05947728006a60fc7730b3f18a2)

The API exposes **36 OpenAPI operations** across 24 business operations, six authentication operations, four example item operations and two service endpoints. The two HTML pages are outside the schema.

Compare the [request and response guide](api-reference.md) with the [sequence diagrams](sequence-diagrams.md) for the order of checks and writes.

## Business operations

Each cell gives the expected HTTP status for an independent request. Use a valid payload, the current version, a fresh idempotency key where required and a resource in the correct starting state. Test each destructive action on a separate fixture.

- **Anonymous** has no Bearer token. All four signed-in users have active accounts and valid sessions.
- **Admin A** administers organisation A. **Guest A** is an ordinary member of A and owns the booking used for booking-by-ID checks.
- **Guest B** belongs to neither organisation. **Admin B** administers only organisation B. Neither owns the booking under test.
- The organisation and property IDs below refer to A and its properties. Each `/me` route uses the caller's identity. Creating an organisation creates a new one for the caller.
- Use a publishable draft for publication, an active property for deactivation and a never-published draft for permanent deletion. For public reads and booking submissions use a visible listing with eligible, open future dates and the matching booking mode. Use separate pending requests for approval and rejection.

| Method and path | Anonymous | Admin A | Guest A | Guest B | Admin B |
| --- | --- | --- | --- | --- | --- |
| `GET /me/organisations` | 401 | 200 | 200 | 200 | 200 |
| `POST /organisations` | 401 | 201 | 201 | 201 | 201 |
| `GET /organisations/{organisation_id}` | 401 | 200 | 200 | 403 | 403 |
| `GET /organisations/{organisation_id}/admin` | 401 | 200 | 403 | 403 | 403 |
| `GET /organisations/{organisation_id}/properties` | 401 | 200 | 200 | 403 | 403 |
| `POST /organisations/{organisation_id}/properties` | 401 | 201 | 403 | 403 | 403 |
| `GET /properties/{property_id}` | 401 | 200 | 200 | 404 | 404 |
| `GET /properties/{property_id}/readiness` | 401 | 200 | 200 | 404 | 404 |
| `PATCH /properties/{property_id}` | 401 | 200 | 403 | 404 | 404 |
| `POST /properties/{property_id}/publish` | 401 | 200 | 403 | 404 | 404 |
| `POST /properties/{property_id}/deactivate` | 401 | 200 | 403 | 404 | 404 |
| `DELETE /properties/{property_id}` (archive) | 401 | 200 | 403 | 404 | 404 |
| `DELETE /properties/{property_id}/draft` (permanent) | 401 | 204 | 403 | 404 | 404 |
| `GET /public/properties` | 200 | 200 | 200 | 200 | 200 |
| `GET /public/properties/{property_id}` | 200 | 200 | 200 | 200 | 200 |
| `GET /public/properties/{property_id}/availability` | 200 | 200 | 200 | 200 | 200 |
| `POST /properties/{property_id}/bookings` (INSTANT) | 401 | 403 | 201 | 201 | 201 |
| `POST /properties/{property_id}/booking-requests` (REQUEST) | 401 | 403 | 201 | 201 | 201 |
| `GET /me/bookings` | 401 | 200 | 200 | 200 | 200 |
| `GET /organisations/{organisation_id}/bookings` | 401 | 200 | 403 | 403 | 403 |
| `GET /bookings/{booking_id}` | 401 | 200 | 200 | 404 | 404 |
| `POST /bookings/{booking_id}/approve` | 401 | 200 | 403 | 404 | 404 |
| `POST /bookings/{booking_id}/reject` | 401 | 200 | 403 | 404 | 404 |
| `POST /bookings/{booking_id}/cancel` | 401 | 200 | 200 | 404 | 404 |

### Resource and state checks

- **Organisation scope.** [Organisation onboarding](organisation-onboarding.md) grants the creator admin membership only in the new organisation. The personal list contains only active contexts and can be empty. A missing or inactive organisation or membership denies organisation-scoped access with 403. Test the reverse direction on B. Admin B manages B, Admin A has no management privileges there, and Guest A's membership in A grants no rights in B.
- **Property scope.** The server resolves the stored host from the property ID. Non-members receive 404 for private property details and actions. Members may read private details and readiness but need the admin role for writes. [Permanent deletion](property-management.md) requires a draft or archived draft with no publication or booking history. A stale version or forbidden lifecycle transition returns 409.
- **Public scope.** [Public listings](property-provisioning.md) require an active organisation and an ACTIVE, ready property. Hidden properties are omitted from city search. Detail and availability return 404 even to a signed-in admin. Public projections omit the private address and internal ownership fields. [Availability](availability.md) can return 200 with `available=false` and never allocates nights.
- **Booking scope.** An active host admin cannot book the host's own listing. An admin of another organisation may book as a guest. `/me/bookings` always returns the caller's guest history. The organisation queue is for host admins. Neither filtering nor pagination may expand access. If Guest B books, Guest B gains owner access and Guest A receives 404 for that booking despite membership in A.
- **Decisions and cancellation.** A requester cannot approve or reject their own request, even after promotion to admin. An unrelated caller receives 404. [Pending requests](booking-lifecycle.md) hold no nights. Approval rechecks eligibility and conflicts. The owner or host admin may withdraw a pending request at any time or cancel a confirmed stay in either mode strictly before check-in day in the saved time zone. A stale transition, elapsed deadline or date conflict returns 409. Cancellation releases only nights belonging to the booking.
- **Retries and failures.** Replaying a successful [booking submission](instant-booking.md) with the same identity, key and details returns its original receipt with 200. Organisation and property creation replays retain 201 while the caller remains authorised and the resource is eligible. Repeating a completed booking action in its target state returns 200. Invalid request data can return 422. Temporary booking service failures can return 503. Check persisted state after a denial or failed write.

## Authentication, service and example routes

The first five authentication routes take their inputs from the request body. They do not require an access token. Use separate test identities for registration.

| Method and path | Access and expected behaviour |
| --- | --- |
| `POST /auth/signup` | Public. A valid request starts signup with 200. |
| `POST /auth/verify` | Public. Check the registration token for a new signup. An incorrect OTP can also return 200 without a token. |
| `POST /auth/complete-signup` | A valid registration token and signup details yield a refresh token with 200. An invalid, expired, unknown or consumed token returns 401. |
| `POST /auth/login` | Valid credentials yield a refresh token with 200. Invalid credentials return 400. |
| `POST /auth/refresh` | A valid refresh token, an active session and the matching active account yield an access token with 200. Invalid credentials or a deactivated account return 401. |
| `GET /auth/me` | A valid Bearer access token returns 200 with the caller's account and session IDs. Invalid or missing authentication returns 401. |
| `GET /` | Public service metadata, 200. |
| `GET /health` | Public health response, 200. |
| `GET /items` | Public example collection, 200. |
| `POST /items` | Public example creation, 201. |
| `GET /items/{item_id}` | Public example detail, 200 or 404. |
| `DELETE /items/{item_id}` | Public example deletion, 204 or 404. |

The [example item routes](../app/routers/items.py) allow unauthenticated writes and have no organisation scope. Keep example data separate from application data and review their exposure before deployment. `GET /management` and `GET /listings` serve public HTML shells with 200. Opening a shell grants no additional API permissions.

## Notion 01 acceptance criteria

FastAPI resolves access through route dependencies. [Application setup](../app/main.py) registers CORS middleware and leaves authentication to the dependencies.

| Criterion | Enforcement and review points |
| --- | --- |
| Typed identity after full validation | [require_authenticated_user](../app/dependencies/auth.py) calls [AuthenticationService.authenticate](../app/services/authentication_service.py). [TokenService.verify_access_token](../app/services/token_service.py) checks the signature, purpose, identity and time claims. The session must be active, unexpired and bound to the active account. Only then does the service return `CurrentUser`. |
| Invalid credentials and cross-organisation access | Verify 401 with a Bearer challenge on protected routes for absent, invalid, expired or wrong-purpose tokens and invalid sessions. [require_org_member and require_org_admin](../app/dependencies/organisation.py) resolve the current membership per organisation. Check both A and B. |
| Roles and resource relationships | [require_property_access, require_property_read and require_property_admin](../app/dependencies/property.py) use the stored property host. [require_booking_access and require_booking_approver](../app/dependencies/booking.py) enforce ownership, host scope and self-approval rules. [BookingService](../app/services/booking_service.py) checks guest eligibility. [BookingDAO](../app/dao/booking_dao.py) rechecks write permissions in the transaction. |
| Public access without mandatory authentication | Exercise [public listing routes](../app/routers/listings.py) without an Authorization header. Check city search, visible and hidden detail, availability and safe response fields. |

## Local setup and verification

On a fresh checkout, follow [local setup](../README.md#local-setup) for dependencies, a local signing key and table bootstrap. The commands below assume an existing virtual environment and the same local shell settings.
Use DynamoDB Local on port 8000. Leave the API port 8080 for Uvicorn.

### Prepare or check the four demo accounts

```bash
docker compose up -d dynamodb-local
DYNAMODB_ENDPOINT_URL=http://127.0.0.1:8000 \
AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local AUTO_CREATE_TABLE=true \
.venv/bin/python -m scripts.phase5_local
```

| Actor | Test email | Organisation A | Organisation B |
| --- | --- | --- | --- |
| Admin A | phase5.admin.a@example.com | admin | none |
| Guest A | phase5.guest.a@example.com | member | none |
| Guest B | phase5.guest.b@example.com | none | none |
| Admin B | phase5.admin.b@example.com | none | admin |

The organisations are named **Phase 5 Organisation A** and **Phase 5 Organisation B**.
The [setup script](../scripts/phase5_local.py) uses the application's signup, OTP verification, login,
refresh and organisation APIs through FastAPI TestClient. An in-memory inbox captures the codes.
There is no membership invitation endpoint. A conditional write to the local membership table
adds Guest A as a member of A without replacing any existing role. No demo properties or bookings
are created. Repeating setup reuses the credentials and organisation creation keys and opens new sessions.

The script writes random passwords to `../Airbnb-Phase5-本地测试账号.txt` with owner-only permissions
on first use. Keep this file outside Git, shared Postman values and screen recordings. If the accounts
exist and the file is missing, restore the original file. The script will not reset existing passwords.

For manual testing, log in via `POST /auth/login`, exchange the refresh token via `POST /auth/refresh`,
and use the resulting access token as `Authorization: Bearer <access_token>`. Keep each actor's tokens
separate. Check `GET /auth/me` and `GET /me/organisations` first. Guest B should receive an empty list.
The setup script checks each actor against both organisations for details, admin context, properties
and bookings. This gives 32 read checks. Run destructive cases in the isolated suite below.

### Verify permissions without changing the demo data

```bash
DYNAMODB_ENDPOINT_URL=http://127.0.0.1:8000 \
AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local AUTO_CREATE_TABLE=false \
.venv/bin/python -m pytest -q -rs tests/test_authentication.py tests/test_refresh_service.py \
  tests/test_complete_signup_transaction_dao.py tests/integration/test_auth_boundaries.py \
  tests/integration/test_permission_matrix.py
```

- [Integration fixtures](../tests/integration/conftest.py) create uniquely named local tables and discard them on teardown. The suite uses a temporary signing key and fresh credentials. Only email delivery is substituted. Check for skipped tests if DynamoDB Local is unavailable.
- [Permission checks](../tests/integration/test_permission_matrix.py) compare the operation list to OpenAPI and independently assert the five columns above. They also exercise a B-hosted listing, a booking owned by Guest B, hidden properties, unauthenticated examples and both HTML pages.
- [Authentication checks](../tests/integration/test_auth_boundaries.py) cover registration errors, token reuse and deactivation with an existing session. [Access tests](../tests/test_authentication.py) check invalid, expired and wrong-purpose credentials. [Refresh tests](../tests/test_refresh_service.py) cover missing, mismatched and inactive accounts.

### Step 1 review on 2026-12-19

See [final integration results](phase5-verification.md) for the later run with additional recovery tests.

All four Notion 01 criteria passed locally. The tests matched 36 OpenAPI operations, checked
all 120 business permission cells and exercised the two HTML routes. The full pytest run passed
503 tests with no skips. The local HTTP service on port 8080 also passed all 32 organisation
checks with four distinct sessions. The invalid registration request returned 401 after the fix.
Deactivation was tested only on an isolated account. This review covers local API behaviour.
It does not establish cloud deployment behaviour or external email delivery.
