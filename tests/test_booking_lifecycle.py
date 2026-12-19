"""API contracts for REQUEST submission, restricted reads and booking transitions."""

from datetime import date, datetime, timezone
from unittest.mock import Mock

from botocore.exceptions import EndpointConnectionError
import pytest

from app.dao.booking_dao import get_booking_dao
from app.dependencies.auth import require_authenticated_user
from app.models.auth import CurrentUser
from app.models.organisation import MembershipStatus, OrganisationRole
from app.models.property import BookingMode
from app.services import booking_service
from app.services.authentication_service import get_authentication_service
from app.services.availability_service import AvailabilityService
from tests.test_booking import KEY, QUOTE, STAY, checkout
from tests.test_property import property_context
from tests.test_property_provisioning import provision_context


def sign_in(client, actor):
    client.app.dependency_overrides[require_authenticated_user] = lambda: CurrentUser(
        account_id=actor, session_id="session",
    )


@pytest.fixture
def request_path(checkout):
    listing = checkout[4]
    listing.booking_mode = BookingMode.REQUEST
    return f"/properties/{listing.property_id}/booking-requests"


@pytest.fixture
def pending(checkout, request_path):
    client, _, db, *_ = checkout
    result = client.post(request_path, headers=KEY, json={**STAY, **QUOTE})
    assert result.status_code == 201, result.text
    data = result.json()
    assert data["booking_mode"] == "REQUEST" and data["status"] == "PENDING"
    # Feed the actual serialised record back through the DAO for later reads.
    actions = db.transact_write_items.call_args.kwargs["TransactItems"]
    puts = [action["Put"]["Item"] for action in actions if "Put" in action]
    record, = [item for item in puts if "booking_id" in item and "status" in item]
    db.get_item.return_value = {"Item": record}
    db.transact_write_items.reset_mock()
    return "/bookings/" + data["booking_id"]


def test_booking_routes_require_login_before_reading_booking_data(checkout, request_path):
    client, _, db, _, listing, _ = checkout
    client.app.dependency_overrides.pop(require_authenticated_user)
    client.app.dependency_overrides[get_authentication_service] = lambda: Mock()
    booking = "/bookings/" + listing.property_id
    assert client.post(request_path, headers=KEY, json=STAY).status_code == 401
    for path in (booking, "/me/bookings", f"/organisations/{listing.organisation_id}/bookings"):
        assert client.get(path).status_code == 401
    for action in ("approve", "reject", "cancel"):
        assert client.post(f"{booking}/{action}").status_code == 401
    db.get_item.assert_not_called()
    db.transact_write_items.assert_not_called()


def test_request_validates_intent_identity_and_price(checkout, request_path):
    client, instant, db, _, listing, _ = checkout
    assert client.post(request_path, json=STAY).status_code == 422
    for extra in ({"guest_id": "alice"}, {"organisation_id": "other"}, {"status": "CONFIRMED"}, {"role": "admin"}):
        assert client.post(request_path, headers=KEY, json={**STAY, **extra}).status_code == 422
    stale = {**STAY, **QUOTE, "expected_total_price": "1.00"}
    assert client.post(request_path, headers=KEY, json=stale).status_code == 409
    assert client.post(instant, headers=KEY, json=STAY).status_code == 409
    listing.booking_mode = BookingMode.INSTANT
    assert client.post(request_path, headers=KEY, json=STAY).status_code == 409
    db.transact_write_items.assert_not_called()


def test_request_key_cannot_replay_as_an_instant_booking_after_mode_change(checkout, request_path):
    client, instant, db, _, listing, _ = checkout
    result = client.post(request_path, headers=KEY, json=STAY)
    assert result.status_code == 201
    actions = db.transact_write_items.call_args.kwargs["TransactItems"]
    receipt, = [a["Put"]["Item"] for a in actions if "Put" in a and "request_id" in a["Put"]["Item"]]
    db.get_item.return_value = {"Item": receipt}
    listing.booking_mode = BookingMode.INSTANT
    assert client.post(instant, headers=KEY, json=STAY).status_code == 409
    db.transact_write_items.assert_called_once()


