"""Read confirmed room nights from the same keys used for atomic booking."""

from datetime import date
from functools import lru_cache
from typing import Any

import boto3
from botocore.exceptions import ClientError

from app.core.config import get_settings


class PropertyNightDAO:
    def __init__(self, client: Any, table_name: str) -> None:
        self._client = client
        self._table_name = table_name

    def occupied_nights(self, property_id: str, first: date, last: date) -> set[date]:
        """Query an inclusive range of ISO dates, including any preparation window."""
        pages = self._client.get_paginator("query").paginate(
            TableName=self._table_name,
            ConsistentRead=True,
            KeyConditionExpression="property_id = :id AND #night BETWEEN :first AND :last",
            ExpressionAttributeNames={"#night": "night"},
            ExpressionAttributeValues={
                ":id": {"S": property_id},
                ":first": {"S": first.isoformat()},
                ":last": {"S": last.isoformat()},
            },
            ProjectionExpression="#night",
        )
        return {date.fromisoformat(item["night"]["S"]) for page in pages for item in page["Items"]}

    def ensure_table(self) -> None:
        try:
            self._client.describe_table(TableName=self._table_name)
            return
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise
        self._client.create_table(
            TableName=self._table_name,
            KeySchema=[
                {"AttributeName": "property_id", "KeyType": "HASH"},
                {"AttributeName": "night", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "property_id", "AttributeType": "S"},
                {"AttributeName": "night", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        self._client.get_waiter("table_exists").wait(TableName=self._table_name)


@lru_cache
def get_property_night_dao() -> PropertyNightDAO:
    settings = get_settings()
    client = boto3.client(
        "dynamodb", region_name=settings.aws_region,
        endpoint_url=settings.dynamodb_endpoint_url,
        aws_access_key_id=settings.aws_access_key_id,
        aws_secret_access_key=settings.aws_secret_access_key,
    )
    return PropertyNightDAO(client, settings.dynamodb_property_nights_table_name)
