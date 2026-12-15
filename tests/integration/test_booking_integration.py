"""Check competing HTTP requests against isolated DynamoDB Local tables."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from itertools import count
from threading import Barrier
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.core.config import Settings, get_settings
from app.dao.booking_dao import BookingDAO, get_booking_dao
from app.dao.organisation_dao import get_organisation_dao
from app.dao.property_night_dao import get_property_night_dao
from app.dependencies.auth import require_authenticated_user
from app.main import create_app
from app.models.auth import CurrentUser
from app.models.organisation import OrganisationCreate
from app.models.property import PropertyCreate, PropertyUpdate
from app.services.property_service import PropertyConflictError, get_property_service
from tests.integration.test_availability_integration import night_table
from tests.integration.test_organisations_integration import organisation_context
from tests.integration.test_properties_integration import property_context
from tests.test_property_provisioning import complete_payload


pytestmark = pytest.mark.integration


@pytest.fixture
def booking_context(property_context, organisation_context, night_table):
    _, properties, _, db, tables, org_tables = property_context
    calendar, nights = night_table
    prefix = "booking_test_" + uuid4().hex
    settings = Settings(
        _env_file=None, default_property_timezone="Australia/Perth",
        dynamodb_bookings_table_name=prefix + "_bookings",
        dynamodb_booking_requests_table_name=prefix + "_requests",
        dynamodb_property_nights_table_name=nights,
        dynamodb_properties_table_name=tables[0],
        dynamodb_organisations_table_name=org_tables[0],
        dynamodb_memberships_table_name=org_tables[1],
        dynamodb_accounts_table_name=org_tables[3],
    )
    dao = BookingDAO(db, settings)
    for guest in ("bob", "carol"):
        db.put_item(TableName=org_tables[3], Item={"id": {"S": guest}, "status": {"S": "active"}})

    def client_as(account_id):
        # Give each concurrent caller its own identity without mutating a shared override.
        app = create_app()
        app.dependency_overrides[get_settings] = lambda: settings
        app.dependency_overrides[get_property_service] = lambda: properties
        app.dependency_overrides[get_organisation_dao] = lambda: organisation_context[0]
        app.dependency_overrides[get_property_night_dao] = lambda: calendar
        app.dependency_overrides[get_booking_dao] = lambda: dao
        app.dependency_overrides[require_authenticated_user] = lambda: CurrentUser(
            account_id=account_id, session_id="test-session",
        )
        return TestClient(app)

    try:
        dao.ensure_tables()
        dao.ensure_tables()
        yield dao, settings, client_as
    finally:
        for table in (settings.dynamodb_bookings_table_name, settings.dynamodb_booking_requests_table_name):
            try:
                db.delete_table(TableName=table)
            except db.exceptions.ResourceNotFoundException:
                pass


def publish(properties, org, **changes):
    payload = dict(complete_payload("INSTANT"), **changes)
    draft = properties.create(org, "alice", PropertyCreate(**payload), "new")
    return properties.publish(draft, "alice", draft.version)


def book(client, property_id, start=10, nights=3, key="stay", **changes):
    day = date(2099, 1, start)
    payload = dict(check_in=day.isoformat(), check_out=(day + timedelta(days=nights)).isoformat(), guests=2)
    return client.post(f"/properties/{property_id}/bookings", headers={"Idempotency-Key": key},
                       json={**payload, **changes})


def rows(db, table):
    return db.scan(TableName=table, ConsistentRead=True)["Items"]


@pytest.mark.parametrize("other_guest,second_start,gap,statuses", [
    ("carol", 10, 0, [201, 409]),  # Identical dates, different guests
    ("carol", 12, 0, [201, 409]),  # Partial overlap
    ("carol", 13, 0, [201, 201]),  # Same-day turnover
    ("carol", 13, 1, [201, 409]),  # Only preparation conflicts
    ("carol", 14, 1, [201, 201]),  # Exact preparation gap
    ("bob", 10, 0, [200, 201]),    # Same caller and idempotency key
])
def test_concurrent_confirmations(booking_context, property_context, monkeypatch, other_guest, second_start, gap, statuses):
    dao, settings, client_as = booking_context
    properties_dao, properties, org, db, *_ = property_context
    active = publish(properties, org, preparation_nights=gap)
    clients = [client_as("bob"), client_as(other_guest)]
    barrier = Barrier(2, timeout=10)
    attempts = count()
    write = dao.create_booking

    def race(*args, **kwargs):
        # Both contenders have passed the availability check against the same version.
        if next(attempts) < 2:
            barrier.wait()
        return write(*args, **kwargs)

    monkeypatch.setattr(dao, "create_booking", race)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(book, client, active.property_id, start)
                   for client, start in zip(clients, (10, second_start))]
        results = [f.result() for f in futures]

    assert sorted(r.status_code for r in results) == statuses, [r.text for r in results]
    winners = [r.json() for r in results if r.status_code == 201]
    if other_guest == "bob":
        assert results[0].json() == results[1].json()
    expected = {}
    for booking in winners:
        assert booking["status"] == "CONFIRMED"
        for i in range(3):
            day = date.fromisoformat(booking["check_in"]) + timedelta(days=i)
            expected[day.isoformat()] = booking["booking_id"]
    bookings = rows(db, settings.dynamodb_bookings_table_name)
    assert {b["booking_id"]["S"] for b in bookings} == {b["booking_id"] for b in winners}
    assert len(rows(db, settings.dynamodb_booking_requests_table_name)) == len(winners)
    nights = rows(db, settings.dynamodb_property_nights_table_name)
    assert {n["night"]["S"]: n["booking_id"]["S"] for n in nights} == expected
    saved = properties_dao.get_property(org, active.property_id)
    assert saved.has_booking_history and saved.version == active.version + len(winners)


@pytest.mark.parametrize("change,status", [
    ("occupied", 409), ("price", 409), ("guest", 403), ("organisation", 404), ("admin", 403),
])
def test_change_after_validation_rolls_back_entire_booking(
    booking_context, property_context, monkeypatch, change, status,
):
    dao, settings, client_as = booking_context
    properties_dao, properties, org, db, _, org_tables = property_context
    active = publish(properties, org)
    existing = {"property_id": {"S": active.property_id}, "night": {"S": "2099-01-12"},
                "booking_id": {"S": "other-booking"}}
    write = dao.create_booking

    def change_then_write(*args, **kwargs):
        monkeypatch.setattr(dao, "create_booking", write)
        if change == "occupied":
            # Force a collision on the last night, independent of property version.
            db.put_item(TableName=settings.dynamodb_property_nights_table_name, Item=existing)
        elif change == "price":
            properties.update(active, "alice", PropertyUpdate(expected_version=active.version, price_per_night="150"))
        elif change == "admin":
            member = db.get_item(TableName=org_tables[1], Key={
                "account_id": {"S": "alice"}, "organisation_id": {"S": org},
            }, ConsistentRead=True)["Item"]
            member["account_id"] = {"S": "bob"}
            db.put_item(TableName=org_tables[1], Item=member)
        else:
            table, key = ((org_tables[3], {"id": {"S": "bob"}}) if change == "guest"
                          else (org_tables[0], {"organisation_id": {"S": org}}))
            db.update_item(TableName=table, Key=key, UpdateExpression="SET #s = :revoked",
                           ExpressionAttributeNames={"#s": "status"},
                           ExpressionAttributeValues={":revoked": {"S": "deactivated" if change == "guest" else "inactive"}})
        return write(*args, **kwargs)

    monkeypatch.setattr(dao, "create_booking", change_then_write)
    response = book(client_as("bob"), active.property_id, expected_total_price="361.50", expected_currency="AUD")
    assert response.status_code == status, response.text
    assert not rows(db, settings.dynamodb_bookings_table_name)
    assert not rows(db, settings.dynamodb_booking_requests_table_name)
    assert rows(db, settings.dynamodb_property_nights_table_name) == ([existing] if change == "occupied" else [])
    saved = properties_dao.get_property(org, active.property_id)
    assert not saved.has_booking_history
    assert saved.version == active.version + (change == "price")


def test_member_can_book_and_host_cannot_overwrite_booked_calendar(booking_context, property_context):
    _, settings, client_as = booking_context
    properties_dao, properties, org, db, _, org_tables = property_context
    active = publish(properties, org)
    member = db.get_item(TableName=org_tables[1], Key={
        "account_id": {"S": "alice"}, "organisation_id": {"S": org},
    }, ConsistentRead=True)["Item"]
    member.update(account_id={"S": "bob"}, role={"S": "member"})
    db.put_item(TableName=org_tables[1], Item=member)

    result = book(client_as("bob"), active.property_id)
    assert result.status_code == 201, result.text
    current = properties_dao.get_property(org, active.property_id)
    assert current.has_booking_history and current.version == active.version + 1
    # A host may have left the editor open before the guest booked.
    for view in (active, current):
        with pytest.raises(PropertyConflictError):
            properties.update(view, "alice", PropertyUpdate(
                expected_version=view.version, blocked_dates=[date(2099, 1, 11)],
            ))
    assert properties_dao.get_property(org, active.property_id) == current
    assert len(rows(db, settings.dynamodb_property_nights_table_name)) == 3


def test_full_length_stay_and_idempotent_snapshot(booking_context, property_context, organisation_context):
    _, settings, client_as = booking_context
    properties_dao, properties, org, db, *_ = property_context
    active = publish(properties, org, max_nights=90, preparation_nights=7)
    pid = active.property_id
    # Admin permissions apply only to listings owned by that organisation.
    organisation_context[1].create("bob", OrganisationCreate(name="Other Host"), "other-org")
    guest = client_as("bob")
    assert book(client_as("alice"), pid).status_code == 403
    created = book(guest, pid, start=1, nights=90)
    assert created.status_code == 201, created.text
    assert created.json()["total_price"] == "10845.00"
    assert created.json()["booking_mode"] == "INSTANT"
    assert len(rows(db, settings.dynamodb_property_nights_table_name)) == 90
    availability = guest.get(f"/public/properties/{pid}/availability", params={
        "start_date": "2099-04-07", "end_date": "2099-04-09",
    })
    assert availability.json()["unavailable_dates"] == ["2099-04-07"]
    current = properties_dao.get_property(org, pid)
    properties.update(current, "alice", PropertyUpdate(
        expected_version=current.version, price_per_night="150.00", booking_mode="REQUEST",
    ))
    replay = book(guest, pid, start=1, nights=90)
    assert replay.status_code == 200 and replay.json() == created.json()
    assert book(guest, pid, start=1, nights=90, guests=1).status_code == 409
    snapshot, = rows(db, settings.dynamodb_bookings_table_name)
    assert snapshot["guest_id"]["S"] == "bob" and snapshot["organisation_id"]["S"] == org
    assert snapshot["booking_mode"]["S"] == "INSTANT" and snapshot["price_per_night"]["S"] == "120.50"
    assert snapshot["max_nights"]["N"] == "90" and snapshot["preparation_nights"]["N"] == "7"
