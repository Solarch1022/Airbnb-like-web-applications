# Phase 5 verification

[Issue #18](https://github.com/Solarch1022/Airbnb-like-web-applications/issues/18) · [API reference](api-reference.md) · [Sequence diagrams](sequence-diagrams.md) · [Permission matrix](permission-matrix.md) · [Postman walkthrough](phase5-postman.md)

**Local result for 19 December 2026 (Perth)** — 517 pytest cases passed, including 96 integration
cases, with zero skips or failures. All 117 saved Postman checks passed across the three groups.
The API and collection were tested from `a26f319`. The pytest total includes the 14 new
recovery and archive cases in [the lifecycle suite](../tests/integration/test_booking_lifecycle.py).
Phase 4 merged in [PR #22](https://github.com/Solarch1022/Airbnb-like-web-applications/pull/22).
Its merge tree at `31dd556` matches the Phase 4 parent of this work.

## Reproduce the checks

1. Follow [local setup](../README.md#local-setup) with a disposable DynamoDB Local instance.
   Use a fresh signing key. Run the setup script twice to check reuse. Expect four accounts,
   two organisations and 32 successful organisation checks on **each** run.
2. Follow the [Postman steps](../README.md#postman-walkthrough). Run A twice for reuse.
   Starting the entire collection at A also stops at A103. Send B01 separately, then run C
   with the code from the local development terminal. Use a fresh signup email each time.
3. Run the [full suite](../README.md#running-tests). Check for skipped integration tests.
   The example item tests recreate `items_integration`. Use a database without existing data
   under that name. To repeat the focused checks, run this from the same configured shell.

```bash
for run in 1 2 3; do
  AUTO_CREATE_TABLE=false .venv/bin/python -m pytest -q -rs \
    tests/integration/test_booking_integration.py tests/integration/test_booking_lifecycle.py \
    -k "concurrent_confirmations or competing_approvals or \
        race_on_one_request or release_ninety_nights_and_retry_after_rebooking or \
        pending_approval_loses_to_new_instant_booking or change_after_validation_rolls_back_entire_booking or \
        release_ownership_failure_rolls_back_every_delete or timeout_recovery" || exit 1
done
```

## Observed results

The automated HTTP run used a clean export without a local `.env`, Python 3.11.15, Uvicorn on
loopback port 18080, Newman 6.2.3 and 14 isolated tables in DynamoDB Local on port 8000.
The walkthrough uses port 8080 by default. Temporary credentials, codes, logs and tables were
removed after verification. The original desktop runs are recorded in the [Chinese guide](phase5-postman.md).

| Run | Passed | Evidence |
| --- | --- | --- |
| A, first run | 103/103 | A56 returned one 201 and one 409. Four bookings ended CANCELLED and one REJECTED. Five receipts remained, with zero occupied nights and two inactive properties. |
| Collection from A, second run | 103/103 | Stopped at A103. Same two properties. Eight cancellations, two rejections, ten receipts and zero occupied nights in total. |
| B then C | 1/1 and 13/13 | C03 refused a used registration token. C07 created an admin, C10 published, C11 returned 200 and C13 returned 404 after deactivation. Three inactive properties and zero occupied nights at the end. |
| pytest 8.3.4 | 517/517 | 421 unit and 96 integration cases. The separate repeated selection passed 35/35 on each of three runs. |

A56's main availability request returned 200. Its script sent two additional booking calls,
bringing each A run to 105 HTTP calls. Guest A won both of these runs. Either guest can win.
A57–A60 checked all three nights, the single matching order and access by the other guest.
A65, A68 and A71 showed release, preservation of a replacement booking after an old retry,
and final release. The API calls demonstrate the outcome. The tests below synchronise writes
to exercise the race even when the HTTP requests arrive at different times.

## Write consistency and recovery

| Risk | Check and observed outcome |
| --- | --- |
| Double booking | [Concurrent confirmations](../tests/integration/test_booking_integration.py) and [competing approvals](../tests/integration/test_booking_lifecycle.py) synchronised two callers before writing. Identical or partially overlapping dates had one winner. Adjacent stays succeeded when the preparation gap allowed them. Reusing a guest's identical key returned the same booking. |
| State changes after validation | Changes to a night, listing or permissions prevented a partial write. Racing approval against rejection or withdrawal left one consistent decision. A changed owner on the last night rolled back the entire release. |
| Lost database response | `test_submission_timeout_recovery` covers both modes. `test_action_timeout_recovery` covers approval, rejection, withdrawal and confirmed cancellation. Each simulates a timeout before the write and after a real commit. All 12 returned 503 with `Retry-After: 1`. Repeating the same intent created only missing data or recovered the committed result. The tests checked receipts, status, property version and night ownership. |
| Maximum stay and cancellation | A 90-night INSTANT write uses 96 actions and approval uses 97. The [DAO](../app/dao/booking_dao.py) enforces a 100-action limit. Concurrent guest and admin cancellations advanced the version once. A retry after rebooking left all 90 replacement nights intact. |
| Archive with a future stay | `test_archive_preserves_future_stay_until_guest_cancels` covered INSTANT and approved REQUEST. Archive hid the listing and stopped new bookings. The guest retained the confirmed order and its three nights until cancellation. Permanent deletion returned 409 both before and after cancellation. |

## Acceptance evidence by card

| Notion | Where to verify | Result |
| --- | --- | --- |
| [01](https://app.notion.com/p/3f48a059477280e3bd31db554ad63573) Identity and permission dependencies | [Four criteria](permission-matrix.md#notion-01-acceptance-criteria), [authentication](../tests/test_authentication.py), [session boundaries](../tests/integration/test_auth_boundaries.py), [matrix tests](../tests/integration/test_permission_matrix.py) | Validated identity yields `CurrentUser`. Invalid or expired credentials fail. Host roles and ownership apply in both organisations. Public reads require no token. All 24 business operations matched the five actor columns, covering 120 cells. |
| [02](https://app.notion.com/p/3c38a059477280859303c21c786fd27f) Onboarding | A17–A25, C07–C08, [organisation tests](../tests/integration/test_organisations_integration.py), [dashboard](../tests/test_organisation.py) | Initial admin and organisation persisted together. Retries produced one organisation. Cross-organisation access failed. [Invitations](organisation-onboarding.md) remain outside the MVP. |
| [03](https://app.notion.com/p/3f78a059477280c59a99ff4b1710b806) Property management | A26–A36, [validation](../tests/test_property.py), [CRUD](../tests/integration/test_properties_integration.py), archive check above | Scoped lists, protected fields, duplicate creation, stale edits, archive and guarded draft deletion passed. |
| [04](https://app.notion.com/p/3c38a059477280c19050c2d893201861) and [04a](https://app.notion.com/p/3f48a059477280c4a551c3a91ae0d206) Provisioning | A37–A49, A97–A103, C09–C13, [publication](../tests/integration/test_provisioning_integration.py), [mode policy](property-provisioning.md#product-baseline-for-manual-review) | Drafts can omit mode. Publication requires an explicit valid mode. Unauthorised and stale transitions failed. Price and mode changes preserved existing booking snapshots. |
| [05](https://app.notion.com/p/3f48a059477280d3b9f6e761666456a8) Availability | A50–A51, A57, A76, [calendar rules](../tests/test_availability.py) | Eligibility and availability are independent. Checked local dates, blocked nights, preparation gaps and checkout-exclusive ranges. |
| [06](https://app.notion.com/p/3f48a059477280c9947de9e999d4bd81) INSTANT | A52–A71, [atomic booking](instant-booking.md#atomic-write) | Scenario A commits the booking, receipt and nights together. A date conflict returns 409. A transient write failure returns 503. |
| [07](https://app.notion.com/p/3f48a059477280d59b2dc91bc420572f) REQUEST | A72–A88, A92–A94, [approval](sequence-diagrams.md#request-approval) | Pending requests reserve no nights. Only an authorised host admin can decide. Repeated approval is safe. An overlapping approval failed with 409 and left the request pending for rejection. |
| [08](https://app.notion.com/p/3f48a059477280338df0d65530d0568d) Cancellation | A64–A71, A87–A96, [cutoff tests](../tests/test_booking_lifecycle.py), [release](sequence-diagrams.md#cancellation-and-rebooking) | A pending request can be withdrawn. Confirmed cancellation closes at midnight on the check-in date in the saved time zone. Only the booking's own nights are released. |
| [09](https://app.notion.com/p/3f48a05947728006a60fc7730b3f18a2) Integration and documentation | [API](api-reference.md), [diagrams](sequence-diagrams.md), [state changes](booking-lifecycle.md) | API and matrix each matched all 36 OpenAPI operations. The collection covered 31, omitting the root and four example item operations. All eight sequence diagrams and the booking state diagram parsed. |

### Review scope

The two public HTML shells returned 200. An offline DOM check with sample data verified the
[management page](../app/templates/management.html) showed first-property controls for admins
and read-only fields for members. Both modes displayed correctly. The [listing template](../app/templates/listings.html)
explained that a pending REQUEST does not reserve dates. Browser interaction, live AWS services,
external email and payments were outside this API run.

The local evidence covers the five acceptance criteria in Issue #18. For the project review,
link this report, the API reference and diagrams from the Phase 5 PR. Attach the review outcome
to the relevant cards before marking them Done. This record describes the tested revision only.
