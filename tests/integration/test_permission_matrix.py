"""Exercise the Phase 5 matrix through FastAPI and real, isolated DynamoDB Local tables."""

from pathlib import Path
import re
from secrets import token_urlsafe
from uuid import uuid4

import pytest

from app.main import create_app
from scripts.phase5_local import EMAILS, post, prepare
from tests.test_property_provisioning import complete_payload


ROLES = ("Anonymous", "Admin A", "Guest A", "Guest B", "Admin B")
STAY = {"check_in": "2099-01-10", "check_out": "2099-01-13", "guests": 2}
DATES = {"start_date": STAY["check_in"], "end_date": STAY["check_out"], "guests": 2}
MATRIX = Path(__file__).resolve().parents[2] / "docs" / "permission-matrix.md"


def test_documented_operations_match_openapi():
    routes = create_app().openapi()["paths"]
    actual = {f"{method.upper()} {path}" for path, methods in routes.items() for method in methods}
    documented = re.findall(r"^\| `([A-Z]+ /[^`]*)`", MATRIX.read_text(), re.M)
    assert set(documented) == actual
    assert len(documented) == len(actual)


def keyed(headers):
    return {**headers, "Idempotency-Key": uuid4().hex}


@pytest.fixture
def identities(local_api):
    api, inbox, _ = local_api
    headers, ids, orgs = prepare(api, inbox, {role: token_urlsafe(24) for role in EMAILS})
    return api, headers, ids, orgs


def make_property(api, auth, org, *, publish=False, mode="REQUEST"):
    draft = post(api, f"/organisations/{org}/properties", complete_payload(mode), keyed(auth))
    path = "/properties/" + draft["property_id"]
    if publish:
        post(api, path + "/publish", {"expected_version": draft["version"]}, auth)
    return path


@pytest.mark.parametrize("role", ROLES)
def test_business_permissions(identities, role):
    api, users, ids, orgs = identities
    host, guest = users["Admin A"], users["Guest A"]
    auth = users.get(role, {})
    org = orgs["Admin A"]
    base = f"/organisations/{org}"
    checked = {}

    def check(method, path, codes, *, key=False, **kwargs):
        response = api.request(method, path, headers=keyed(auth) if key else auth, **kwargs)
        route = next(
            r for r in api.app.routes if method in r.methods and r.path_regex.fullmatch(path)
        )
        operation = method + " " + route.path
        assert response.status_code == codes[ROLES.index(role)], (role, operation, response.text)
        if response.status_code == 401:
            assert response.headers["www-authenticate"] == "Bearer"
        checked[operation] = codes
        return response

    # Anonymous, Admin A, Guest A (member and booking owner), Guest B, Admin B.
    signed_in = (401, 200, 200, 200, 200)
    member = (401, 200, 200, 403, 403)
    admin = (401, 200, 403, 403, 403)
    private_read = (401, 200, 200, 404, 404)
    private_write = (401, 200, 403, 404, 404)
    book = (401, 403, 201, 201, 201)
    public = (200, 200, 200, 200, 200)

    contexts = check("GET", "/me/organisations", signed_in)
    if auth:
        expected = {"Admin A": [org], "Guest A": [org], "Guest B": [], "Admin B": [orgs["Admin B"]]}
        assert [item["organisation"]["organisation_id"] for item in contexts.json()] == expected[role]
    check("GET", base, member)
    check("GET", base + "/admin", admin)
    check("GET", base + "/properties", member)
    check("POST", base + "/properties", (401, 201, 403, 403, 403), key=True, json=complete_payload())

    def listing(**kwargs):
        return make_property(api, host, org, **kwargs)

    draft = listing()
    check("GET", draft, private_read)
    check("GET", draft + "/readiness", private_read)
    check("PATCH", draft, private_write, json={"expected_version": 1, "title": "New title"})
    assert api.get(draft, headers=host).json()["version"] == (2 if role == "Admin A" else 1)
    check("POST", listing() + "/publish", private_write, json={"expected_version": 1})
    check("POST", listing(publish=True) + "/deactivate", private_write, json={"expected_version": 2})
    check("DELETE", listing(), private_write, params={"expected_version": 1})
    check("DELETE", listing() + "/draft", (401, 204, 403, 404, 404), params={"expected_version": 1})

    instant = listing(publish=True, mode="INSTANT")
    request = listing(publish=True)
    results = check("GET", "/public/properties", public, params={"city": "Perth"}).json()["items"]
    visible = {entry["property_id"] for entry in results}
    assert request.split("/")[-1] in visible and draft.split("/")[-1] not in visible
    detail = check("GET", "/public" + request, public).json()
    for item in [*results, detail]:
        assert {"address", "blocked_dates", "organisation_id", "created_by"}.isdisjoint(item)
    assert check("GET", "/public" + request + "/availability", public, params=DATES).json()["available"]
    assert api.get("/public" + draft, headers=auth).status_code == 404
    assert api.get("/public" + draft + "/availability", headers=auth, params=DATES).status_code == 404

    instant_result = check("POST", instant + "/bookings", book, key=True, json=STAY)
    new_request = check("POST", request + "/booking-requests", book, key=True, json=STAY)
    own = {r.json()["booking_id"] for r in (instant_result, new_request) if r.status_code == 201}

    def pending():
        return post(api, request + "/booking-requests", STAY, keyed(guest))["booking_id"]

    # Separate pending requests so each transition starts in the same state.
    decisions = {action: pending() for action in ("approve", "reject", "cancel")}
    mine = check("GET", "/me/bookings", signed_in)
    if auth:
        expected = own | set(decisions.values()) if role == "Guest A" else own
        assert {item["booking_id"] for item in mine.json()["items"]} == expected
    queue = check("GET", base + "/bookings", admin)
    if role == "Admin A":
        assert {item["booking_id"] for item in queue.json()["items"]} == set(decisions.values())
    check("GET", "/bookings/" + decisions["approve"], private_read)
    for action, target in (("approve", "CONFIRMED"), ("reject", "REJECTED"), ("cancel", "CANCELLED")):
        path = "/bookings/" + decisions[action]
        codes = private_read if action == "cancel" else private_write
        result = check("POST", path + "/" + action, codes)
        current = api.get(path, headers=guest).json()["status"]
        assert current == (target if result.status_code == 200 else "PENDING")

    created = check("POST", "/organisations", (401, 201, 201, 201, 201), key=True, json={"name": "New org"})
    if auth:
        membership = created.json()["membership"]
        assert membership["account_id"] == ids[role] and membership["role"] == "admin"

    # Keep the human-readable matrix aligned with every independently asserted status.
    rows = [line.split("|")[1:-1] for line in MATRIX.read_text().splitlines() if line.startswith("| `")]
    documented = {row[0].split("`")[1]: tuple(map(int, row[1:])) for row in rows if len(row) == 6}
    assert checked == documented


