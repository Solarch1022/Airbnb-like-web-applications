# Property management — Phase 2 / Notion 03

GitHub: https://github.com/Solarch1022/Airbnb-like-web-applications/issues/15
Notion: https://app.notion.com/p/3f78a059477280c59a99ff4b1710b806

[API reference](api-reference.md#properties) · [Property lifecycle diagram](sequence-diagrams.md#property-lifecycle) · [Provisioning and publication](property-provisioning.md)

## Property lifecycle

- Properties belong to an organisation. `created_by` is audit information, not a separate owner permission or platform admin role.
- Active organisation admins create, edit, archive and delete eligible drafts. Active members read/list all properties in their organisation, including drafts and archived history.
- Create as `DRAFT` with a title. Details may be completed incrementally; supplied values must be valid. Prices are positive Decimal amounts with at most two fractional digits, normalised to two digits. Currency is an uppercase three-letter code; supported-currency policy is part of provisioning.
- A draft can omit `booking_mode`. Publishing requires an explicit `INSTANT` or `REQUEST` value. Subsequent changes preserve existing [booking snapshots](booking-lifecycle.md).
- A host admin can archive a DRAFT, ACTIVE or INACTIVE property. Archived properties remain readable by members. They cannot be edited or republished. Use deactivation to take a property offline temporarily.
- Permanent deletion is limited to a DRAFT or ARCHIVED property that has never been published and has no booking history. The transaction removes the property and its UUID lookup, retains the creation snapshot and writes a deletion marker. A repeated delete returns 404.
- First publication sets `published_at`. INSTANT confirmation or REQUEST approval sets `has_booking_history` atomically with night allocation. Pending requests leave the calendar unchanged. Neither cancellation nor archival clears these guards.
- Public discovery uses a [limited guest projection](property-provisioning.md#public-discovery). Draft and archived records are hidden.

## API

| Operation | Access | Result |
| --- | --- | --- |
| `POST /organisations/{organisation_id}/properties` | Admin | 201 original creation snapshot. Requires `Idempotency-Key`. |
| `GET /organisations/{organisation_id}/properties` | Member or admin | 200 with `items` and `next_cursor`. Optional `limit` and `cursor`. |
| `GET /properties/{property_id}` | Member or admin | 200 full management record |
| `PATCH /properties/{property_id}` | Admin | 200 updated DRAFT, ACTIVE or INACTIVE record. Include `expected_version` in JSON. |
| `DELETE /properties/{property_id}` | Admin | 200 archived record. Supply `expected_version` in the query. |
| `DELETE /properties/{property_id}/draft` | Admin | 204 empty body on permanent deletion. Supply `expected_version` in the query. |

Example draft body

```json
{"title":"Perth apartment","price_per_night":"120.50","currency":"AUD","max_guests":2,"booking_mode":"REQUEST","images":["https://example.com/apartment.jpg"]}
```

Example update body

```json
{"description":"Near the city centre","expected_version":1}
```

Editable fields include `title`, `description`, `address`, `public_location`, `property_type`,
`price_per_night`, `currency`, `max_guests`, `images`, `booking_mode`, `min_nights`,
`max_nights`, `preparation_nights`, `blocked_dates` and `timezone`. PATCH requires at least
one change and a positive `expected_version`. Omitted fields keep their previous values.
Optional fields may be cleared with null where lifecycle rules allow. Title and both
lists reject null. Use `[]` to clear a list. ACTIVE properties must remain ready.
Confirmation locks the calendar fields described in [provisioning](property-provisioning.md#lifecycle).

Clients cannot set identity, ownership, lifecycle, timestamps or history flags. The
server stores prices as decimal strings. The `images` list allows up to 20 HTTP or
HTTPS URLs. The API validates references without fetching or uploading images.

## Permission and error policy

The server authenticates the caller. For list and create it checks the organisation in
the path. For individual records it resolves the property UUID first, then checks
membership in the stored host organisation and the required role.

- 401 indicates missing or invalid authentication.
- 403 covers denied organisation routes, a member attempting an admin write or permission revoked before commit.
- 404 conceals missing or inaccessible individual records.
- 409 covers a stale version, attempted edit of an archive, ineligible draft deletion (published/booking history), changed payload with a reused key, or retryable transaction conflict.
- 410 means the original POST key refers to a permanently deleted draft. Use a new key only when intentionally creating a new property.
- 422 covers invalid input, a missing idempotency key or version, or invalid pagination parameters.
- Unexpected database failures propagate to the application.

## Persistence, retries and concurrency

- `properties`: partition key organisation_id, sort key property_id (Strings).
- `property_creation_requests`: partition key request_id (String).
- `property_lookup` resolves `property_id` to its organisation and indexes public cities. Table names use `DYNAMODB_PROPERTIES_TABLE_NAME`, `DYNAMODB_PROPERTY_REQUESTS_TABLE_NAME` and `DYNAMODB_PROPERTY_LOOKUP_TABLE_NAME`.
- Local startup creates tables when AUTO_CREATE_TABLE=true outside production. Production tables require separate provisioning.
- Listing uses a consistent Query with limit 1–100. The response cursor wraps the last key and organisation; it must be reused unchanged with the same organisation. It is not an authorisation token. Archived rows remain in the management list. Pages are not a frozen snapshot of concurrent changes.
- Creation keys use the Phase 1 syntax (1–128 ASCII letters/digits/dot/underscore/colon/hyphen), scoped to caller + organisation. Keep the same key and normalised payload when retrying. A transaction writes the property, UUID lookup and creation response together. Replays return the original creation snapshot even after edits/archive; GET returns the latest state. After permanent deletion, replays of the original creation key return 410 instead of resurrecting or returning a successful snapshot. The deletion marker shares the requests table under a separate `deleted:<organisation_id>:<property_id>` key; existing creation records remain compatible without a table migration. Records have no TTL. Normalisation strips surrounding whitespace and fixes the price scale; image order remains meaningful.
- Every mutation transaction checks ACTIVE account, ACTIVE organisation and ACTIVE admin membership. Updates check the stored source status and expected version. Each successful edit or change to ARCHIVED increments the version once. Concurrent edit/archive attempts from the same snapshot have at most one winner.
- Repeating archive with the current archived version returns the same record. A stale version returns 409, including when another call already archived it; reload before retrying. Existing booking data is never mutated.

## Management page

Sign in at `/management` and choose an organisation. Admins can create drafts, edit and publish eligible properties, take active listings offline, archive records and delete eligible drafts. Members have read-only access. List pagination uses Load more. The form
retains entered values after failures. Reload properties closes the editor; reopen the
latest record after 409. Confirm permanent deletion before submitting; canceling the confirmation makes no request. Archive has its own confirmation explaining that the record and history are retained; Delete draft confirms irreversible removal. UI content uses textContent,
not HTML insertion. Changing organisation discards the visible editor and suppresses
late list/detail responses from the previous context.

Creation retry keys are retained in page memory by organisation and payload until a
successful response. Retry unchanged details after an uncertain failure; changing the
payload constitutes a new creation attempt. Reload/sign-out clears keys and tokens, so
cross-reload recovery requires callers to retain their own key. Automatic token refresh,
server-session revocation and durable editor recovery remain outside this increment.

## Automated verification

From the repository root:

```bash
.venv/bin/python -m pytest tests/test_property.py tests/test_property_dao.py -v
docker compose up -d dynamodb-local
.venv/bin/python -m pytest tests/integration/test_properties_integration.py -v
.venv/bin/python -m pytest tests -v
git diff --check
```

Integration tests use randomly named isolated test tables and remove only those tables.
They verify real serialisation, exact prices/URL lists, create rollback under revoked
access, concurrent duplicate submissions, concurrent edit/archive, pagination and
organisation scope. Skips are not proof of passing database checks.

## Manual verification

1. Start DynamoDB Local and the API on different ports:

   ```bash
   docker compose up -d dynamodb-local
   DYNAMODB_ENDPOINT_URL=http://localhost:8000 AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local AUTO_CREATE_TABLE=true .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8080
   ```

2. Open http://localhost:8080/management, sign in with an existing local account,
   select/create an organisation, and create a draft using just a title. Reopen it,
   fill in details and mode, save and verify version increments. Invalid URLs/prices
   should show validation feedback without losing input.
3. Open the same property in two signed-in browser tabs. Save tab A; saving the stale
   tab B must return a conflict. Reload properties, reopen the record, then save again.
4. Create a draft and choose Archive: it must remain as ARCHIVED with View (and Delete draft if eligible), without Edit or a second Archive button. Create a disposable draft, choose Delete draft, and cancel the confirmation: it must
   remain. Confirm deletion: it must disappear; GET and a repeated DELETE return 404.
   Replaying its original POST key must return 410. Existing archived drafts without
   publication/booking history must also offer Delete draft. The archive API continues
   to preserve history and rejects PATCH on an archive.
5. Use two existing accounts/organisations in Swagger or API calls to verify 403/404
   policy. The MVP has no invitation or public role-edit endpoint; member cases are
   covered by automated tests unless a member fixture already exists locally.
6. With the same Idempotency-Key and payload, POST twice: same original response and
   one property. Change the payload using that key: 409. Try list?limit=1 and follow
   next_cursor; another organisation's properties must never appear.
7. Anonymous management APIs must return 401. No draft should be publicly readable
   or bookable. Continue with [publication and public discovery](property-provisioning.md#manual-review).

## Draft deletion acceptance

- Only an active admin of the actual organisation may delete, with the current expected_version.
- The transaction rechecks account, organisation, membership, version, allowed status, absent published_at and absent/false has_booking_history.
- Editing or acquiring a publication/booking reference concurrently prevents stale deletion. Failed deletion leaves both the property and its creation retry behaviour intact.
- The property and lookup rows are removed. The deletion marker and creation snapshot remain for retry and audit. There is no application restore action.
- Older archived drafts without history fields remain eligible if never published or booked.
