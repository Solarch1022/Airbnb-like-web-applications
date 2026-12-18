from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from app.dao.organisation_dao import get_organisation_dao
from app.dao.property_night_dao import PropertyNightDAO, get_property_night_dao
from app.main import create_app
from app.models.property import PropertyCreate
from app.services.property_service import get_property_service
from tests.integration.test_organisations_integration import organisation_context
from tests.integration.test_properties_integration import property_context
from tests.test_property_provisioning import complete_payload


pytestmark = pytest.mark.integration


@pytest.fixture
def night_table(ddb_client):
    name = "night_test_" + uuid4().hex
    calendar = PropertyNightDAO(ddb_client, name)
    calendar.ensure_table()
    try:
        calendar.ensure_table()
        yield calendar, name
    finally:
        ddb_client.delete_table(TableName=name)


def test_public_availability_reads_only_matching_nights_without_reserving(
    property_context, organisation_context, night_table,
):
    dao, service, org, db, _, _ = property_context
    calendar, table = night_table
    payload = complete_payload("INSTANT")
    payload.update(timezone="Australia/Sydney", preparation_nights=1, blocked_dates=["2099-01-18"])
    draft = service.create(org, "alice", PropertyCreate(**payload), "new")
    active = service.publish(draft, "alice", 1)
    pid = active.property_id

    # Existing stays just before check-in and on check-out affect the first and last nights.
    for owner, day in [(pid, 11), (pid, 15), (pid, 20), (str(uuid4()), 13)]:
        db.put_item(TableName=table, Item={
            "property_id": {"S": owner}, "night": {"S": f"2099-01-{day}"},
            "booking_id": {"S": str(uuid4())},
        })

    def allocations():
        items = db.scan(TableName=table, ConsistentRead=True)["Items"]
        return sorted(items, key=lambda item: item["night"]["S"])

    original = allocations()
    app = create_app()
    app.dependency_overrides[get_property_service] = lambda: service
    app.dependency_overrides[get_organisation_dao] = lambda: organisation_context[0]
    app.dependency_overrides[get_property_night_dao] = lambda: calendar
    client = TestClient(app)
    path = f"/public/properties/{pid}/availability"
    response = client.get(path, params={"start_date": "2099-01-12", "end_date": "2099-01-20", "guests": 2})
    assert response.status_code == 200
    result = response.json()
    assert result["timezone"] == "Australia/Sydney"
    assert result["available"] is False and result["eligible"] is True
    assert result["unavailable_dates"] == [f"2099-01-{day}" for day in (12, 14, 15, 16, 18, 19)]

    # A full preparation night on either side is enough. A different property's booking is irrelevant.
    free = client.get(path, params={"start_date": "2099-01-13", "end_date": "2099-01-14"})
    assert free.status_code == 200 and free.json()["available"] is True
    assert allocations() == original
    assert dao.get_property(org, pid) == active
