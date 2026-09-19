# Task: backend-complete-audit-and-fix
- **Status**: IN_PROGRESS
- **Phase**: DB file update + deployment runbook

## Calls Made
| Step | Agent | Status | Output |
|------|-------|--------|--------|
| 7a | @database-optimizer (apply) | IN_PROGRESS | db/schema.sql + models updated |
| 7b | @devops-automator | IN_PROGRESS | deployment/migration runbook |
| 7c | agent-orchestator | PENDING | final answer |

## Confirmed facts for devops agent (verified from files)
- CI: .gitlab-ci.yml single build-and-deploy; builds docker, stops old, runs new container (network=host), env: DATABASE_URL=$REF_DATABASE_URL, SECRET_KEY, ALGORITHM=HS256, ACCESS_TOKEN_EXPIRE_MINUTES (DEAD var — code ignores), SEED_ADMIN_*; then `docker exec ... python seed_admin.py`. Deploys on main/reference.
- Dockerfile: python:3.12-slim, libpq-dev, uvicorn main:app --port 8001.
- Storage volume: -v /home/aumble/ekdant_storage:/app/storage.
- seed_admin.py uses Base.metadata.create_all (idempotent, seeds roles/permissions/admin).
- schema.sql is the canonical DDL the VM Postgres was created from.

## Blockers
- none