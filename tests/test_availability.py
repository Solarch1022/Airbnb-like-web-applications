from datetime import date, datetime, timezone
from hashlib import sha256
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError
from pydantic import ValidationError

from app.core.config import Settings, get_settings
from app.dao.property_night_dao import PropertyNightDAO, get_property_night_dao
from app.dependencies.auth import require_authenticated_user
from app.models.availability import AvailabilityQuery
from app.models.organisation import OrganisationStatus
from app.models.property import PropertyCreate
from app.services.availability_service import AvailabilityService, PastCheckInError
from tests.test_property import create, property_context
from tests.test_property_provisioning import complete_payload, provision_context, publish


def january(day):
    return date(2099, 1, day)


STAY = {"start_date": "2099-01-10", "end_date": "2099-01-13", "guests": 2}


@pytest.fixture
def listing(provision_context):
    dao, organisations, service, client, base, _ = provision_context
    payload = dict(complete_payload("INSTANT"), min_nights=2, blocked_dates=[])
    draft = create(client, base, payload).json()
    property_id = draft["property_id"]
    assert publish(client, "/properties/" + property_id, 1).status_code == 200
    property = dao.properties[draft["organisation_id"], property_id]
    calendar = Mock(spec=PropertyNightDAO)
    calendar.occupied_nights.return_value = set()
    client.app.dependency_overrides[get_property_night_dao] = lambda: calendar
    client.app.dependency_overrides[get_settings] = lambda: Settings(default_property_timezone="Australia/Perth")
    client.app.dependency_overrides.pop(require_authenticated_user)
    path = f"/public/properties/{property_id}/availability"
    return client, path, property, calendar


def test_public_estimate_is_advisory_and_uses_exact_prices(listing):
    client, path, property, calendar = listing
    before = property.model_copy(deep=True)
    response = client.get(path, params=STAY)
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == {
        "available": True, "eligible": True, "unavailable_dates": [], "reasons": [],
        "nights": 3, "guests": 2, "price_per_night": "120.50", "total_price": "361.50",
        "currency": "AUD", "booking_mode": "INSTANT", "timezone": "Australia/Perth",
    }
    calendar.occupied_nights.assert_called_once_with(property.property_id, january(10), january(12))
    assert property == before


@pytest.mark.parametrize("occupied,gap,blocked,expected", [
    ([10, 11, 12], 0, [], [10, 11, 12]),
    ([9, 10], 0, [], [10]),
    ([12, 13], 0, [], [12]),
    ([9, 13], 0, [13], []),
    ([9, 13], 1, [], [10, 12]),
    ([8, 14], 1, [], []),
    ([8, 14], 2, [], [10, 12]),
    ([9], 7, [], [10, 11, 12]),
    ([], 2, [9, 11, 13], [11]),
    ([10], 1, [10, 11], [10, 11]),
])
def test_half_open_range_and_preparation_on_either_side(listing, occupied, gap, blocked, expected):
    client, path, property, calendar = listing
    property.preparation_nights = gap
    property.blocked_dates = [january(day) for day in blocked]
    calendar.occupied_nights.return_value = {january(day) for day in occupied}
    result = client.get(path, params=STAY).json()
    calendar.occupied_nights.assert_called_once_with(property.property_id, january(10 - gap), january(12 + gap))
    assert result["available"] == (not expected)
    assert result["eligible"] and result["reasons"] == []
    assert result["unavailable_dates"] == [january(day).isoformat() for day in expected]


@pytest.mark.parametrize("guests,nights,reason_count", [
    (2, 2, 0), (2, 14, 0), (3, 3, 1), (2, 1, 1), (1, 15, 1), (3, 15, 2),
])
def test_stay_rules_are_independent_of_the_calendar(listing, guests, nights, reason_count):
    client, path, _, calendar = listing
    params = dict(STAY, guests=guests, end_date=january(10 + nights))
    for dates in (set(), {january(10)}):
        calendar.occupied_nights.return_value = dates
        data = client.get(path, params=params).json()
        assert data["available"] == (not dates)
        assert data["eligible"] == (not reason_count)
        assert len(data["reasons"]) == reason_count