def test_guest_and_admin_read_projection_and_scoped_lists(checkout, pending, monkeypatch):
    client, _, _, _, listing, _ = checkout
    dao = client.app.dependency_overrides[get_booking_dao]()
    booking = dao.get_booking(pending.split("/")[-1])
    query = Mock(return_value=([booking], None))
    monkeypatch.setattr(dao, "list_bookings", query)
    admin_path = f"/organisations/{listing.organisation_id}/bookings?status=PENDING"
    assert client.get(admin_path).status_code in (403, 404)
    query.assert_not_called()
    for actor, path, scope, value in (
        ("guest", "/me/bookings?status=PENDING", "guest_id", "guest"),
        ("alice", admin_path, "organisation_id", listing.organisation_id),
    ):
        sign_in(client, actor)
        detail = client.get(pending)
        assert detail.status_code == 200
        assert detail.headers["cache-control"] == "no-store"
        assert not {"guest_id", "organisation_id", "version", "preparation_nights"} & detail.json().keys()
        page = client.get(path)
        assert page.status_code == 200, page.text
        assert page.json() == {"items": [detail.json()], "next_cursor": None}
        assert query.call_args.kwargs[scope] == value
        assert query.call_args.kwargs["status"] == "PENDING"


@pytest.mark.parametrize("role", ["external_admin", "member", "inactive_admin", "self"])
def test_only_active_host_admin_can_decide_and_cannot_self_approve(checkout, pending, role):
    client, _, db, _, listing, orgs = checkout
    org = listing.organisation_id
    actor = "guest" if role == "self" else "bob"  # bob administers a different organisation
    if role != "external_admin":
        orgs.memberships[actor, org] = orgs.memberships["alice", org].model_copy(update={
            "account_id": actor,
            "status": MembershipStatus.INACTIVE if role == "inactive_admin" else MembershipStatus.ACTIVE,
            "role": OrganisationRole.MEMBER if role == "member" else OrganisationRole.ADMIN,
        })
    sign_in(client, actor)
    assert client.post(pending + "/approve").status_code in (403, 404)
    if actor != "guest":
        assert client.get(pending).status_code in (403, 404)
        assert client.post(pending + "/reject").status_code in (403, 404)
        assert client.post(pending + "/cancel").status_code in (403, 404)
    db.transact_write_items.assert_not_called()


@pytest.mark.parametrize("action", ["approve", "reject", "cancel"])
def test_decision_cannot_override_actor_or_state(checkout, pending, action):
    client, _, db, *_ = checkout
    sign_in(client, "alice")
    result = client.post(f"{pending}/{action}", json={"actor_id": "bob", "status": "CONFIRMED"})
    assert result.status_code == 422
    db.transact_write_items.assert_not_called()


@pytest.mark.parametrize("current,action", [
    ("CONFIRMED", "reject"), ("CANCELLED", "approve"), ("CANCELLED", "reject"),
    ("REJECTED", "approve"), ("REJECTED", "cancel"),
])
def test_incompatible_actions_leave_existing_booking_unchanged(checkout, pending, current, action):
    client, _, db, *_ = checkout
    db.get_item.return_value["Item"]["status"] = {"S": current}
    sign_in(client, "alice")
    assert client.post(f"{pending}/{action}").status_code == 409
    db.transact_write_items.assert_not_called()


