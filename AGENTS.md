# AGENTS.md — EkDant School Management Backend

## What This Is

FastAPI (Python 3.12) async backend for a school management system. PostgreSQL via SQLAlchemy 2.0 + asyncpg. ~44 tables, ~73+ admin routes, plus parent/student/teacher read-only portals. Permission-based RBAC with granular permission codes.

## Essential Commands

```bash
# Start everything (user-space PostgreSQL + API with --reload)
./start_dev.sh          # or: ./start_dev.sh all
./start_dev.sh db       # PostgreSQL only
./start_dev.sh api      # API only (uvicorn --reload on :8000)
./start_dev.sh stop     # kill uvicorn (pkill -f "uvicorn main:app")

# Full DB reset (destroys ALL data; also resets auto-increment sequences)
./rebuild_db.sh
# Internally runs: DROP SCHEMA → schema.sql → seed_admin.py → seed_demo.py

# Seed admin + permissions only (idempotent, safe to re-run)
python seed_admin.py

# Launch API detached (no reload, logs to /tmp/opencode/uvicorn.log)
./launch_api.sh

# App connection string
postgresql+asyncpg://postgres:qwerty@localhost:5432/ekdant_school_db
```

**There is no test suite.** No pytest, no test files. If you add tests, use `httpx.AsyncClient` with `ASGITransport(app)` against a dedicated test DB.

**Debugging gotcha:** `main.py` installs a global exception handler that returns a generic 500 for *every* uncaught error. The real exception is only printed to uvicorn stderr — with `launch_api.sh` that's `/tmp/opencode/uvicorn.log`.

## Direct PostgreSQL Access

Postgres runs userspace (`.pg16/`, `.pgdata/`, `.pgsocket/`), not system Postgres:
- TCP works: `psql "postgresql://postgres:qwerty@localhost:5432/ekdant_school_db"`
- Or via the custom socket dir: `$PGBIN/psql -h .pgsocket -U postgres -d ekdant_school_db`
- Plain `psql ekdant_school_db` fails (no default `/var/run/postgresql` socket exists).

## Environment

Required `.env` vars (app crashes at import if missing — `config/settings.py` calls `sys.exit(1)`):

| Variable | Required | Notes |
|---|---|---|
| `DATABASE_URL` | yes | asyncpg URL |
| `SECRET_KEY` | yes | 64+ char random string for JWT signing |
| `SEED_ADMIN_PASSWORD` | yes | |
| `SEED_ADMIN_EMAIL` | no | default `admin@ekdant.edu` |
| `SEED_ADMIN_PHONE` | no | |
| `JWT_ALGORITHM` | no | hardcoded `HS256` in settings (ignored from env) |
| `JWT_EXPIRY_HOURS` | no | default `8` |
| `CORS_ORIGINS` | no | comma-separated; defaults include localhost:3000/5173 + a LAN dev IP |

**Gotcha:** `config/settings.py` defaults `JWT_EXPIRY_HOURS` to `8`, but `.env.example` says `24`. The CI passes `ACCESS_TOKEN_EXPIRE_MINUTES` which the code never reads. Trust `settings.py` as source of truth.

**Gotcha:** `config/database.py` reads `DATABASE_URL` directly from `os.environ` (not from `config.settings`) to avoid circular imports. It depends on `main.py` importing settings first. Don't reorder imports in `main.py`.

## Architecture

```
main.py                  ← FastAPI app, CORS, global exception handler, router mounts, /storage static
config/
  settings.py            ← fail-fast env validation (imports kill the process if vars missing)
  database.py            ← async engine + session factory (no pool tuning currently)
  security.py            ← bcrypt hashing via passlib
app/
  api/
    dependencies.py      ← auth + RBAC: get_current_user, require_permission(), require_admin, etc.
    v1/
      admin.py           ← ~1977 lines, bulk of admin endpoints (CRUD for all modules)
      auth.py            ← POST /auth/login, JWT creation (uses PyJWT, not python-jose)
      teacher.py         ← teacher workbench (grades, attendance, diary, performance logs)
      student.py         ← student portal (read-only)
      parent.py          ← parent portal (read-only, scoped to own children)
      operations.py      ← transport, library, timetable, HR leave, dashboard
      access_control.py  ← role/permission management (uses python-jose for decode)
      notifications.py   ← public notice endpoints
      public_gallery.py  ← unauthenticated gallery feed
      public_admission_form.py ← public admission application
      public.py          ← misc public endpoints
  models/                ← SQLAlchemy 2.0 mapped_column style, 1:1 with db/schema.sql
  schemas/               ← Pydantic v2 request/response models
  services/              ← fee_cron, payroll_engine, notification_cron, seed_permissions
db/
  schema.sql             ← canonical DDL (44 tables), loaded by rebuild_db.sh
```

