"""Prepare the four Phase 5 identities on DynamoDB Local. Run with python -m scripts.phase5_local."""

from configparser import ConfigParser
from datetime import datetime, timezone
import os
from pathlib import Path
from secrets import token_urlsafe

from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.dao.account_dao import _to_dynamodb_item, get_account_dao
from app.dao.organisation_dao import get_organisation_dao
from app.main import create_app
from app.models.organisation import Membership
from app.services.email_service import get_email_service


EMAILS = {
    "Admin A": "phase5.admin.a@example.com",
    "Guest A": "phase5.guest.a@example.com",
    "Guest B": "phase5.guest.b@example.com",
    "Admin B": "phase5.admin.b@example.com",
}
ORGS = {"Admin A": "Phase 5 Organisation A", "Admin B": "Phase 5 Organisation B"}
LOCAL_ENDPOINTS = {"http://127.0.0.1:8000", "http://localhost:8000"}
# Keep plaintext test credentials outside the checkout. Never include tokens.
CREDENTIALS = Path(__file__).resolve().parents[2] / "Airbnb-Phase5-本地测试账号.txt"


def require_local():
    cfg = get_settings()
    if (cfg.environment not in {"development", "test"}
            or cfg.dynamodb_endpoint_url not in LOCAL_ENDPOINTS
            or (cfg.aws_access_key_id, cfg.aws_secret_access_key) != ("local", "local")):
        raise RuntimeError("Use DynamoDB Local on port 8000 and local test credentials only.")
    return cfg


class Inbox:
    """Replace email delivery only. The application still issues and verifies each OTP."""

    def __init__(self):
        self.codes = {}

    def send_verification_code(self, email, code):
        self.codes[email] = code


def local_passwords(path):
    require_local()
    config = ConfigParser(interpolation=None)
    if not path.exists():
        if any(get_account_dao().get_account_by_email(email) for email in EMAILS.values()):
            raise RuntimeError("A demo account exists. Restore its original local credentials file.")
        for role, email in EMAILS.items():
            config[role] = {"email": email, "password": token_urlsafe(24),
                            "organisation": ORGS.get(role, ORGS["Admin A"] if role == "Guest A" else "None")}
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as out:
            out.write("# Phase 5 · 本地测试专用。请勿提交、分享或录入视频。\n")
            config.write(out)
    else:
        if path.is_symlink() or path.stat().st_mode & 0o077:
            raise RuntimeError("Use a private credentials file accessible only by its owner.")
        config.read(path, encoding="utf-8")
    if any(config[role]["email"] != email or not config[role]["password"] for role, email in EMAILS.items()):
        raise RuntimeError("Check the local Phase 5 account settings.")
    return {role: config[role]["password"] for role in EMAILS}


def post(api, route, payload, headers=None):
    response = api.post(route, json=payload, headers=headers)
    response.raise_for_status()
    return response.json()


def sign_in(api, email, password):
    login = post(api, "/auth/login", {"email": email, "password": password})
    tokens = post(api, "/auth/refresh", {"refresh_token": login["refresh_token"]})
    return {"Authorization": "Bearer " + tokens["access_token"]}


def add_member(account_id, organisation_id):
    """There is no membership invitation API. Never change an existing role."""
    cfg = require_local()
    dao = get_organisation_dao()
    existing = dao.get_membership(account_id, organisation_id)
    if existing:
        if existing.role != "member" or existing.status != "active":
            raise RuntimeError("Guest A has an unexpected existing membership.")
        return
    now = datetime.now(timezone.utc)
    member = Membership(account_id=account_id, organisation_id=organisation_id,
                        role="member", status="active", created_at=now, updated_at=now)
    dao._client.put_item(
        TableName=cfg.dynamodb_memberships_table_name,
        Item=_to_dynamodb_item(member.model_dump()),
        ConditionExpression="attribute_not_exists(account_id)",
    )


def prepare(api, inbox, passwords):
    require_local()
    headers, ids, orgs = {}, {}, {}
    for role, email in EMAILS.items():
        if not get_account_dao().get_account_by_email(email):
            post(api, "/auth/signup", {"email": email})
            result = post(api, "/auth/verify", {"email": email, "code": inbox.codes.pop(email)})
            if not result.get("registration_token"):
                raise RuntimeError(f"Verification failed for {role}")
            first, last = role.split()
            post(api, "/auth/complete-signup", {
                "registration_token": result["registration_token"], "password": passwords[role],
                "first_name": first, "last_name": last,
            })
        headers[role] = sign_in(api, email, passwords[role])
        me = api.get("/auth/me", headers=headers[role]).raise_for_status().json()
        ids[role] = me["account_id"]

    for admin, name in ORGS.items():
        result = post(api, "/organisations", {"name": name}, {
            **headers[admin], "Idempotency-Key": "phase5-org-" + admin[-1].lower(),
        })
        if (result["organisation"]["created_by"] != ids[admin]
                or result["organisation"]["name"] != name or result["membership"]["role"] != "admin"):
            raise RuntimeError(f"Unexpected organisation for {admin}")
        orgs[admin] = result["organisation"]["organisation_id"]
    if len(set(ids.values())) != 4 or len(set(orgs.values())) != 2:
        raise RuntimeError("Expected four distinct users and two distinct organisations.")
    add_member(ids["Guest A"], orgs["Admin A"])
    return headers, ids, orgs


def verify_scope(api, users, orgs):
    """Both directions, four actors, four read operations. Do not change demo data."""
    for admin, org_id in orgs.items():
        for role, headers in users.items():
            is_admin = role == admin
            member = is_admin or (role == "Guest A" and admin == "Admin A")
            for path, allowed in (
                ("", member), ("/admin", is_admin), ("/properties", member), ("/bookings", is_admin),
            ):
                response = api.get(f"/organisations/{org_id}{path}", headers=headers)
                if response.status_code != (200 if allowed else 403):
                    raise RuntimeError(f"Unexpected scope for {role} on {ORGS[admin]}{path}")
    print("32 organisation permission checks passed.")


def main():
    require_local()
    app = create_app()
    inbox = Inbox()
    app.dependency_overrides[get_email_service] = lambda: inbox
    with TestClient(app) as api:
        headers, _, orgs = prepare(api, inbox, local_passwords(CREDENTIALS))
        for role, auth in headers.items():
            contexts = api.get("/me/organisations", headers=auth).raise_for_status().json()
            actual = {(c["organisation"]["organisation_id"], c["membership"]["role"]) for c in contexts}
            expected = {(orgs[role], "admin")} if role in orgs else set()
            if role == "Guest A":
                expected = {(orgs["Admin A"], "member")}
            if actual != expected:
                raise RuntimeError(f"Unexpected organisation scope for {role}. No memberships removed.")
            print(f"{role} verified ({len(actual)} organisation memberships)")
        verify_scope(api, headers, orgs)
    print("Local login details saved in", CREDENTIALS)


if __name__ == "__main__":
    main()
