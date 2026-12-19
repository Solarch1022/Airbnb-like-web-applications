"""Exercise REQUEST decisions and calendar releases against isolated DynamoDB tables."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from itertools import count
from threading import Barrier

import pytest
from botocore.exceptions import ReadTimeoutError

from app.models.organisation import OrganisationCreate
from app.models.property import PropertyUpdate
from tests.integration.test_booking_integration import (
    book, booking_context, night_table, organisation_context, property_context, publish, rows,
)


pytestmark = pytest.mark.integration


def submit(guest, pid, start=10, nights=3, key="request"):
    first = date(2099, 1, start)
    return guest.post(f"/properties/{pid}/booking-requests", headers={"Idempotency-Key": key}, json={
        "check_in": first.isoformat(), "check_out": (first + timedelta(days=nights)).isoformat(), "guests": 2,
    })


def pending(guest, pid, **kwargs):
    response = submit(guest, pid, **kwargs)
    assert response.status_code == 201, response.text
    data = response.json()
    assert (data["booking_mode"], data["status"]) == ("REQUEST", "PENDING")
    return "/bookings/" + data["booking_id"]


def allocations(db, settings):
    return {item["night"]["S"]: item["booking_id"]["S"]
            for item in rows(db, settings.dynamodb_property_nights_table_name)}


def race(monkeypatch, dao, first, second):
    # Reach the write with both requests already authorised against the old state.
    barrier = Barrier(2, timeout=10)
    attempts = count()
    original = dao.transition

    def together(*args, **kwargs):
        if next(attempts) < 2:
            barrier.wait()
        return original(*args, **kwargs)

    monkeypatch.setattr(dao, "transition", together)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(client.post, path) for client, path in (first, second)]
        return [future.result() for future in futures]


@pytest.mark.parametrize("second_start,gap,expected", [
    (10, 0, [200, 409]),  # Identical
    (12, 0, [200, 409]),  # Partial overlap
    (13, 0, [200, 200]),  # Adjacent, no preparation
    (13, 1, [200, 409]),  # Only the preparation window conflicts
    (14, 1, [200, 200]),  # Exactly one preparation night
])
def test_competing_approvals(booking_context, property_context, monkeypatch, second_start, gap, expected):
    dao, settings, client = booking_context
    properties, service, org, db, *_ = property_context
    pid = publish(service, org, booking_mode="REQUEST", preparation_nights=gap).property_id
    paths = [pending(client("bob"), pid), pending(client("carol"), pid, start=second_start)]
    before = properties.get_property(org, pid)
    assert not allocations(db, settings)
    admin = client("alice")
    first, second = paths
    results = race(monkeypatch, dao, (admin, first + "/approve"), (client("alice"), second + "/approve"))
    assert sorted(r.status_code for r in results) == expected, [r.text for r in results]
    occupied = {}
    for path, result in zip(paths, results):
        current = admin.get(path).json()
        if result.status_code == 409:
            assert current["status"] == "PENDING"
            continue
        assert current["status"] == result.json()["status"] == "CONFIRMED"
        first = date.fromisoformat(current["check_in"])
        for offset in range(3):
            occupied[(first + timedelta(days=offset)).isoformat()] = current["booking_id"]
    assert allocations(db, settings) == occupied
    saved = properties.get_property(org, pid)
    assert saved.version == before.version + expected.count(200)
    assert saved.has_booking_history


@pytest.mark.parametrize("other_action", ["approve", "reject", "cancel"])
def test_race_on_one_request(booking_context, property_context, monkeypatch, other_action):
    dao, settings, client = booking_context
    _, service, org, db, *_ = property_context
    pid = publish(service, org, booking_mode="REQUEST").property_id
    guest = client("bob")
    path = pending(guest, pid)
    actor = guest if other_action == "cancel" else client("alice")
    approval, other = race(monkeypatch, dao, (client("alice"), path + "/approve"),
                           (actor, path + "/" + other_action))
    current = guest.get(path).json()
    if other_action == "approve":
        assert approval.status_code == other.status_code == 200
        assert current["status"] == "CONFIRMED"
    else:
        # A stale pending withdrawal must never release a newly confirmed stay.
        assert sorted([approval.status_code, other.status_code]) == [200, 409]
        alternative = "REJECTED" if other_action == "reject" else "CANCELLED"
        assert current["status"] == (alternative if other.status_code == 200 else "CONFIRMED")
    expected = 3 if current["status"] == "CONFIRMED" else 0
    assert list(allocations(db, settings).values()) == [current["booking_id"]] * expected


@pytest.mark.parametrize("action,final", [("reject", "REJECTED"), ("cancel", "CANCELLED")])
def test_pending_without_allocation_and_safe_retries(booking_context, property_context, action, final):
    _, settings, client = booking_context
    _, service, org, db, *_ = property_context
    pid = publish(service, org, booking_mode="REQUEST").property_id
    admin, guest = client("alice"), client("bob")
    receipt = submit(guest, pid)
    assert receipt.status_code == 201, receipt.text
    path = "/bookings/" + receipt.json()["booking_id"]
    assert not allocations(db, settings)
    assert guest.get(f"/public/properties/{pid}/availability", params={
        "start_date": "2099-01-10", "end_date": "2099-01-13",
    }).json()["available"]
    actor = admin if action == "reject" else guest
    for _ in range(2):
        result = actor.post(path + "/" + action)
        assert result.status_code == 200 and result.json()["status"] == final
    assert admin.post(path + "/approve").status_code == 409
    replay = submit(guest, pid)
    assert replay.status_code == 200 and replay.json() == receipt.json()
    assert submit(guest, pid, start=11).status_code == 409
    assert guest.get(path).json()["status"] == final
    assert len(rows(db, settings.dynamodb_bookings_table_name)) == 1
    assert not allocations(db, settings)


def test_guest_cannot_self_approve_and_admin_scope_is_local(
    booking_context, property_context, organisation_context,
):
    _, settings, client = booking_context
    _, service, org, db, *_ = property_context
    pid = publish(service, org, booking_mode="REQUEST").property_id
    organisation_context[1].create("carol", OrganisationCreate(name="Other Org"), "other")
    admin, guest, outsider = client("alice"), client("bob"), client("carol")
    assert submit(admin, pid).status_code == 403
    path = pending(guest, pid)
    for action in ("/approve", "/reject"):
        assert guest.post(path + action).status_code in (403, 404)
        assert outsider.post(path + action).status_code in (403, 404)
    assert outsider.get(path).status_code in (403, 404)
    assert outsider.post(path + "/cancel").status_code in (403, 404)
    assert guest.get(path).json()["status"] == "PENDING"
    assert not allocations(db, settings)
    assert admin.post(path + "/approve").status_code == 200
    assert outsider.post(path + "/cancel").status_code in (403, 404)
    assert len(allocations(db, settings)) == 3


@pytest.mark.parametrize("action", ["approve", "reject", "cancel"])
def test_admin_permission_revoked_between_read_and_write(booking_context, property_context, monkeypatch, action):
    dao, settings, client = booking_context
    properties, service, org, db, _, org_tables = property_context
    pid = publish(service, org, booking_mode="REQUEST").property_id
    admin, guest = client("alice"), client("bob")
    path = pending(guest, pid)
    if action == "cancel":
        assert admin.post(path + "/approve").status_code == 200
    before = properties.get_property(org, pid), guest.get(path).json(), allocations(db, settings)
    original = dao.transition

    def demote(*args, **kwargs):
        monkeypatch.setattr(dao, "transition", original)
        db.update_item(
            TableName=org_tables[1], Key={"organisation_id": {"S": org}, "account_id": {"S": "alice"}},
            UpdateExpression="SET #r = :role", ExpressionAttributeNames={"#r": "role"},
            ExpressionAttributeValues={":role": {"S": "member"}},
        )
        return original(*args, **kwargs)

    monkeypatch.setattr(dao, "transition", demote)
    assert admin.post(path + "/" + action).status_code in (403, 404)
    assert (properties.get_property(org, pid), guest.get(path).json(), allocations(db, settings)) == before


def test_old_request_keeps_mode_and_quote_when_host_switches_to_instant(booking_context, property_context):
    _, settings, client = booking_context
    properties, service, org, db, *_ = property_context
    pid = publish(service, org, booking_mode="REQUEST").property_id
    admin, guest = client("alice"), client("bob")
    path = pending(guest, pid)
    latest = properties.get_property(org, pid)
    service.update(latest, "alice", PropertyUpdate(
        expected_version=latest.version, booking_mode="INSTANT", price_per_night="180",
    ))
    assert not allocations(db, settings)
    assert guest.get(path).json()["status"] == "PENDING"
    result = admin.post(path + "/approve")
    assert result.status_code == 200, result.text
    assert result.json()["booking_mode"] == "REQUEST"
    assert result.json()["total_price"] == "361.50"
    assert book(client("carol"), pid).status_code == 409


@pytest.mark.parametrize("mode", ["REQUEST", "INSTANT"])
def test_release_ninety_nights_and_retry_after_rebooking(booking_context, property_context, monkeypatch, mode):
    dao, settings, client = booking_context
    properties, service, org, db, *_ = property_context
    pid = publish(service, org, booking_mode=mode, max_nights=90, preparation_nights=7).property_id
    admin = client("alice")

    def confirm(guest):
        if mode == "REQUEST":
            path = pending(guest, pid, start=1, nights=90)
            response = admin.post(path + "/approve")
            assert response.status_code == 200, response.text
        else:
            response = book(guest, pid, start=1, nights=90)
            assert response.status_code == 201, response.text
        return response.json()["booking_id"]

    original = confirm(client("bob"))
    version = properties.get_property(org, pid).version
    assert list(allocations(db, settings).values()) == [original] * 90
    path = f"/bookings/{original}/cancel"
    for result in race(monkeypatch, dao, (client("bob"), path), (admin, path)):
        assert result.status_code == 200 and result.json()["status"] == "CANCELLED"
    assert not allocations(db, settings)
    after = properties.get_property(org, pid)
    assert after.has_booking_history and after.version == version + 1
    available = admin.get(f"/public/properties/{pid}/availability", params={
        "start_date": "2099-01-01", "end_date": "2099-04-08",
    })
    assert available.json()["unavailable_dates"] == []
    replacement = confirm(client("carol"))
    assert replacement != original
    assert client("bob").post(path).status_code == 200
    assert list(allocations(db, settings).values()) == [replacement] * 90


def test_release_ownership_failure_rolls_back_every_delete(booking_context, property_context):
    _, settings, client = booking_context
    properties, service, org, db, *_ = property_context
    pid = publish(service, org).property_id
    guest = client("bob")
    booking_id = book(guest, pid).json()["booking_id"]
    path = f"/bookings/{booking_id}"
    # Corrupt only the final night in this isolated table. The first two cannot be released.
    db.put_item(TableName=settings.dynamodb_property_nights_table_name, Item={
        "property_id": {"S": pid}, "night": {"S": "2099-01-12"}, "booking_id": {"S": "another-stay"},
    })
    before = properties.get_property(org, pid)
    result = guest.post(path + "/cancel")
    assert result.status_code == 409, result.text
    assert guest.get(path).json()["status"] == "CONFIRMED"
    assert properties.get_property(org, pid) == before
    assert allocations(db, settings) == {
        "2099-01-10": booking_id, "2099-01-11": booking_id, "2099-01-12": "another-stay",
    }


def test_stale_withdrawal_cannot_cancel_approved_request(booking_context, property_context):
    _, settings, client = booking_context
    _, service, org, db, *_ = property_context
    pid = publish(service, org, booking_mode="REQUEST").property_id
    admin, guest = client("alice"), client("bob")
    path = pending(guest, pid)
    assert admin.post(path + "/approve").status_code == 200
    assert guest.post(path + "/cancel", json={"expected_status": "PENDING"}).status_code == 409
    assert guest.get(path).json()["status"] == "CONFIRMED"
    assert len(allocations(db, settings)) == 3


def test_pending_approval_loses_to_new_instant_booking(booking_context, property_context, monkeypatch):
    dao, settings, client = booking_context
    properties, service, org, db, *_ = property_context
    active = publish(service, org, booking_mode="REQUEST")
    guest = client("bob")
    path = pending(guest, active.property_id)
    latest = properties.get_property(org, active.property_id)
    service.update(latest, "alice", PropertyUpdate(expected_version=latest.version, booking_mode="INSTANT"))
    write = dao.transition

    def competing_instant(*args, **kwargs):
        monkeypatch.setattr(dao, "transition", write)
        winner = book(client("carol"), active.property_id, start=12)
        assert winner.status_code == 201
        return write(*args, **kwargs)

    monkeypatch.setattr(dao, "transition", competing_instant)
    assert client("alice").post(path + "/approve").status_code == 409
    assert guest.get(path).json()["status"] == "PENDING"
    assert set(allocations(db, settings)) == {"2099-01-12", "2099-01-13", "2099-01-14"}
    assert guest.post(path + "/cancel").status_code == 200
    assert len(allocations(db, settings)) == 3


@pytest.mark.parametrize("mode,send", [("INSTANT", book), ("REQUEST", submit)])
def test_archive_preserves_future_stay_until_guest_cancels(booking_context, property_context, mode, send):
    _, settings, client = booking_context
    properties, service, org, db, *_ = property_context
    pid = publish(service, org, booking_mode=mode).property_id
    admin, guest = client("alice"), client("bob")
    created = send(guest, pid)
    assert created.status_code == 201
    booking_id = created.json()["booking_id"]
    path = f"/bookings/{booking_id}"
    if mode == "REQUEST":
        assert admin.post(path + "/approve").status_code == 200
    confirmed = guest.get(path).json()
    assert confirmed["status"] == "CONFIRMED"
    expected = {f"2099-01-{day}": booking_id for day in (10, 11, 12)}
    assert allocations(db, settings) == expected

    listing = f"/properties/{pid}"
    current = properties.get_property(org, pid)
    archived = admin.delete(listing, params={"expected_version": current.version})
    assert archived.status_code == 200 and archived.json()["status"] == "ARCHIVED"
    assert guest.get("/public" + listing).status_code == 404
    assert send(client("carol"), pid, start=20).status_code == 404
    version = archived.json()["version"]
    assert admin.delete(listing + "/draft", params={"expected_version": version}).status_code == 409
    assert guest.get(path).json() == confirmed
    assert allocations(db, settings) == expected

    assert guest.post(path + "/cancel", json={"expected_status": "CONFIRMED"}).status_code == 200
    assert guest.get(path).json() == {**confirmed, "status": "CANCELLED"}
    assert not allocations(db, settings)
    history = properties.get_property(org, pid)
    assert history.status == "ARCHIVED" and history.has_booking_history
    assert admin.delete(listing + "/draft", params={"expected_version": history.version}).status_code == 409


def timeout_on_transaction(monkeypatch, db, committed):
    """Simulate the API losing the database response before or after a real write."""
    write = db.transact_write_items

    def timeout(**kwargs):
        if committed:
            write(**kwargs)
        raise ReadTimeoutError(endpoint_url=db.meta.endpoint_url)

    monkeypatch.setattr(db, "transact_write_items", timeout)


@pytest.mark.parametrize("committed", [False, True], ids=["before-write", "after-commit"])
@pytest.mark.parametrize("mode,send,status", [
    ("INSTANT", book, "CONFIRMED"),
    ("REQUEST", submit, "PENDING"),
])
def test_submission_timeout_recovery(booking_context, property_context, monkeypatch, committed, mode, send, status):
    dao, settings, client = booking_context
    properties, service, org, db, *_ = property_context
    active = publish(service, org, booking_mode=mode, preparation_nights=0)
    pid, guest = active.property_id, client("bob")

    with monkeypatch.context() as patch:
        timeout_on_transaction(patch, db, committed)
        failed = send(guest, pid, key="same-intent")
    assert failed.status_code == 503 and failed.headers["retry-after"] == "1"

    # A 503 alone cannot tell the caller whether the original transaction committed.
    bookings = rows(db, settings.dynamodb_bookings_table_name)
    receipts = rows(db, settings.dynamodb_booking_requests_table_name)
    assert len(bookings) == len(receipts) == int(committed)
    allocated = committed and mode == "INSTANT"
    assert properties.get_property(org, pid).version == active.version + int(allocated)
    assert len(allocations(db, settings)) == (3 if allocated else 0)

    retry = send(guest, pid, key="same-intent")
    assert retry.status_code == (200 if committed else 201)
    result = retry.json()
    assert result["status"] == status
    if committed:
        assert result["booking_id"] == bookings[0]["booking_id"]["S"]
        assert rows(db, settings.dynamodb_booking_requests_table_name) == receipts
    assert len(rows(db, settings.dynamodb_bookings_table_name)) == 1
    receipt, = rows(db, settings.dynamodb_booking_requests_table_name)
    assert dao.get_request(receipt["request_id"]["S"])["confirmation"] == result
    expected = {f"2099-01-{day}": result["booking_id"] for day in (10, 11, 12)}
    assert allocations(db, settings) == (expected if mode == "INSTANT" else {})
    assert properties.get_property(org, pid).version == active.version + int(mode == "INSTANT")


@pytest.mark.parametrize("committed", [False, True], ids=["before-write", "after-commit"])
@pytest.mark.parametrize("source,action,target", [
    ("PENDING", "approve", "CONFIRMED"),
    ("PENDING", "reject", "REJECTED"),
    ("PENDING", "cancel", "CANCELLED"),
    ("CONFIRMED", "cancel", "CANCELLED"),
])
def test_action_timeout_recovery(booking_context, property_context, monkeypatch, committed, source, action, target):
    _, settings, client = booking_context
    properties, service, org, db, *_ = property_context
    pid = publish(service, org, booking_mode="REQUEST").property_id
    admin, guest = client("alice"), client("bob")
    path = pending(guest, pid)
    if source == "CONFIRMED":
        assert admin.post(path + "/approve").status_code == 200
    before = properties.get_property(org, pid)
    original = guest.get(path).json()
    actor = guest if action == "cancel" else admin
    payload = {"expected_status": source} if action == "cancel" else {}
    expected = {f"2099-01-{day}": original["booking_id"] for day in (10, 11, 12)}

    def check_state(status):
        assert guest.get(path).json() == {**original, "status": status}
        assert allocations(db, settings) == (expected if status == "CONFIRMED" else {})
        occupancy_changed = (source == "CONFIRMED") != (status == "CONFIRMED")
        assert properties.get_property(org, pid).version == before.version + int(occupancy_changed)

    with monkeypatch.context() as patch:
        timeout_on_transaction(patch, db, committed)
        failed = actor.post(path + "/" + action, json=payload)
    assert failed.status_code == 503 and failed.headers["retry-after"] == "1"
    check_state(target if committed else source)

    retry = actor.post(path + "/" + action, json=payload)
    assert retry.status_code == 200 and retry.json() == {**original, "status": target}
    check_state(target)
