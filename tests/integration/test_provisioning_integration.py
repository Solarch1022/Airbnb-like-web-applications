from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi.testclient import TestClient
import pytest

from app.dao.organisation_dao import get_organisation_dao
from app.dependencies.auth import require_authenticated_user
from app.main import create_app
from app.models.auth import CurrentUser
from app.models.property import PropertyCreate, PropertyUpdate
from app.services.organisation_service import get_organisation_service
from app.services.property_service import PropertyConflictError, PropertyPermissionError, PropertyService, get_property_service
from tests.integration.test_properties_integration import property_context
from tests.integration.test_organisations_integration import organisation_context
from tests.test_property_provisioning import complete_payload


pytestmark = pytest.mark.integration


@pytest.mark.parametrize("mode", ["INSTANT", "REQUEST"])
def test_real_configuration_publication_and_public_api_roundtrip(property_context, organisation_context, mode):
    dao, service, org, _, _, _ = property_context
    org_dao, org_service, _, _ = organisation_context
    first = service.create(org, "alice", PropertyCreate(**complete_payload(mode)), "key")
    persisted = dao.get_property(org, first.property_id)
    assert persisted == first and type(persisted.preparation_nights) is int
    assert service.readiness(persisted).can_publish
    active = service.publish(persisted, "alice", 1)
    assert dao.get_property(org, first.property_id) == active
    app = create_app()
    app.dependency_overrides[get_organisation_dao] = lambda: org_dao
    app.dependency_overrides[get_property_service] = lambda: service
    client = TestClient(app)
    base = "/public/properties"
    public = client.get(base, params={"city": "Perth"}).json()["items"][0]
    assert public["booking_mode"] == mode and public["max_guests"] == 2
    assert public["min_nights"] == 1 and public["max_nights"] == 14
    assert "address" not in public and "blocked_dates" not in public
    inactive = service.deactivate(active, "alice", 2)
    assert client.get(base, params={"city": "Perth"}).json()["items"] == []
    active_again = service.publish(inactive, "alice", 3)
    assert active_again.published_at == active.published_at
    edited = service.update(active_again, "alice", PropertyUpdate(booking_mode="INSTANT", expected_version=4))
    assert dao.get_property(org, first.property_id) == edited
    archived = service.archive(edited, "alice", 5)
    assert dao.get_property(org, first.property_id) == archived
    assert client.get(base + "/" + first.property_id).status_code == 404
    with pytest.raises(PropertyConflictError):
        service.delete_draft(archived, "alice", 6)


@pytest.mark.parametrize("revocation", ["organisation", "membership"])
def test_real_publish_rollback_after_access_revocation(property_context, revocation):
    dao, service, org, client, _, org_tables = property_context
    first = service.create(org, "alice", PropertyCreate(**complete_payload()), "key")
    table, key = (org_tables[0], {"organisation_id": {"S": org}}) if revocation == "organisation" else (org_tables[1], {"account_id": {"S": "alice"}, "organisation_id": {"S": org}})
    client.update_item(TableName=table, Key=key, UpdateExpression="SET #status = :inactive",
                       ExpressionAttributeNames={"#status": "status"}, ExpressionAttributeValues={":inactive": {"S": "inactive"}})
    with pytest.raises(PropertyPermissionError):
        service.publish(first, "alice", 1)
    assert dao.get_property(org, first.property_id) == first


@pytest.mark.parametrize("competing_action", ["edit", "delete", "publish"])
def test_real_publish_competing_with_mutation_has_one_winner(property_context, competing_action):
    dao, service, org, _, _, _ = property_context
    first = service.create(org, "alice", PropertyCreate(**complete_payload()), "key")
    barrier = Barrier(2)
    def submit(index):
        barrier.wait()
        try:
            if index == 0 or competing_action == "publish":
                service.publish(first, "alice", 1)
                return "publish"
            if competing_action == "delete":
                service.delete_draft(first, "alice", 1)
                return "delete"
            service.update(first, "alice", PropertyUpdate(title="Edited", expected_version=1))
            return "edit"
        except PropertyConflictError:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, range(2)))
    assert len([result for result in results if result]) == 1
    current = dao.get_property(org, first.property_id)
    if "delete" in results:
        assert current is None and dao.is_deleted(org, first.property_id)
    else:
        assert current.version == 2 and not dao.is_deleted(org, first.property_id)
        assert bool(current.published_at) == ("publish" in results)


def test_real_legacy_rows_load_with_optional_setup_defaults(property_context):
    dao, service, org, client, tables, _ = property_context
    first = service.create(org, "alice", PropertyCreate(title="Old draft"), "key")
    client.update_item(TableName=tables[0], Key={"organisation_id": {"S": org}, "property_id": {"S": first.property_id}},
                       UpdateExpression="REMOVE blocked_dates")
    legacy = dao.get_property(org, first.property_id)
    assert legacy.blocked_dates == [] and legacy.min_nights is None
    assert not service.readiness(legacy).ready


def test_city_search_crosses_organisations_and_rejects_other_city_cursor(property_context, organisation_context):
    from app.models.organisation import OrganisationCreate

    dao, service, org, _, _, _ = property_context
    org_dao, org_service, _, _ = organisation_context
    another_org = org_service.create("alice", OrganisationCreate(name="Second city test org"), "search-test").organisation.organisation_id
    first = service.create(org, "alice", PropertyCreate(**complete_payload()), "first")
    second = service.create(another_org, "alice", PropertyCreate(**complete_payload()), "second")
    for draft in (first, second):
        service.publish(draft, "alice", 1)

    page = service.list_public("  PERTH, WA ", 1, None, org_dao)
    assert page.next_cursor and len(page.items) == 1
    rest = service.list_public("perth", 20, page.next_cursor, org_dao)
    assert {item.property_id for item in page.items + rest.items} == {first.property_id, second.property_id}

    app = create_app()
    app.dependency_overrides[get_organisation_dao] = lambda: org_dao
    app.dependency_overrides[get_property_service] = lambda: service
    client = TestClient(app)
    assert client.get("/public/properties", params={"city": "Sydney", "cursor": page.next_cursor}).status_code == 422

    active = dao.get_property_by_id(first.property_id)
    service.update(active, "alice", PropertyUpdate(public_location="Sydney, NSW", expected_version=2))
    assert [item.property_id for item in service.list_public("perth", 20, None, org_dao).items] == [second.property_id]
    assert [item.property_id for item in service.list_public("sydney", 20, None, org_dao).items] == [first.property_id]


def test_backfill_restores_old_properties_without_changing_rows(property_context, organisation_context):
    dao, service, org, client, tables, _ = property_context
    org_dao, _, _, _ = organisation_context
    draft = service.create(org, "alice", PropertyCreate(title="Old draft"), "old")
    published = service.create(org, "alice", PropertyCreate(**complete_payload()), "published")
    active = service.publish(published, "alice", 1)
    for property in (draft, active):
        client.delete_item(TableName=tables[2], Key={"property_id": {"S": property.property_id}})
        assert dao.get_property_by_id(property.property_id) is None

    assert dao.backfill_lookup() == 2
    assert dao.backfill_lookup() == 0
    assert dao.get_property_by_id(draft.property_id) == draft
    assert dao.get_property_by_id(active.property_id) == active
    assert [item.property_id for item in service.list_public("Perth", 20, None, org_dao).items] == [active.property_id]
    service.delete_draft(draft, "alice", draft.version)
    assert dao.get_property_by_id(draft.property_id) is None
    assert dao.backfill_lookup() == 0
