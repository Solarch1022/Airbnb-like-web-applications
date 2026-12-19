"""Conditional booking changes and property-night ownership in DynamoDB."""

from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any

import boto3
from botocore.exceptions import ClientError

from app.core.config import Settings, get_settings
from app.dao.account_dao import _from_dynamodb_item, _to_dynamodb_item
from app.dao.booking_index import booking_index_schema, ensure_booking_indexes, list_bookings
from app.models.booking import Booking, BookingTarget


class GuestPermissionLost(Exception):
    pass


class OrganisationInactive(Exception):
    pass


class NightAlreadyAllocated(Exception):
    pass


class NightOwnershipConflict(Exception):
    pass


class ConcurrentWrite(Exception):
    """Re-read the request, listing and calendar before trying a new transaction."""


def _active_check(table: str, key: dict) -> dict:
    return {"ConditionCheck": {
        "TableName": table, "Key": _to_dynamodb_item(key),
        "ConditionExpression": "#status = :active",
        "ExpressionAttributeNames": {"#status": "status"},
        "ExpressionAttributeValues": {":active": {"S": "active"}},
    }}


def _insert(table: str, key: str, data: dict) -> dict:
    return {"Put": {
        "TableName": table, "Item": _to_dynamodb_item(data),
        "ConditionExpression": "attribute_not_exists(#key)",
        "ExpressionAttributeNames": {"#key": key},
    }}