def test_reverse_scope_and_guest_ownership(identities):
    api, users, _, orgs = identities
    a, b = users["Admin A"], users["Admin B"]
    member, outside = users["Guest A"], users["Guest B"]
    listing_b = make_property(api, b, orgs["Admin B"], publish=True, mode="INSTANT")
    for auth in (a, member, outside):
        assert api.get("/organisations/" + orgs["Admin B"], headers=auth).status_code == 403
        assert api.get(listing_b, headers=auth).status_code == 404
    assert api.post(listing_b + "/bookings", headers=keyed(b), json=STAY).status_code == 403
    booking_b = post(api, listing_b + "/bookings", STAY, keyed(outside))
    path_b = "/bookings/" + booking_b["booking_id"]
    assert api.post(path_b + "/cancel", headers=a).status_code == 404
    assert api.get(path_b, headers=b).json()["status"] == "CONFIRMED"
    assert post(api, path_b + "/cancel", {}, b)["status"] == "CANCELLED"

    listing_a = make_property(api, a, orgs["Admin A"], publish=True)
    booking_a = post(api, listing_a + "/booking-requests", STAY, keyed(outside))
    path_a = "/bookings/" + booking_a["booking_id"]
    assert api.get(path_a, headers=member).status_code == 404
    assert api.post(path_a + "/cancel", headers=member).status_code == 404
    assert api.get(path_a, headers=outside).json()["status"] == "PENDING"
    assert post(api, path_a + "/approve", {}, a)["status"] == "CONFIRMED"
    assert post(api, path_a + "/cancel", {}, outside)["status"] == "CANCELLED"


def test_anonymous_service_and_example_routes(local_api):
    api, _, _ = local_api
    for path in ("/", "/health", "/management", "/listings", "/items"):
        assert api.get(path).status_code == 200
    created = api.post("/items", json={"name": "Local example", "price": 1})
    assert created.status_code == 201
    path = "/items/" + created.json()["id"]
    assert api.get(path).status_code == 200
    assert api.delete(path).status_code == 204
    assert api.get(path).status_code == 404
