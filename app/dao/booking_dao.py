"""A booking, its request record and every occupied night commit together."""

from datetime import timedelta
from functools import lru_cache
from typing import Any

import boto3
from botocore.exceptions import ClientError

from app.core.config import Settings, get_settings
from app.dao.account_dao import _from_dynamodb_item, _to_dynamodb_item
from app.models.booking import Booking, BookingConfirmation


class GuestPermissionLost(Exception):
    pass


class OrganisationInactive(Exception):
    pass


class NightAlreadyAllocated(Exception):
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
                AttributeDefinitions=[{"AttributeName": key, "AttributeType": "S"}],
                BillingMode="PAY_PER_REQUEST",
            )
            self._client.get_waiter("table_exists").wait(TableName=table)

    def get_request(self, request_id: str) -> dict | None:
        item = self._client.get_item(
            TableName=self._settings.dynamodb_booking_requests_table_name,
            Key={"request_id": {"S": request_id}}, ConsistentRead=True,
        ).get("Item")
        return _from_dynamodb_item(item) if item else None

    def create_booking(
        self, booking: Booking, expected_version: int, request_id: str, fingerprint: str,
    ) -> None:
        tables = self._settings
        org = booking.organisation_id
        guest = booking.guest_id
        # Keep the response snapshot separate from mutable booking state for replays.
        receipt = booking.model_dump(mode="json", include=set(BookingConfirmation.model_fields))
        actions = [
            _active_check(tables.dynamodb_accounts_table_name, {"id": guest}),
            _active_check(tables.dynamodb_organisations_table_name, {"organisation_id": org}),
            {"ConditionCheck": {
                "TableName": tables.dynamodb_memberships_table_name,
                "Key": _to_dynamodb_item({"account_id": guest, "organisation_id": org}),
                "ConditionExpression": "attribute_not_exists(account_id) OR #status = :inactive OR #role = :member",
                "ExpressionAttributeNames": {"#status": "status", "#role": "role"},
                "ExpressionAttributeValues": {":inactive": {"S": "inactive"}, ":member": {"S": "member"}},
            }},
            # The version covers the adjacent nights read for preparation as well as
            # property edits. Every allocation or release must advance it atomically.
            {"Update": {
                "TableName": tables.dynamodb_properties_table_name,
                "Key": _to_dynamodb_item({"organisation_id": org, "property_id": booking.property_id}),
                "ConditionExpression": "#version = :version AND #status = :active AND booking_mode = :instant",
                "UpdateExpression": "SET #version = #version + :one, has_booking_history = :yes, updated_at = :now",
                "ExpressionAttributeNames": {"#version": "version", "#status": "status"},
                "ExpressionAttributeValues": _to_dynamodb_item({
                    ":version": expected_version, ":active": "ACTIVE", ":instant": "INSTANT",
                    ":one": 1, ":yes": True, ":now": booking.created_at,
                }),
            }},
            _insert(tables.dynamodb_bookings_table_name, "booking_id", booking.model_dump(mode="json")),
            _insert(tables.dynamodb_booking_requests_table_name, "request_id", {
                "request_id": request_id, "guest_id": guest, "fingerprint": fingerprint, "confirmation": receipt,
            }),
        ]
        nights = (booking.check_out - booking.check_in).days
        first_night = len(actions)
        if nights != booking.nights or nights < 1 or nights + first_night > 100:
            raise ValueError("Invalid booking transaction length")
        for offset in range(nights):
            actions.append(_insert(tables.dynamodb_property_nights_table_name, "property_id", {
                "property_id": booking.property_id, "night": (booking.check_in + timedelta(days=offset)).isoformat(),
                "booking_id": booking.booking_id,
            }))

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
            if failed.intersection({0, 2}):
                raise GuestPermissionLost() from exc
            if 1 in failed:
                raise OrganisationInactive() from exc
            if any(i >= first_night for i in failed):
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
