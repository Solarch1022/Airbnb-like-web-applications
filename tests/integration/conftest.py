"""Fixtures for integration tests that run against DynamoDB Local (Docker).

These tests require the DynamoDB Local container to be running:

    docker compose up -d dynamodb-local

The endpoint defaults to http://localhost:8000 and can be overridden with the
``DYNAMODB_ENDPOINT_URL`` environment variable. If the endpoint is not
reachable, the integration tests are skipped (so the default ``pytest`` run
stays green without Docker).
"""

from __future__ import annotations

import os
import socket
from secrets import token_urlsafe
from urllib.parse import urlparse
from uuid import uuid4

import boto3
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, get_settings
from app.dao.account_dao import get_account_dao
from app.dao.booking_dao import get_booking_dao
from app.dao.complete_signup_transaction_dao import get_complete_signup_transaction_dao
from app.dao.item_dao import ItemDAO, get_item_dao
from app.dao.organisation_dao import get_organisation_dao
from app.dao.otp_verification_dao import get_otp_verification_dao
from app.dao.property_dao import get_property_dao
from app.dao.property_night_dao import get_property_night_dao
from app.dao.registration_token_dao import get_registration_token_dao
from app.dao.session_dao import get_session_dao
from app.dao.signup_transaction_dao import get_signup_transaction_dao
from app.main import create_app
from app.services.email_service import get_email_service
from app.services.token_service import get_token_service
from scripts.phase5_local import Inbox, LOCAL_ENDPOINTS, require_local

ENDPOINT_URL = os.getenv("DYNAMODB_ENDPOINT_URL", "http://localhost:8000")
TABLE_NAME = "items_integration"
REGION = "us-east-1"


def _endpoint_reachable(url: str) -> bool:
    parsed = urlparse(url)
    host = parsed.hostname or "localhost"
    port = parsed.port or 8000
    try:
        with socket.create_connection((host, port), timeout=1):
            return True
    except OSError:
        return False


def pytest_collection_modifyitems(items) -> None:
    """Auto-mark every test in this package as ``integration``."""
    for item in items:
        if "tests/integration/" in item.nodeid or "tests\\integration\\" in item.nodeid:
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def _require_dynamodb() -> None:
    if not _endpoint_reachable(ENDPOINT_URL):
        pytest.skip(
            f"DynamoDB Local not reachable at {ENDPOINT_URL}. "
            "Run: docker compose up -d dynamodb-local"
        )


@pytest.fixture
def ddb_client(_require_dynamodb: None):
    """Real boto3 client pointed at DynamoDB Local."""
    return boto3.client(
        "dynamodb",
        region_name=REGION,
        endpoint_url=ENDPOINT_URL,
        aws_access_key_id="local",
        aws_secret_access_key="local",
    )


@pytest.fixture
def dao(ddb_client) -> ItemDAO:
    """A real ItemDAO with a fresh, empty table for each test."""
    dao = ItemDAO(client=ddb_client, table_name=TABLE_NAME)
    # Start from a clean slate: drop the table if it lingers, then recreate.
    try:
        ddb_client.delete_table(TableName=TABLE_NAME)
        ddb_client.get_waiter("table_not_exists").wait(TableName=TABLE_NAME)
    except ddb_client.exceptions.ResourceNotFoundException:
        pass
    dao.ensure_table()
    yield dao
    # Teardown: remove the table so tests remain isolated.
    try:
        ddb_client.delete_table(TableName=TABLE_NAME)
    except ddb_client.exceptions.ResourceNotFoundException:
        pass


@pytest.fixture
def client(dao: ItemDAO) -> TestClient:
    """TestClient wired to the real DynamoDB-Local-backed DAO."""
    app = create_app()
    app.dependency_overrides[get_item_dao] = lambda: dao
    return TestClient(app)


def _reset_dependencies():
    # FastAPI dependencies cache settings and table names across app instances.
    for factory in (
        get_settings, get_token_service, get_item_dao, get_account_dao,
        get_signup_transaction_dao, get_complete_signup_transaction_dao,
        get_otp_verification_dao, get_session_dao, get_registration_token_dao,
        get_organisation_dao, get_property_dao, get_property_night_dao, get_booking_dao,
    ):
        factory.cache_clear()


@pytest.fixture
def local_api(ddb_client, monkeypatch):
    """Run the real auth and business dependencies with disposable local tables."""
    endpoint = ddb_client.meta.endpoint_url.rstrip("/")
    if endpoint not in LOCAL_ENDPOINTS:
        pytest.skip("Permission tests require DynamoDB Local on loopback port 8000.")

    prefix = "permission_" + uuid4().hex + "_"
    tables = {
        field: prefix + field for field in Settings.model_fields
        if field.startswith("dynamodb_") and field.endswith("_table_name")
    }
    overrides = {
        **tables, "environment": "test", "auto_create_table": "true", "debug": "false",
        "dynamodb_endpoint_url": endpoint, "aws_region": ddb_client.meta.region_name,
        "aws_access_key_id": "local", "aws_secret_access_key": "local",
        "jwt_secret_key": token_urlsafe(36),
    }
    for key, value in overrides.items():
        monkeypatch.setenv(key.upper(), value)
    _reset_dependencies()
    try:
        cfg = require_local()
        assert all(getattr(cfg, key) == name for key, name in tables.items())
        app = create_app()
        inbox = Inbox()
        app.dependency_overrides[get_email_service] = lambda: inbox
        with TestClient(app) as api:
            yield api, inbox, cfg
    finally:
        _reset_dependencies()
        for name in tables.values():
            try:
                ddb_client.delete_table(TableName=name)
            except ddb_client.exceptions.ResourceNotFoundException:
                pass