class BookingDAO:
    def __init__(self, client: Any, settings: Settings) -> None:
        self._client = client
        self._settings = settings

    def ensure_tables(self) -> None:
        for table, key in (
            (self._settings.dynamodb_bookings_table_name, "booking_id"),
            (self._settings.dynamodb_booking_requests_table_name, "request_id"),
        ):
            try:
                self._client.describe_table(TableName=table)
                continue
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                    raise
            self._client.create_table(
                TableName=table,
                KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                BillingMode="PAY_PER_REQUEST",
                **(booking_index_schema() if key == "booking_id" else {
                    "AttributeDefinitions": [{"AttributeName": key, "AttributeType": "S"}],
                }),
            )
            self._client.get_waiter("table_exists").wait(TableName=table)

        ensure_booking_indexes(self._client, self._settings.dynamodb_bookings_table_name)

    def get_booking(self, booking_id: str) -> Booking | None:
        item = self._client.get_item(
            TableName=self._settings.dynamodb_bookings_table_name,
            Key={"booking_id": {"S": booking_id}}, ConsistentRead=True,
        ).get("Item")
        return Booking.model_validate(_from_dynamodb_item(item)) if item else None

    def list_bookings(
        self, *, guest_id: str | None = None, organisation_id: str | None = None,
        status: str | None = None, limit: int = 20, cursor: str | None = None,
    ) -> tuple[list[Booking], str | None]:
        return list_bookings(
            self._client, self._settings.dynamodb_bookings_table_name, guest_id=guest_id,
            organisation_id=organisation_id, status=status, limit=limit, cursor=cursor,
        )

    def get_request(self, request_id: str) -> dict | None:
        item = self._client.get_item(
            TableName=self._settings.dynamodb_booking_requests_table_name,
            Key={"request_id": {"S": request_id}}, ConsistentRead=True,
        ).get("Item")
        return _from_dynamodb_item(item) if item else None

    def _membership(self, user: str, org: str, *, admin: bool) -> dict:
        # New guests may be ordinary members, inactive members or outside the org.
        condition = ("#status = :state AND #role = :role" if admin else
                     "attribute_not_exists(account_id) OR #status = :state OR #role = :role")
        return {"ConditionCheck": {
            "TableName": self._settings.dynamodb_memberships_table_name,
            "Key": _to_dynamodb_item({"account_id": user, "organisation_id": org}),
            "ConditionExpression": condition,
            "ExpressionAttributeNames": {"#status": "status", "#role": "role"},
            "ExpressionAttributeValues": _to_dynamodb_item({
                ":state": "active" if admin else "inactive", ":role": "admin" if admin else "member",
            }),
        }}

    def _property_guard(
        self, booking: Booking, version: int | None, *, creating: bool = False,
    ) -> dict:
        """A pending request checks the property. Only occupancy changes advance its version."""
        names = {"#version": "version"}
        values = {}
        if version is None:
            # A confirmed stay can still be cancelled after the property goes offline.
            condition = "attribute_exists(#version)"
        else:
            names["#status"] = "status"
            values.update({":version": version, ":active": "ACTIVE"})
            condition = "#version = :version AND #status = :active"
            if creating:
                condition += " AND booking_mode = :mode"
                values[":mode"] = booking.booking_mode
        pending = creating and booking.status == "PENDING"
        guard = {
            "TableName": self._settings.dynamodb_properties_table_name,
            "Key": _to_dynamodb_item({"organisation_id": booking.organisation_id, "property_id": booking.property_id}),
            "ExpressionAttributeNames": names,
            "ConditionExpression": condition,
        }
        if not pending:
            guard["UpdateExpression"] = "SET #version = #version + :one, has_booking_history = :yes, updated_at = :now"
            values.update({":one": 1, ":yes": True, ":now": datetime.now(timezone.utc)})
        guard["ExpressionAttributeValues"] = _to_dynamodb_item(values)
        return {"ConditionCheck" if pending else "Update": guard}

    def _nights(self, booking: Booking, *, release: bool = False) -> list[dict]:
        table = self._settings.dynamodb_property_nights_table_name
        if not 1 <= booking.nights <= 90 or (booking.check_out - booking.check_in).days != booking.nights:
            raise ValueError("Invalid booking transaction length")
        actions = []
        for offset in range(booking.nights):
            key = {"property_id": booking.property_id, "night": (booking.check_in + timedelta(days=offset)).isoformat()}
            if release:
                actions.append({"Delete": {
                    "TableName": table, "Key": _to_dynamodb_item(key),
                    "ConditionExpression": "booking_id = :owner",
                    "ExpressionAttributeValues": {":owner": {"S": booking.booking_id}},
                }})
            else:
                actions.append(_insert(table, "property_id", {**key, "booking_id": booking.booking_id}))
        return actions

    def create_booking(
        self, booking: Booking, expected_version: int, request_id: str, fingerprint: str,
    ) -> None:
        tables = self._settings
        org, guest = booking.organisation_id, booking.guest_id
        # Preserve the original response for retries, independently of later status transitions.
        checks = [
            _active_check(tables.dynamodb_accounts_table_name, {"id": guest}),
            _active_check(tables.dynamodb_organisations_table_name, {"organisation_id": org}),
            self._membership(guest, org, admin=False),
        ]
        writes = [
            self._property_guard(booking, expected_version, creating=True),
            _insert(tables.dynamodb_bookings_table_name, "booking_id", booking.model_dump(mode="json")),
            _insert(tables.dynamodb_booking_requests_table_name, "request_id", {
                "request_id": request_id, "guest_id": guest, "fingerprint": fingerprint,
                "confirmation": booking.receipt().model_dump(mode="json"),
            }),
        ]
        nights = self._nights(booking) if booking.status == "CONFIRMED" else []
        self._write(checks, writes, nights)

    def transition(
        self, booking: Booking, target: BookingTarget, actor_id: str, *, expected_version: int | None = None,
    ) -> None:
        """Condition the state change on the same booking used to authorise the caller."""
        tables = self._settings
        org, guest = booking.organisation_id, booking.guest_id
        checks = [_active_check(tables.dynamodb_accounts_table_name, {"id": actor_id})]
        if actor_id != guest:
            checks.extend([
                _active_check(tables.dynamodb_organisations_table_name, {"organisation_id": org}),
                self._membership(actor_id, org, admin=True),
            ])
        elif target != "CANCELLED":
            raise GuestPermissionLost()

        writes = [{"Update": {
            "TableName": tables.dynamodb_bookings_table_name,
            "Key": {"booking_id": {"S": booking.booking_id}},
            "ConditionExpression": (
                "#status = :source AND booking_mode = :mode AND organisation_id = :org AND guest_id = :guest "
                "AND property_id = :property AND check_in = :start AND check_out = :end"
            ),
            "UpdateExpression": "SET #status = :target, updated_by = :actor, updated_at = :now",
            "ExpressionAttributeNames": {"#status": "status"},
            "ExpressionAttributeValues": _to_dynamodb_item({
                ":source": booking.status, ":mode": booking.booking_mode, ":target": target,
                ":org": org, ":guest": guest, ":actor": actor_id, ":property": booking.property_id,
                ":start": booking.check_in.isoformat(), ":end": booking.check_out.isoformat(),
                ":now": datetime.now(timezone.utc),
            }),
        }}]
        nights = []
        if target == "CONFIRMED":
            if expected_version is None:
                raise ValueError("Approval requires a calendar version")
            checks.extend([
                _active_check(tables.dynamodb_accounts_table_name, {"id": guest}),
                self._membership(guest, org, admin=False),
            ])
            writes.append(self._property_guard(booking, expected_version))
            nights = self._nights(booking)
        elif target == "CANCELLED" and booking.status == "CONFIRMED":
            writes.append(self._property_guard(booking, None))
            nights = self._nights(booking, release=True)
        self._write(checks, writes, nights, release=target == "CANCELLED")

    def _write(self, checks: list, writes: list, nights: list, *, release: bool = False) -> None:
        actions = checks + writes + nights
        if len(actions) > 100:
            raise ValueError("Invalid booking transaction length")
        try:
            self._client.transact_write_items(TransactItems=actions)
        except ClientError as exc:
            code = exc.response["Error"]["Code"]
            if code in ("TransactionConflictException", "TransactionInProgressException"):
                raise ConcurrentWrite() from exc
            if code != "TransactionCanceledException":
                raise
            reasons = [reason.get("Code", "None") for reason in exc.response.get("CancellationReasons", [])]
            if any(reason not in ("None", "ConditionalCheckFailed", "TransactionConflict") for reason in reasons):
                raise
            # DynamoDB lists the cancellation reasons in transaction action order.
            failed = {i for i, reason in enumerate(reasons) if reason == "ConditionalCheckFailed"}
            for i in failed:
                if i < len(checks):
                    if checks[i]["ConditionCheck"]["TableName"] == self._settings.dynamodb_organisations_table_name:
                        raise OrganisationInactive() from exc
                    raise GuestPermissionLost() from exc
            if any(i >= len(checks) + len(writes) for i in failed):
                if release:
                    raise NightOwnershipConflict() from exc
                raise NightAlreadyAllocated() from exc
            # A version race can be another booking on unrelated dates.
            raise ConcurrentWrite() from exc


@lru_cache
def get_booking_dao() -> BookingDAO:
    settings = get_settings()
    client = boto3.client(
        "dynamodb", region_name=settings.aws_region,
        endpoint_url=settings.dynamodb_endpoint_url,
        aws_access_key_id=settings.aws_access_key_id,
        aws_secret_access_key=settings.aws_secret_access_key,
    )
    return BookingDAO(client, settings)
