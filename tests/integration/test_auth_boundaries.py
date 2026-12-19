"""Authentication boundaries with real sessions in isolated DynamoDB Local tables."""

from secrets import token_urlsafe
from uuid import uuid4

import jwt

from scripts.phase5_local import post


def pending_signup(api, inbox):
    email = f"signup-{uuid4().hex}@example.com"
    post(api, "/auth/signup", {"email": email})
    code = inbox.codes.pop(email)
    wrong = "000000" if code != "000000" else "111111"
    assert not post(api, "/auth/verify", {"email": email, "code": wrong}).get("registration_token")
    verification = post(api, "/auth/verify", {"email": email, "code": code})
    return email, {
        "registration_token": verification["registration_token"],
        "first_name": "Local",
        "last_name": "Guest",
        "password": token_urlsafe(24),
    }


def test_registration_token_validation_and_single_use(local_api):
    api, inbox, cfg = local_api
    _, signup = pending_signup(api, inbox)
    token = signup["registration_token"]
    claims = jwt.decode(token, cfg.jwt_secret_key, algorithms=["HS256"])

    def rejected(candidate, case):
        response = api.post("/auth/complete-signup", json={**signup, "registration_token": candidate})
        assert response.status_code == 401, case
        assert response.json() == {"detail": "Invalid or expired registration token"}, case

    rejected("not-a-token", "malformed")
    invalid = {
        "expired": {**claims, "iat": claims["iat"] - 3600, "exp": claims["iat"] - 1},
        "wrong purpose": {**claims, "purpose": "refresh"},
        "invalid timestamp": {**claims, "exp": []},
        "invalid email": {**claims, "email": 123},
        "different account": {**claims, "account_id": str(uuid4())},
        "unknown registration": {**claims, "jti": str(uuid4())},
    }
    for field in ("account_id", "email", "purpose", "jti", "iat", "exp"):
        invalid[f"missing {field}"] = {k: v for k, v in claims.items() if k != field}
    for case, payload in invalid.items():
        rejected(jwt.encode(payload, cfg.jwt_secret_key, algorithm="HS256"), case)

    # Invalid submissions must leave the original registration usable exactly once.
    result = post(api, "/auth/complete-signup", signup)
    assert bool(result.get("refresh_token"))
    rejected(token, "replay")


def test_deactivation_rejects_existing_refresh_and_access_tokens(local_api, ddb_client):
    api, inbox, cfg = local_api
    email, signup = pending_signup(api, inbox)
    post(api, "/auth/complete-signup", signup)
    assert api.post("/auth/login", json={"email": email, "password": "incorrect"}).status_code == 400
    login = post(api, "/auth/login", {"email": email, "password": signup["password"]})
    refresh = {"refresh_token": login["refresh_token"]}
    assert api.post("/auth/refresh", json={"refresh_token": signup["registration_token"]}).status_code == 401
    access = post(api, "/auth/refresh", refresh)
    headers = {"Authorization": "Bearer " + access["access_token"]}
    me = api.get("/auth/me", headers=headers)
    assert me.status_code == 200

    # Leave the session active, changing only the account created in this test.
    ddb_client.update_item(
        TableName=cfg.dynamodb_accounts_table_name,
        Key={"id": {"S": me.json()["account_id"]}},
        UpdateExpression="SET #status = :inactive",
        ConditionExpression="email = :email AND #status = :active",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={
            ":email": {"S": email}, ":active": {"S": "active"}, ":inactive": {"S": "deactivated"},
        },
    )
    response = api.post("/auth/refresh", json=refresh)
    assert response.status_code == 401
    assert "access_token" not in response.json()
    assert api.get("/auth/me", headers=headers).status_code == 401
