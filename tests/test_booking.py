from datetime import date
from unittest.mock import Mock

from botocore.exceptions import ClientError, EndpointConnectionError
import pytest

from app.core.config import Settings
from app.dao.booking_dao import BookingDAO, get_booking_dao
from app.dao.property_night_dao import PropertyNightDAO, get_property_night_dao
from app.dependencies.auth import require_authenticated_user
from app.models.auth import CurrentUser
from app.models.organisation import OrganisationRole, OrganisationStatus
from app.models.property import BookingMode, PropertyStatus
from app.services.authentication_service import get_authentication_service
from app.services.booking_service import MAX_ATTEMPTS
from tests.test_property import create, property_context, transaction_error
from tests.test_property_provisioning import complete_payload, provision_context, publish


STAY = {"check_in": "2099-01-10", "check_out": "2099-01-13", "guests": 2}
QUOTE = {"expected_total_price": "361.50", "expected_currency": "AUD"}
KEY = {"Idempotency-Key": "stay-1"}


@pytest.fixture
def checkout(provision_context):
    properties, organisations, _, client, base, _ = provision_context
    payload = dict(complete_payload("INSTANT"), min_nights=2, timezone="Australia/Perth")
    draft = create(client, base, payload).json()
    pid = draft["property_id"]
    assert publish(client, "/properties/" + pid, 1).status_code == 200
    property = properties.properties[draft["organisation_id"], pid]

    db = Mock()
    db.get_item.return_value = {}
    dao = BookingDAO(db, Settings(_env_file=None))
    nights = Mock(spec=PropertyNightDAO)
    nights.occupied_nights.return_value = set()
    overrides = client.app.dependency_overrides
    overrides[get_booking_dao] = lambda: dao
    overrides[get_property_night_dao] = lambda: nights
    overrides[require_authenticated_user] = lambda: CurrentUser(account_id="guest", session_id="session")
    return client, f"/properties/{pid}/bookings", db, nights, property, organisations


def test_anonymous_creation_rejected_before_booking_reads(checkout):
    client, path, db, *_ = checkout
    client.app.dependency_overrides.pop(require_authenticated_user)
    client.app.dependency_overrides[get_authentication_service] = lambda: Mock()
    response = client.post(path, headers=KEY, json=STAY)
    assert response.status_code == 401
    db.get_item.assert_not_called()
    db.transact_write_items.assert_not_called()


@pytest.mark.parametrize("key", [None, "", "has spaces", "a" * 129])
def test_idempotency_header_required(checkout, key):
    client, path, db, *_ = checkout
    headers = {} if key is None else {"Idempotency-Key": key}
    assert client.post(path, headers=headers, json=STAY).status_code == 422
    db.transact_write_items.assert_not_called()


@pytest.mark.parametrize("changes", [
    {"guest_id": "alice"}, {"organisation_id": "other"}, {"booking_mode": "INSTANT"},
    {"status": "CONFIRMED"}, {"price_per_night": "1"}, {"total_price": "1"},
    {"check_in": "2099-01-10T00:00:00Z"}, {"check_in": 4070908800},
    {"check_out": "2099-01-10"}, {"check_out": "2099-01-09"}, {"check_out": "2099-05-01"},
    {"guests": True}, {"guests": 0}, {"guests": 1.5}, {"guests": "2"},
    {"expected_currency": "AUD"}, {"expected_total_price": "361.50"},
    {"check_in": "2000-01-01", "check_out": "2000-01-03"},
    {"guests": 3}, {"check_out": "2099-01-11"}, {"check_out": "2099-01-25"},
])
def test_invalid_or_ineligible_requests_do_not_write(checkout, changes):
    client, path, db, *_ = checkout
    assert client.post(path, headers=KEY, json={**STAY, **changes}).status_code == 422
    db.transact_write_items.assert_not_called()


@pytest.mark.parametrize("change,expected", [
    ("admin", 403), ("org", 404), ("offline", 404), ("request", 409), ("blocked", 409),
    ("occupied", 409), ("preparation", 409), ("price", 409), ("currency", 409),
])
def test_revalidate_before_writing(checkout, change, expected):
    client, path, db, nights, property, orgs = checkout
    if change == "admin":
        client.app.dependency_overrides[require_authenticated_user] = lambda: CurrentUser(
            account_id="alice", session_id="session",
        )
    elif change == "org":
        orgs.organisations[property.organisation_id].status = OrganisationStatus.INACTIVE
    elif change == "offline":
        property.status = PropertyStatus.INACTIVE
    elif change == "request":
        property.booking_mode = BookingMode.REQUEST
    elif change == "blocked":
        property.blocked_dates = [date(2099, 1, 11)]
    elif change == "occupied":
        nights.occupied_nights.return_value = {date(2099, 1, 10)}
    elif change == "preparation":
        property.preparation_nights = 1
        nights.occupied_nights.return_value = {date(2099, 1, 13)}
    elif change == "price":
        property.price_per_night += 1
    elif change == "currency":
        property.currency = "NZD"
    response = client.post(path, headers=KEY, json={**STAY, **QUOTE})
    assert response.status_code == expected, response.text
    db.transact_write_items.assert_not_called()


