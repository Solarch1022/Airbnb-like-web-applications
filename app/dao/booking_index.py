"""Scoped booking history and approval queues for the existing bookings table."""

import base64
from datetime import datetime
import json
from time import monotonic, sleep
from uuid import UUID

from app.dao.account_dao import _from_dynamodb_item
from app.models.booking import Booking


_INDEXES = {
    "guest_id": "guest-created-at-index",
    "organisation_id": "organisation-created-at-index",
}


class BookingCursorError(ValueError):
    pass


def _index(field: str) -> dict:
    return {
        "IndexName": _INDEXES[field],
        "KeySchema": [
            {"AttributeName": field, "KeyType": "HASH"},
            {"AttributeName": "created_at", "KeyType": "RANGE"},
        ],
        "Projection": {"ProjectionType": "KEYS_ONLY"},
    }


def booking_index_schema() -> dict:
    return {
        "AttributeDefinitions": [
            {"AttributeName": key, "AttributeType": "S"}
            for key in ("booking_id", "created_at", *_INDEXES)
        ],
        "GlobalSecondaryIndexes": [_index(field) for field in _INDEXES],
    }


def ensure_booking_indexes(client, table: str) -> None:
    """Add missing indexes one at a time. DynamoDB backfills Phase 3 bookings."""
    for field, name in _INDEXES.items():
        deadline = monotonic() + 120
        requested = False
        while True:
            info = client.describe_table(TableName=table)["Table"]
            existing = {idx["IndexName"]: idx["IndexStatus"] for idx in info.get("GlobalSecondaryIndexes", [])}
            if info["TableStatus"] == "ACTIVE" and existing.get(name) == "ACTIVE":
                break
            if monotonic() >= deadline:
                raise TimeoutError(f"Booking index {name} did not become active")
            if not requested and name not in existing and info["TableStatus"] == "ACTIVE":
                client.update_table(
                    TableName=table,
                    AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"} for key in (field, "created_at")],
                    GlobalSecondaryIndexUpdates=[{"Create": _index(field)}],
                )
                requested = True
            sleep(0.2)


def _start_key(cursor: str, field: str, owner: str, status: str | None) -> dict:
    try:
        if not 1 <= len(cursor) <= 1024:
            raise ValueError()
        parts = json.loads(base64.b64decode(cursor, altchars=b"-_", validate=True))
        if not isinstance(parts, list) or len(parts) != 5 or parts[:3] != [field, owner, status]:
            raise ValueError()
        created_at, booking_id = parts[3:]
        if not isinstance(booking_id, str) or str(UUID(booking_id)) != booking_id:
            raise ValueError()
        if datetime.fromisoformat(created_at).tzinfo is None:
            raise ValueError()
    except (TypeError, ValueError) as exc:
        raise BookingCursorError("Invalid cursor for this booking list") from exc
    # Only the authenticated scope can supply the partition key.
    return {field: {"S": owner}, "created_at": {"S": created_at}, "booking_id": {"S": booking_id}}


def list_bookings(
    client, table: str, *, guest_id: str | None = None, organisation_id: str | None = None,
    status: str | None = None, limit: int = 20, cursor: str | None = None,
) -> tuple[list[Booking], str | None]:
    """Newest first. Status filtering can yield an empty page with a continuation."""
    if guest_id and organisation_id is None:
        field, owner = "guest_id", guest_id
    elif organisation_id and guest_id is None:
        field, owner = "organisation_id", organisation_id
    else:
        raise ValueError("Choose a single booking scope")
    if not 1 <= limit <= 100:
        raise ValueError("Choose a page size from 1 to 100")
    query = {
        "TableName": table, "IndexName": _INDEXES[field],
        "KeyConditionExpression": f"{field} = :owner",
        "ExpressionAttributeValues": {":owner": {"S": owner}},
        "ScanIndexForward": False, "Limit": limit,
    }
    if cursor is not None:
        query["ExclusiveStartKey"] = _start_key(cursor, field, owner, status)
    page = client.query(**query)
    keys = [{"booking_id": item["booking_id"]} for item in page["Items"]]
    if not keys:
        return [], None

    # Read current status from the booking itself, preserving the GSI order.
    batch = client.batch_get_item(RequestItems={table: {"Keys": keys, "ConsistentRead": True}})
    rows = batch.get("Responses", {}).get(table, [])
    for key in batch.get("UnprocessedKeys", {}).get(table, {}).get("Keys", []):
        item = client.get_item(TableName=table, Key=key, ConsistentRead=True).get("Item")
        if item:
            rows.append(item)
    by_id = {row["booking_id"]["S"]: row for row in rows}
    bookings = []
    for key in keys:
        row = by_id.get(key["booking_id"]["S"])
        if row and row[field]["S"] == owner and (status is None or row["status"]["S"] == status):
            bookings.append(Booking.model_validate(_from_dynamodb_item(row)))
    next_cursor = None
    if last := page.get("LastEvaluatedKey"):
        parts = [field, owner, status, last["created_at"]["S"], last["booking_id"]["S"]]
        next_cursor = base64.urlsafe_b64encode(json.dumps(parts).encode()).decode()
    return bookings, next_cursor
