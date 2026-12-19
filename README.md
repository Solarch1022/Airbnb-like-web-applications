# Airbnb-like booking API

FastAPI and DynamoDB power a local host and guest booking demo. A host can set up an
organisation and publish properties. Guests can check dates, book instantly or request
approval. Both booking modes share the same calendar and cancellation rules.

| Task | Start here |
| --- | --- |
| Run the demo on a fresh checkout | [Local setup](#local-setup) and [Postman walkthrough](#postman-walkthrough) |
| Call the API | [API reference and examples](docs/api-reference.md) · [Interactive Swagger UI](http://127.0.0.1:8080/docs) |
| Explain a booking or a failed request | [Sequence diagrams with Postman request numbers](docs/sequence-diagrams.md) |
| Check access across two organisations | [Permission matrix and isolated tests](docs/permission-matrix.md) |
| Review Phase 5 results and reproduce the race tests | [Verification and card evidence](docs/phase5-verification.md) |
| Follow the Runner in Chinese | [Postman 人工验收指南](docs/phase5-postman.md) |

## Local setup

Use Python 3.11, Docker Compose and a POSIX shell. Run from the repository root.
For [Phase 5](https://github.com/Solarch1022/Airbnb-like-web-applications/issues/18),
check out the **same revision** for the API, the setup script and both Postman files.
A server running only Phase 4 lacks the registration error handling tested by A03 and C03.

```bash
git rev-parse --short HEAD
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
docker compose up -d dynamodb-local
```

Once the database is ready, use the **same terminal** for setup and the API.
The exports below apply to this shell. No AWS account or copied `.env` file is needed.
Use a separate local database for demo work. If another project already uses either port,
resolve the conflict before starting.

```bash
export ENVIRONMENT=development AWS_REGION=us-east-1
export DYNAMODB_ENDPOINT_URL=http://127.0.0.1:8000
export AWS_ACCESS_KEY_ID=local AWS_SECRET_ACCESS_KEY=local AUTO_CREATE_TABLE=true
export JWT_SECRET_KEY="$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(48))')"
.venv/bin/python -m scripts.phase5_local
.venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8080
```

- **8000** serves DynamoDB Local. Compose uses an in-memory database. Restarting the
  database loses the demo records. Run the setup script again after a restart.
- **8080** serves the API. Check [health](http://127.0.0.1:8080/health) in a browser.
  Look for `"status":"ok"` and `"environment":"development"`. The schema is available at
  [OpenAPI JSON](http://127.0.0.1:8080/openapi.json) and [ReDoc](http://127.0.0.1:8080/redoc).
- The [setup script](scripts/phase5_local.py) prepares four accounts, two organisations
  and the Guest A membership. Expect `32 organisation permission checks passed.`
  It writes passwords on **your** machine in `../Airbnb-Phase5-本地测试账号.txt`.
  Keep the file private and outside the checkout. If the accounts already exist,
  reuse the original file. The script never resets their passwords.
- Keep Uvicorn in the foreground to see signup codes. Regenerating the signing key
  invalidates previously issued tokens. Sign in again after changing it.

## Postman walkthrough

Import the [collection](postman/Phase5-E2E.postman_collection.json) and the
[environment template](postman/Phase5-Local.postman_environment.json) into Postman
Desktop. Select **Phase 5 Local**. Leave `baseUrl` at `http://127.0.0.1:8080`.
Enter local values for `adminAPassword`, `guestAPassword`, `guestBPassword` and
`adminBPassword` from the matching sections of your generated file.

| Order | Action | Expected result |
| --- | --- | --- |
| A | Run the entire **A** folder locally, in order, for one iteration. | 103 passes through A103. A56 shows one 201 and one 409. A68 protects the replacement stay. A91 confirms date release. |
| B | For a new user, set an unused `signupEmail` such as `phase5.signup.001@example.com` and a local `signupPassword`. Send **B01** once. | One pass. Find the six-digit code for this address in the Uvicorn terminal. |
| C | Enter the code as `signupOtp` within ten minutes. Run the whole **C** folder once. | 13 passes through C13. A new admin publishes a listing and takes it offline. Clear the OTP afterwards. |

There are **117 saved requests**. Running the collection from A stops at A103.
B and C are separate because the user must retrieve a code. Keep variable persistence
off. Do not share passwords, tokens, codes, populated environments or raw run exports.
The [Chinese guide](docs/phase5-postman.md) covers expected failures, retained test
data and recovery after interrupted runs.

The optional [management page](http://127.0.0.1:8080/management) supports organisation
and property administration. [Public listings](http://127.0.0.1:8080/listings?city=Perth)
support date checks and instant checkout. Use the API or Postman for REQUEST decisions
and cancellation. The collection searches for `Phase5 Perth` and takes its listings offline at the end.

## Implementation guides

| Area | Guide |
| --- | --- |
| Identity and organisation access | [Authentication](docs/api-reference.md#authentication) · [Organisation onboarding](docs/organisation-onboarding.md) |
| Host operations | [Property records and deletion](docs/property-management.md) · [Readiness, publishing and search](docs/property-provisioning.md) |
| Calendar and reservations | [Availability](docs/availability.md) · [INSTANT booking](docs/instant-booking.md) · [REQUEST approval and cancellation](docs/booking-lifecycle.md) |

The [app factory](app/main.py) registers FastAPI routers. Dependencies resolve identity
and resource access. Services apply business rules. DAOs issue DynamoDB queries and
conditional transactions. Table names and token lifetimes are configurable in
[Settings](app/core/config.py). Table bootstrap requires `AUTO_CREATE_TABLE=true`
outside production. The console OTP sender, public example item routes and local
settings are for development.

## Running tests

Run from the repository root. Use a disposable local database for integration tests.
The item tests recreate the fixed `items_integration` table. The Phase 5 permission
fixtures use their own temporary tables.

```bash
# Unit tests
.venv/bin/python -m pytest -m "not integration"

# Integration tests only
docker compose up -d dynamodb-local
DYNAMODB_ENDPOINT_URL=http://127.0.0.1:8000 AUTO_CREATE_TABLE=false \
  .venv/bin/python -m pytest -m integration -rs

# Full suite
DYNAMODB_ENDPOINT_URL=http://127.0.0.1:8000 AUTO_CREATE_TABLE=false \
  .venv/bin/python -m pytest -rs
```

Check the skip summary. Integration tests can skip when DynamoDB Local is unavailable.
See the [permission test commands](docs/permission-matrix.md#verify-permissions-without-changing-the-demo-data)
for a focused check of authentication and authorisation.

The [example item script](examples/create_item_example.py) uses the
[in-memory mocks](tests/mocks.py) by default. Run `.venv/bin/python -m examples.create_item_example`
for a standalone example, or add `--real` with the local database settings above.
The optional `docker compose --profile api up --build` starts a separate containerised
API on 8080. Use only one API on that port at a time.