def test_member_can_book_and_replay_without_exposing_internal_fields(checkout):
    client, path, db, _, property, orgs = checkout
    org = property.organisation_id
    orgs.memberships["guest", org] = orgs.memberships["alice", org].model_copy(
        update={"account_id": "guest", "role": OrganisationRole.MEMBER},
    )
    response = client.post(path, headers=KEY, json={**STAY, **QUOTE})
    assert response.status_code == 201
    data = response.json()
    assert data["total_price"] == "361.50" and data["nights"] == 3
    assert not {"organisation_id", "guest_id", "blocked_dates", "preparation_nights", "version"} & data.keys()
    actions = db.transact_write_items.call_args.kwargs["TransactItems"]
    assert len(actions) == 9
    assert actions[4]["Put"]["Item"]["guest_id"]["S"] == "guest"
    assert [a["Put"]["Item"]["night"]["S"] for a in actions[6:]] == [
        "2099-01-10", "2099-01-11", "2099-01-12",
    ]
    db.get_item.return_value = {"Item": actions[5]["Put"]["Item"]}
    property.status = PropertyStatus.ARCHIVED
    replay = client.post(path, headers=KEY, json={**STAY, **QUOTE, "expected_total_price": "361.5"})
    assert replay.status_code == 200 and replay.json() == data
    assert client.post("/properties/other/bookings", headers=KEY, json={**STAY, **QUOTE}).status_code == 409
    db.transact_write_items.assert_called_once()


def test_conflict_rechecks_original_price_without_client_estimate(checkout):
    client, path, db, _, property, _ = checkout
    def race(**_):
        property.price_per_night += 10
        property.version += 1
        raise transaction_error(["None"] * 3 + ["ConditionalCheckFailed"])
    db.transact_write_items.side_effect = race
    result = client.post(path, headers=KEY, json=STAY)
    assert result.status_code == 409 and "price" in result.json()["detail"]
    db.transact_write_items.assert_called_once()


def test_concurrent_replay_after_listing_goes_offline(checkout):
    client, path, db, _, property, _ = checkout
    original = client.post(path, headers=KEY, json=STAY)
    receipt = db.transact_write_items.call_args.kwargs["TransactItems"][5]["Put"]["Item"]
    # Simulate the duplicate first checking the key before the winner committed.
    db.get_item.side_effect = [{}, {"Item": receipt}]
    property.status = PropertyStatus.INACTIVE
    replay = client.post(path, headers=KEY, json=STAY)
    assert replay.status_code == 200 and replay.json() == original.json()
    db.transact_write_items.assert_called_once()


def test_known_collision_on_final_attempt_is_not_a_transient_error(checkout, monkeypatch):
    client, path, db, *_ = checkout
    monkeypatch.setattr("app.services.booking_service.sleep", lambda _: None)
    db.transact_write_items.side_effect = [
        *[transaction_error(["TransactionConflict"]) for _ in range(MAX_ATTEMPTS - 1)],
        transaction_error(["None"] * 8 + ["ConditionalCheckFailed"]),
    ]
    response = client.post(path, headers=KEY, json=STAY)
    assert response.status_code == 409 and "dates" in response.json()["detail"]


def test_transaction_conflicts_are_bounded_and_not_date_errors(checkout, monkeypatch):
    client, path, db, nights, *_ = checkout
    monkeypatch.setattr("app.services.booking_service.sleep", lambda _: None)
    db.transact_write_items.side_effect = transaction_error(["TransactionConflict"])
    response = client.post(path, headers=KEY, json=STAY)
    assert response.status_code == 503 and response.headers["retry-after"] == "1"
    assert db.transact_write_items.call_count == nights.occupied_nights.call_count == MAX_ATTEMPTS


@pytest.mark.parametrize("failure", [
    transaction_error(["ThrottlingError"]),
    ClientError({"Error": {"Code": "InternalServerError"}}, "TransactWriteItems"),
    EndpointConnectionError(endpoint_url="http://local.invalid"),
])
def test_infrastructure_failure_does_not_report_unavailability(checkout, failure):
    client, path, db, *_ = checkout
    db.transact_write_items.side_effect = failure
    response = client.post(path, headers=KEY, json=STAY)
    assert response.status_code == 503 and "Idempotency-Key" in response.json()["detail"]
    db.transact_write_items.assert_called_once()