## Key Patterns

### Auth Flow
- Token issued by **PyJWT** (`import jwt` in `auth.py`)
- Token decoded by **python-jose** (`from jose import jwt` in `dependencies.py`)
- Two different JWT libraries — this is a known issue. Pick one if refactoring.
- `get_current_user` loads user + all roles + all permissions via `selectinload` on every request
- Token payload: `{"sub": "<user_id>", "role": "<resolved_role>", "exp": <timestamp>}` — ADMIN/SUPER_ADMIN both resolve to `"ADMIN"`
- Login accepts email or phone number in the `username` field

### RBAC
- `require_permission("fee:read")` — factory that returns a FastAPI dependency
- `require_admin` — accepts both ADMIN and SUPER_ADMIN (no distinction in code)
- `require_any_staff` — any user with at least one permission
- `require_teacher`, `require_student`, `require_parent` — role-specific gates
- ADMIN/SUPER_ADMIN implicitly hold `*` (all permissions)
- Custom roles are created via `/admin/access/roles` and granted specific permission codes

### Router Mounting (main.py)
```python
app.include_router(admin.router)           # /admin/*
app.include_router(access_control.router)  # /admin/access/*
app.include_router(operations.router)      # /admin/* (transport, library, etc.)
app.include_router(teacher.router)         # /teacher/*
app.include_router(auth.router)            # /auth/*
app.include_router(notifications.router)   # /notifications/*
app.include_router(student.router)         # /student/portal/*
app.include_router(parent.router)          # /parent/portal/*
app.include_router(public_gallery.public_router)  # /gallery/public
app.include_router(public_admission_form.router)  # /public/admissions/*
app.include_router(public.router)          # misc public
```

**Important:** `operations.py` also mounts on `/admin` prefix. Two routers share the same prefix — check `operations.py` when adding admin endpoints to avoid path collisions.

### Database
- `db/schema.sql` is the canonical DDL. ORM models claim 1:1 but are missing ~28 indexes defined in the SQL.
- `seed_admin.py` runs `Base.metadata.create_all` — creates tables from ORM, not from `schema.sql`.
- `rebuild_db.sh` runs `schema.sql` first, then `seed_admin.py` on top, then resets auto-increment sequences.
- No Alembic. Schema changes require `rebuild_db.sh` (destroys data).
- UUIDs generated by PostgreSQL `uuid-ossp` extension, not Python-side.
- `admins` and `teachers` PK doubles as the FK to `users.id` (1:1). **`students` is different**: PK is an independent UUID, with an optional unique `user_id` FK — student logins are not required and enrollments link to students directly.
- `db/schema.sql.new` is an empty placeholder file — ignore it; `db/schema.sql` is the only schema.

### File Uploads
- Gallery uploads saved to `storage/gallery/public/{uuid}.{ext}`
- `main.py` mounts `storage/` as public static files
- No MIME validation, no size limits — known security issue

## Known Issues (Don't Repeat These)

1. **Teacher IDOR** — `teacher.py` endpoints verify teacher role but not class-section assignment. Any teacher can access any student's data.
2. **Privilege escalation** — `access_control.py` gated by `require_admin` (ADMIN or SUPER_ADMIN). Any ADMIN can grant SUPER_ADMIN to anyone.
3. **No rate limiting** on login or public endpoints.
4. **Fee collection race condition** — no `SELECT FOR UPDATE` on fee status rows.
5. **Two JWT libraries** — PyJWT issues tokens, python-jose verifies them.
6. **Money as float** — `Mapped[float]` for `Numeric` columns causes rounding drift.
7. **No pagination** on most list endpoints.
8. **N+1 queries** — per-row `db.get()` in loops instead of joins.
9. **`config/database.py`** reads env directly instead of from `config.settings`.

## Adding New Endpoints

1. Create schema in `app/schemas/` (Pydantic BaseModel)
2. Add router function in appropriate `app/api/v1/` file
3. Use `Depends(require_permission("scope:action"))` for permission gating
4. Use `Depends(get_async_db)` for database session
5. Register router in `main.py` if new file
6. If adding a new model, import it in `app/models/__init__.py`

## CI/CD

GitLab CI (`.gitlab-ci.yml`): single `build-and-deploy` stage. Builds Docker image, stops old container, runs new one with env vars, runs `seed_admin.py`. Deploys on `main` or `reference` branches. No test stage.

Docker: `python:3.12-slim`, installs `libpq-dev` for asyncpg. Runs uvicorn on port 8001 (note: dev runs on 8000).