@pytest.mark.parametrize("hour,expected", [(15, 200), (16, 409)])
def test_approval_uses_perth_midnight_and_original_price(checkout, pending, monkeypatch, hour, expected):
    client, _, db, _, listing, _ = checkout
    sign_in(client, "alice")
    listing.price_per_night += 50
    # Both instants have the same UTC date, but 16:00 is midnight the next day in Perth.
    now = datetime(2099, 1, 10, hour, tzinfo=timezone.utc)
    assess = AvailabilityService.assess
    monkeypatch.setattr(AvailabilityService, "assess",
                        lambda self, pid, stay: assess(self, pid, stay, now=now))
    response = client.post(pending + "/approve")
    assert response.status_code == expected, response.text
    if expected == 200:
        assert response.json()["total_price"] == "361.50"
        assert response.json()["status"] == "CONFIRMED"
    else:
        db.transact_write_items.assert_not_called()


@pytest.mark.parametrize("change", ["occupied", "blocked", "capacity"])
def test_approval_rechecks_calendar_and_rules(checkout, pending, change):
    client, _, db, nights, listing, _ = checkout
    sign_in(client, "alice")
    if change == "occupied":
        nights.occupied_nights.return_value = {date(2099, 1, 11)}
    elif change == "blocked":
        listing.blocked_dates = [date(2099, 1, 11)]
    else:
        listing.max_guests = 1
    assert client.post(pending + "/approve").status_code == 409
    db.transact_write_items.assert_not_called()


def test_transient_failure_does_not_report_date_conflict(checkout, pending):
    client, _, db, *_ = checkout
    sign_in(client, "alice")
    db.transact_write_items.side_effect = EndpointConnectionError(endpoint_url="http://local.invalid")
    result = client.post(pending + "/approve")
    assert result.status_code == 503
    assert result.headers["retry-after"] == "1"


@pytest.mark.parametrize("actor", ["guest", "alice"])
@pytest.mark.parametrize("mode", ["INSTANT", "REQUEST"])
@pytest.mark.parametrize("zone,hour,minute,expected", [
    ("Australia/Perth", 15, 59, 200),   # Jan 9, 23:59
    ("Australia/Perth", 16, 0, 409),    # Jan 10, local midnight
    ("Australia/Sydney", 13, 0, 409),   # Jan 10 in Sydney while still Jan 9 in Perth
    ("America/New_York", 16, 0, 200),   # Jan 9 in New York
])
def test_confirmed_cancellation_deadline(checkout, pending, monkeypatch, actor, mode, zone, hour, minute, expected):
    client, _, db, *_ = checkout
    db.get_item.return_value["Item"].update(
        status={"S": "CONFIRMED"}, booking_mode={"S": mode}, timezone={"S": zone},
    )
    sign_in(client, actor)
    clock = Mock()
    instant = datetime(2099, 1, 9, hour, minute, tzinfo=timezone.utc)
    clock.now.side_effect = lambda tz: instant.astimezone(tz)
    monkeypatch.setattr(booking_service, "datetime", clock)
    response = client.post(pending + "/cancel", json={"expected_status": "CONFIRMED"})
    assert response.status_code == expected, response.text
    if expected == 409:
        assert zone in response.json()["detail"]
        db.transact_write_items.assert_not_called()
    else:
        assert response.json()["status"] == "CANCELLED"
        db.transact_write_items.assert_called_once()


def test_late_withdrawal_and_cancelled_replay_do_not_touch_calendar(checkout, pending, monkeypatch):
    client, _, db, *_ = checkout
    clock = Mock()
    clock.now.side_effect = lambda tz: datetime(2099, 2, 1, tzinfo=tz)
    monkeypatch.setattr(booking_service, "datetime", clock)
    path = pending + "/cancel"
    assert client.post(path, json={"expected_status": "PENDING"}).json()["status"] == "CANCELLED"
    writes = db.transact_write_items.call_args.kwargs["TransactItems"]
    assert not any("Delete" in action for action in writes)
    db.get_item.return_value["Item"]["status"] = {"S": "CANCELLED"}
    assert client.post(path, json={"expected_status": "CONFIRMED"}).status_code == 200
    db.transact_write_items.assert_called_once()
