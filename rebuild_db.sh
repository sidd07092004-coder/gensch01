#!/usr/bin/env bash
# -----------------------------------------------------------------------------
# rebuild_db.sh - Reproducibly tear down and rebuild the EkDant database.
#
# Steps:
#   1. Drops and recreates the public schema (removes ALL data).
#   2. Loads db/schema.sql (44 tables, 1:1 with SQLAlchemy models).
#   3. Seeds roles + permission catalog + master admin (seed_admin.py).
#   4. Seeds reference demo data (sessions, classes, users, fee structures,
#      receipts, parent links, timetables, etc.) via seed_demo.py.
#
# Prereq: PostgreSQL must be running (./start_dev.sh db) and .venv present.
# Usage:  ./rebuild_db.sh
# -----------------------------------------------------------------------------
set -e
PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR"

export LD_LIBRARY_PATH="$PROJECT_DIR/.pg16/usr/lib/postgresql/16/lib:$PROJECT_DIR/.pg16/usr/lib/x86_64-linux-gnu:$LD_LIBRARY_PATH"
PGBIN="$PROJECT_DIR/.pg16/usr/lib/postgresql/16/bin"
SOCKET_DIR="$PROJECT_DIR/.pgsocket"

echo "[rebuild] Dropping & recreating public schema..."
"$PGBIN/psql" -h "$SOCKET_DIR" -U postgres -d ekdant_school_db -v ON_ERROR_STOP=1 \
    -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public; GRANT ALL ON SCHEMA public TO public;"

echo "[rebuild] Loading db/schema.sql (tables + extension + base roles + demo inserts)..."
"$PGBIN/psql" -h "$SOCKET_DIR" -U postgres -d ekdant_school_db -v ON_ERROR_STOP=1 \
    -f "$PROJECT_DIR/db/schema.sql" >/dev/null

echo "[rebuild] Seeding roles + permissions + master admin..."
"$PROJECT_DIR/.venv/bin/python" "$PROJECT_DIR/seed_admin.py"

echo "[rebuild] Resetting auto-increment sequences for clean IDs..."
for seq in classes sections academic_sessions class_sections subjects class_subjects \
            student_academic_enrollments student_fee_structures transport_bus_routes transport_bus_stops; do
    "$PGBIN/psql" -h "$SOCKET_DIR" -U postgres -d ekdant_school_db -qtAc \
        "SELECT setval(pg_get_serial_sequence('$seq','id'), 1, false) WHERE pg_get_serial_sequence('$seq','id') IS NOT NULL;" >/dev/null 2>&1 || true
done

if [ -f "$PROJECT_DIR/seed_demo.py" ]; then
    echo "[rebuild] Seeding demo data..."
    "$PROJECT_DIR/.venv/bin/python" "$PROJECT_DIR/seed_demo.py"
fi

echo "[rebuild] Done. Database rebuilt successfully."