@pytest.mark.parametrize("invalid", [
    {"end_date": "2099-01-10"}, {"start_date": "2099-01-14"}, {"start_date": "2099-02-29"},
    {"start_date": "2099-01-10T00:00:00Z"}, {"start_date": "4070908800"},
    {"end_date": "2100-02-01"}, {"guests": 0}, {"guests": -1}, {"guests": "2.0"},
    {"guests": "true"}, {"organisation_id": "other"},
    {"start_date": "2000-01-01", "end_date": "2000-01-02"},
])
def test_invalid_stays_do_not_read_occupancy(listing, invalid):
    client, path, _, calendar = listing
    assert client.get(path, params={**STAY, **invalid}).status_code == 422
    calendar.occupied_nights.assert_not_called()


@pytest.mark.parametrize("hidden", ["DRAFT", "INACTIVE", "ARCHIVED", "incomplete", "org", "missing"])
def test_unpublished_and_inaccessible_return_the_same_404(listing, provision_context, hidden):
    client, path, property, calendar = listing
    dao, organisations, *_ = provision_context
    if hidden == "org":
        organisations.organisations[property.organisation_id].status = OrganisationStatus.INACTIVE
    elif hidden == "missing":
        dao.properties.clear()
    elif hidden == "incomplete":
        property.booking_mode = None
    else:
        property.status = hidden
    response = client.get(path, params=STAY)
    assert response.status_code == 404 and response.json() == {"detail": "Listing not found"}
    calendar.occupied_nights.assert_not_called()


def test_local_midnight_same_day_and_configurable_fallback(listing, provision_context):
    client, path, property, calendar = listing
    _, organisations, properties, *_ = provision_context
    service = AvailabilityService(properties, organisations, calendar, "Australia/Perth")
    stay = AvailabilityQuery(**STAY)
    # At this instant it is Jan 10 in Perth and Jan 11 in Sydney.
    now = datetime(2099, 1, 10, 15, tzinfo=timezone.utc)
    assert service.check(property.property_id, stay, now=now).available
    property.timezone = "Australia/Sydney"
    with pytest.raises(PastCheckInError, match="Australia/Sydney"):
        service.check(property.property_id, stay, now=now)
    property.timezone = None
    client.app.dependency_overrides[get_settings] = lambda: Settings(default_property_timezone="Pacific/Auckland")
    assert client.get(path, params=STAY).json()["timezone"] == "Pacific/Auckland"


def test_calendar_date_math_across_dst_and_upper_limit(listing):
    client, path, property, calendar = listing
    property.timezone = "America/New_York"
    property.preparation_nights = 7
    response = client.get(path, params={"start_date": "2099-03-07", "end_date": "2099-03-10"})
    assert response.json()["nights"] == 3 and response.json()["guests"] == 1
    result = client.get(path, params={"start_date": "9999-12-28", "end_date": "9999-12-31"})
    assert result.status_code == 200
    assert calendar.occupied_nights.call_args.args[-1] == date.max


def test_storage_failure_cannot_be_mistaken_for_available(listing):
    client, path, _, calendar = listing
    calendar.occupied_nights.side_effect = ClientError({"Error": {"Code": "InternalServerError"}}, "Query")
    with pytest.raises(ClientError):
        client.get(path, params=STAY)


def test_timezone_validation_and_history_guard(provision_context):
    dao, _, _, client, base, _ = provision_context
    with pytest.raises(ValidationError):
        Settings(default_property_timezone="Not/AZone")
    first = create(client, base, complete_payload()).json()
    path = "/properties/" + first["property_id"]
    for invalid in ("Mars/Perth", "", "../UTC"):
        assert client.patch(path, json={"expected_version": 1, "timezone": invalid}).status_code == 422
    assert client.patch(path, json={"expected_version": 1, "timezone": "Asia/Tokyo"}).status_code == 200
    dao.properties[first["organisation_id"], first["property_id"]].has_booking_history = True
    assert client.patch(path, json={"expected_version": 2, "timezone": None}).status_code == 409


def test_phase_two_creation_replay_with_and_without_timezone(provision_context):
    dao, _, _, client, base, _ = provision_context
    payload = complete_payload()
    first = create(client, base, payload).json()
    old = next(iter(dao.requests.values()))
    old["property"].pop("timezone")
    original = PropertyCreate(**payload).model_dump_json(exclude={"timezone"})
    old["fingerprint"] = sha256(original.encode()).hexdigest()
    assert create(client, base, payload).json() == first
    assert create(client, base, dict(payload, timezone="Asia/Tokyo")).status_code == 409
