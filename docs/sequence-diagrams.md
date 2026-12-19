# Booking sequence diagrams

[API reference](api-reference.md) · [Permission matrix](permission-matrix.md) · [Run the collection](../README.md#postman-walkthrough)

Follow the request numbers in the [Phase 5 collection](../postman/Phase5-E2E.postman_collection.json).
Each diagram shows an independent part of the journey. A uses four existing identities.
B and C use a fresh account. Database arrows group related reads. Each arrow marked
**transaction** represents a set of conditional writes that succeed or roll back as a unit.

The [permission dependencies](permission-matrix.md#notion-01-acceptance-criteria) resolve
identity, membership and resource access on protected routes. Public reads use visibility
checks. Authentication runs in FastAPI dependencies without authentication middleware.

The [INSTANT](#instant-booking) and [REQUEST](#request-approval) flows use **Scenario A**.
DynamoDB commits confirmation and the property-night allocations together. There is no
temporary lock table or payment step. Pending requests do not hold dates. Design scenarios
B and C remain alternatives. Postman folders B and C refer to signup steps.

| Flow | Review in Postman | What to check |
| --- | --- | --- |
| [Signup](#signup) | B01, C01–C03, A03 | Only one completion per registration token |
| [Session and identity](#session-and-identity) | A02, A04–A16, C04–C06 | Login and access use different tokens |
| [Organisation access](#organisation-access) | A17–A25, C07–C08 | Admin permissions stay with a single organisation |
| [Property lifecycle](#property-lifecycle) | A26–A47, A97–A103, C09–C13 | Stale writes fail and hidden listings disappear |
| [Availability](#availability) | A48–A55, A72 | Eligibility and free dates are independent |
| [Instant booking](#instant-booking) | A56–A63 | Exactly one of two simultaneous bookings can own the same nights |
| [Request approval](#request-approval) | A72–A88, A92–A94 | Overlapping requests can wait together |
| [Cancellation and rebooking](#cancellation-and-rebooking) | A64–A71, A87–A96 | A retried cancellation cannot release a replacement stay |

## Signup

For the local demo, B01 sends the code to the API terminal. The tester enters the code
in the local Postman environment before starting C. Do not record this handoff on video.

```mermaid
sequenceDiagram
    actor U as New user
    participant API as Auth API
    participant DB as DynamoDB
    participant Mail as Local console
    U->>API: B01 POST /auth/signup
    API->>DB: Check account and verification state
    opt New or eligible unverified account
        API->>DB: Save account if new and store OTP hash
        API->>Mail: Print six-digit code
    end
    API-->>U: 200 generic acknowledgement
    U->>API: C01 POST /auth/verify with code
    API->>DB: Check pending OTP and expiry
    alt Incorrect or expired code
        API-->>U: 200 with no registration token
    else Valid code
        API->>DB: Transaction - consume OTP and mark pending_setup
        API->>DB: Store active registration token record
        API-->>U: 200 registration_token
        U->>API: C02 POST /auth/complete-signup
        API->>DB: Transaction - activate account, consume token, create session
        API-->>U: 200 refresh_token
        U->>API: C03 Replay completion
        API-->>U: 401 already consumed
    end
```

[Verification](../app/services/signup_service.py) stores the registration record after
consuming the code. [Completion](../app/dao/complete_signup_transaction_dao.py)
is a separate transaction. A03 covers a malformed registration token.

## Session and identity

C04 deliberately signs in again after C02. The main run repeats the same exchange
for each actor. Keep their session and access tokens separate.

```mermaid
sequenceDiagram
    actor U as Client
    participant API as Auth API
    participant DB as DynamoDB
    U->>API: POST /auth/login
    API->>DB: Read account by email
    API->>API: Check active status and password
    alt Login rejected
        API-->>U: 400 invalid credentials
    else Login accepted
        API->>DB: Create active session
        API-->>U: 200 refresh_token
        U->>API: POST /auth/refresh
        API->>API: Validate token purpose and expiry
        API->>DB: Check session, identity and active account
        alt Session or account invalid
            API-->>U: 401
        else Valid
            API-->>U: 200 access_token
            U->>API: GET /auth/me with Bearer token
            API->>DB: Recheck session and active account
            API-->>U: 200 account_id and session_id
        end
    end
```

A02 checks missing credentials. A04 checks an invalid refresh token.
[Isolated tests](../tests/integration/test_auth_boundaries.py) deactivate an account
with an existing session and verify that refresh and protected reads both return 401.

## Organisation access

C07 creates an organisation. A17 and A18 reuse the setup script's creation keys.
The setup script separately adds Guest A as a member of A. Guest B has no membership.

```mermaid
sequenceDiagram
    actor H as Signed-in creator
    participant API as Organisation API
    participant DB as DynamoDB
    H->>API: POST /organisations with key and name
    API->>DB: Look up caller and creation key
    alt New intent
        API->>DB: Transaction - check account, write org, admin membership and receipt
        API-->>H: 201 organisation and admin membership
    else Matching retry
        API->>DB: Read current membership and active organisation
        API-->>H: 201 current authorised context
    else Same key with changed name
        API-->>H: 409 conflict
    end
    H->>API: GET /me/organisations
    API->>DB: Read this account's active contexts
    API-->>H: 200 context array
    H->>API: GET /organisations/{other}/admin
    API->>DB: Check role in the requested organisation
    API-->>H: 403 without admin membership there
```

See [organisation access](organisation-onboarding.md) and the
[role matrix](permission-matrix.md). An admin of one organisation has no automatic
access to another organisation's approval queue.

## Property lifecycle

A27–A36 use a disposable draft. A37–A44 publish two complete properties. C09–C13
follow a new host through the first publication and deactivation.

```mermaid
sequenceDiagram
    actor H as Host admin
    participant API as Property API
    participant DB as DynamoDB
    H->>API: POST /organisations/{org}/properties with key
    API->>DB: Transaction - verify admin, save draft, lookup and receipt
    API-->>H: 201 original draft, ID and version
    alt Incomplete disposable draft
        H->>API: A30 POST /properties/{id}/publish
        API-->>H: 422 field issues
        H->>API: A32 PATCH /properties/{id} with expected_version
        API->>DB: Check role, version and source state on write
        API-->>H: 200 updated property
        H->>API: A33 PATCH with old version
        API-->>H: 409 stale version
        H->>API: A34 DELETE /properties/{id} with current version
        API->>DB: Check admin and version, archive record
        API-->>H: 200 ARCHIVED
        H->>API: A35 DELETE /properties/{id}/draft with new version
        API->>DB: Transaction - require no publication or booking history,<br/>remove record and lookup, save deletion marker
        API-->>H: 204, subsequent A36 read returns 404
    else Complete listing
        H->>API: A38 or A42 GET /properties/{id}
        API->>DB: Check actual host and caller membership
        API-->>H: 200 current record and version
        H->>API: GET /properties/{id}/readiness
        API-->>H: 200 issues, can_publish and version
        H->>API: POST /properties/{id}/publish
        API->>API: Recheck version, lifecycle and readiness
        API->>DB: Transaction - save ACTIVE property and city lookup fields
        API-->>H: 200 with new version
        H->>API: POST /properties/{id}/deactivate with current version
        API->>DB: Transaction - save INACTIVE and remove city index fields
        API-->>H: 200 hidden from public reads
    end
```

An idempotent create retry returns the original draft. A38 and A42 read the current
record before publishing. A97 and A100 reload it before taking it offline because
booking and release can change its version. [Archiving](property-management.md)
preserves history. [Deactivation](property-provisioning.md) allows publication again.

## Availability

A48–A51 check public visibility, capacity and date validation. A52–A55 exercise
submission failures, including an old price and too many guests.

```mermaid
sequenceDiagram
    actor G as Visitor
    participant API as Public API
    participant DB as DynamoDB
    G->>API: GET /public/properties?city=Phase5%20Perth
    API->>DB: Query city index and check current records and hosts
    API-->>G: 200 public fields and next_cursor
    G->>API: GET /public/properties/{id}/availability
    API->>DB: Resolve property and active organisation
    alt Missing or hidden
        API-->>G: 404
    else Check-in before the local date
        API-->>G: 422
    else Visible listing and valid date range
        API->>DB: Read occupied nights including preparation gaps
        API->>API: Apply blocks, capacity, stay limits and price
        API-->>G: 200 available, eligible, reasons and total
    end
```

The [calendar](availability.md) includes check-in and excludes checkout.
There is no write or hold. A50 can report `available=true` and `eligible=false`.
The demo uses the dedicated city `Phase5 Perth` for A48 and A103.

## Instant booking

A56 has a main GET response of 200. Its Postman script sends two POST requests
in parallel. This example shows Guest A winning. Guest B may win on another run.

```mermaid
sequenceDiagram
    actor A as Guest A
    actor B as Guest B
    participant API as Booking API
    participant DB as DynamoDB
    par Same property and dates
        A->>API: POST /properties/{id}/bookings with key A
    and Independent session and key
        B->>API: POST /properties/{id}/bookings with key B
    end
    API->>DB: Check each receipt, guest, property version and calendar
    API->>DB: Scenario A transaction - check permission, mode and property version
    Note over API,DB: Confirm booking, save receipt, mark history,<br/>advance version and allocate all nights
    DB-->>API: A committed
    API-->>A: 201 CONFIRMED
    API->>DB: B sees occupied dates or loses the conditional write
    DB-->>API: Conflict, no partial booking for B
    API-->>B: 409 dates unavailable
    A->>API: A61 retry identical submission
    API->>DB: Read guest A receipt for key A
    API-->>A: 200 original booking ID
    A->>API: A62 change details with key A
    API-->>A: 409 key conflict
```

A57 verifies the exact three nights. A58–A60 check both histories and private access.
The [transaction](instant-booking.md#atomic-write) guards every night and advances the
property version. A version race triggers a new assessment, including preparation
gaps. The service allows up to four attempts. On 503 retry the original intent
with the same key after the indicated delay.

## Request approval

A73 and A75 use the REQUEST property hosted by organisation B. Each request gets
a distinct booking ID. A74 checks an identical submission retry.

```mermaid
sequenceDiagram
    actor G as Guests A and B
    participant API as Booking API
    participant DB as DynamoDB
    actor H as Admin B
    loop One application per guest
        G->>API: POST /properties/{id}/booking-requests
        API->>DB: Transaction - check role, mode and version, save PENDING and receipt
        API-->>G: 201 PENDING
    end
    G->>API: A76 check the same dates
    API-->>G: 200 still available
    H->>API: A80 GET /organisations/{org}/bookings?status=PENDING
    API-->>H: 200 with both requests
    H->>API: A81 POST /bookings/{A}/approve
    API->>DB: Recheck listing, time zone, stay and current calendar
    API->>DB: Transaction - check roles and version, confirm A and allocate nights
    API-->>H: 200 CONFIRMED at original price
    H->>API: A82 repeat approval
    API-->>H: 200 same booking
    H->>API: A84 POST /bookings/{B}/approve
    API->>DB: Read occupied dates
    API-->>H: 409, B remains PENDING
    H->>API: A86 POST /bookings/{B}/reject
    API->>DB: Transaction - set B to REJECTED, no night writes
    API-->>H: 200 REJECTED
```

Pending requests have no expiry job and can be withdrawn at any time. A77–A79
cover self-approval and unrelated actors. Approval marks booking history and advances the property version.
A85 verifies B after the conflict.
A87–A88 protect A from a stale withdrawal. A92–A94 show a new request being
withdrawn without changing inventory. See [decision rules](booking-lifecycle.md).

## Cancellation and rebooking

This example follows the INSTANT winner and the replacement guest. The same
confirmed-stay rules apply after REQUEST approval. The caller must own the
booking or administer its host organisation.

```mermaid
sequenceDiagram
    actor U as Owner or admin
    participant API as Booking API
    participant DB as DynamoDB
    U->>API: POST /bookings/{id}/cancel with expected_status
    API->>DB: Read booking and authorise caller
    alt Already CANCELLED
        API-->>U: 200 no inventory write
    else Expected status differs
        API-->>U: 409 reload booking
    else PENDING
        API->>DB: Transaction - withdraw with no night changes
        API-->>U: 200 CANCELLED
    else CONFIRMED on or after local check-in day
        API-->>U: 409 cancellation window closed
    else CONFIRMED before local check-in day
        API->>DB: Transaction - cancel, advance version, delete owned nights
        alt A night belongs to a different booking
            DB-->>API: Roll back all changes
            API-->>U: 409 ownership conflict
        else All nights match
            DB-->>API: Commit and retain booking history
            API-->>U: 200 CANCELLED
        end
    end
```

| Runner step | Observable result for the same three nights |
| --- | --- |
| A64–A65 | First booking cancelled. All three nights reopen. |
| A66 | The other guest books those dates with a new key. |
| A67–A69 | Repeating the first cancellation returns 200. The replacement still owns all three nights and remains CONFIRMED. |
| A70–A71 | The host admin cancels the replacement. All three nights reopen. |
| A89–A91 | Cancelling the approved REQUEST twice also leaves the dates open. |

The [write conditions](../app/dao/booking_dao.py) bind every deletion to the original
`booking_id`. The [integration tests](../tests/integration/test_booking_lifecycle.py)
exercise races and rollback. [Clock-controlled tests](../tests/test_booking_lifecycle.py)
check the local midnight boundary.
