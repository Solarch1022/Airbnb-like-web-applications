"""Verify booking history and approval queues in temporary DynamoDB Local tables."""

import base64
import json
from uuid import uuid4

import pytest

from app.dao.account_dao import _to_dynamodb_item
from app.dao.booking_index import BookingCursorError, booking_index_schema, ensure_booking_indexes, list_bookings


@pytest.fixture
def booking_table(ddb_client, request):
    table = "booking_index_test_" + uuid4().hex
    schema = booking_index_schema() if getattr(request, "param", "new") == "new" else {
        "AttributeDefinitions": [{"AttributeName": "booking_id", "AttributeType": "S"}],
    }
    ddb_client.create_table(
        TableName=table, BillingMode="PAY_PER_REQUEST",
        KeySchema=[{"AttributeName": "booking_id", "KeyType": "HASH"}], **schema,
    )
    try:
        ddb_client.get_waiter("table_exists").wait(TableName=table)
        yield table
    finally:
        ddb_client.delete_table(TableName=table)


def save(db, table, guest, org, day, status="CONFIRMED"):
    booking_id = str(uuid4())
    db.put_item(TableName=table, Item=_to_dynamodb_item({
        "booking_id": booking_id, "guest_id": guest, "organisation_id": org,
        "property_id": str(uuid4()), "created_at": f"2026-12-{day:02d}T09:00:00Z",
        "booking_mode": "REQUEST" if status == "PENDING" else "INSTANT", "status": status,
        "check_in": "2099-01-10", "check_out": "2099-01-12", "nights": 2, "guests": 2,
        "timezone": "Australia/Perth", "price_per_night": "100.50", "total_price": "201.00",
        "currency": "AUD", "min_nights": 1, "max_nights": 14, "max_guests": 2, "preparation_nights": 0,
    }))
    return booking_id


@pytest.mark.parametrize("booking_table", ["legacy", "new"], indirect=True)
def test_existing_and_new_bookings_scoped_newest_first(ddb_client, booking_table):
    db, table = ddb_client, booking_table
    first = save(db, table, "bob", "north", 10)
    ensure_booking_indexes(db, table)
    ensure_booking_indexes(db, table)
    second = save(db, table, "bob", "south", 11)
    third = save(db, table, "carol", "north", 12)
    guest, _ = list_bookings(db, table, guest_id="bob")
    host, _ = list_bookings(db, table, organisation_id="north")
    assert [b.booking_id for b in guest] == [second, first]
    assert [b.booking_id for b in host] == [third, first]
    assert list_bookings(db, table, guest_id="unknown") == ([], None)


def test_filter_uses_current_status_and_preserves_cursor_on_empty_pages(ddb_client, booking_table):
    db, table = ddb_client, booking_table
    pending = save(db, table, "bob", "north", 10, "PENDING")
    save(db, table, "carol", "north", 11)
    options = {"organisation_id": "north", "status": "PENDING", "limit": 1}
    results, cursor = list_bookings(db, table, **options)
    assert not results and cursor
    results, _ = list_bookings(db, table, cursor=cursor, **options)
    assert [b.booking_id for b in results] == [pending]
    db.update_item(
        TableName=table, Key={"booking_id": {"S": pending}}, UpdateExpression="SET #status = :new",
        ExpressionAttributeNames={"#status": "status"}, ExpressionAttributeValues={":new": {"S": "CONFIRMED"}},
    )
    results, _ = list_bookings(db, table, cursor=cursor, **options)
    assert not results


def test_cursor_cannot_change_scope_filter_or_supply_dynamodb_keys(ddb_client, booking_table):
    db, table = ddb_client, booking_table
    ids = {save(db, table, "bob", "north", 10) for _ in range(2)}
    first, cursor = list_bookings(db, table, guest_id="bob", limit=1)
    assert cursor
    second, _ = list_bookings(db, table, guest_id="bob", cursor=cursor)
    assert {b.booking_id for b in first + second} == ids
    for other in ({"guest_id": "carol"}, {"organisation_id": "bob"}, {"guest_id": "bob", "status": "PENDING"}):
        with pytest.raises(BookingCursorError):
            list_bookings(db, table, cursor=cursor, **other)
    parts = json.loads(base64.urlsafe_b64decode(cursor))
    parts[-1] = {"S": "malformed"}
    for invalid in ("", "bad cursor", base64.urlsafe_b64encode(json.dumps(parts).encode()).decode()):
        with pytest.raises(BookingCursorError):
            list_bookings(db, table, guest_id="bob", cursor=invalid)
    for invalid in ({}, {"guest_id": "bob", "organisation_id": "north"}):
        with pytest.raises(ValueError):
            list_bookings(db, table, **invalid)
