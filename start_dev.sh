#!/usr/bin/env bash
# -----------------------------------------------------------------------------
# start_dev.sh - Start PostgreSQL (user-space) and the EkDant FastAPI backend
#
# Usage:
#   ./start_dev.sh            # start both PostgreSQL and the API
#   ./start_dev.sh db         # start only PostgreSQL
#   ./start_dev.sh api        # start only the API (assumes db is running)
#   ./start_dev.sh stop       # stop the API
# -----------------------------------------------------------------------------
set -e

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$PROJECT_DIR/.venv/bin"

# --- User-space PostgreSQL (portable install without root) -------------------
PGHOME="$PROJECT_DIR/.pg16"
PGDATA="$PROJECT_DIR/.pgdata"
SOCKET_DIR="$PROJECT_DIR/.pgsocket"     # created OUTSIDE PGDATA so initdb sees an empty dir
PGPORT=5432
export LD_LIBRARY_PATH="$PGHOME/usr/lib/postgresql/16/lib:$PGHOME/usr/lib/x86_64-linux-gnu:$LD_LIBRARY_PATH"
PGBIN="$PGHOME/usr/lib/postgresql/16/bin"

start_db() {
    # initdb requires an empty / non-existent target directory, so the socket
    # dir must live OUTSIDE PGDATA (see SOCKET_DIR above).
    if [ ! -d "$PGDATA" ]; then
        echo "[db] Initializing PostgreSQL data directory..."
        "$PGBIN/initdb" -D "$PGDATA" -U aut007 --encoding=UTF8 --locale=C -A trust >/dev/null 2>&1
    fi

    # --- Restore auth + connection configuration (idempotent) ---
    mkdir -p "$SOCKET_DIR"
    cat > "$PGDATA/pg_hba.conf" << 'HBA'
# TYPE  DATABASE        USER            ADDRESS                 METHOD
local   all             all                                     trust
host    all             all             127.0.0.1/32            md5
host    all             all             ::1/128                 md5
HBA
    # postgresql.auto.conf is appended by ALTER SYSTEM / each run; guard against dupes
    grep -q "unix_socket_directories" "$PGDATA/postgresql.auto.conf" 2>/dev/null || \
        echo "unix_socket_directories = '$SOCKET_DIR'" >> "$PGDATA/postgresql.auto.conf"
    grep -q "^listen_addresses" "$PGDATA/postgresql.auto.conf" 2>/dev/null || \
        echo "listen_addresses = 'localhost'" >> "$PGDATA/postgresql.auto.conf"
    grep -q "^port" "$PGDATA/postgresql.auto.conf" 2>/dev/null || \
        echo "port = $PGPORT" >> "$PGDATA/postgresql.auto.conf"

    "$PGBIN/pg_ctl" -D "$PGDATA" status >/dev/null 2>&1 && \
        echo "[db] PostgreSQL already running" || {
        "$PGBIN/pg_ctl" -D "$PGDATA" -l "$PGDATA/logfile" start >/dev/null 2>&1
        echo "[db] PostgreSQL started (localhost:$PGPORT)"
    }

    # Ensure app role + database exist
    "$PGBIN/psql" -h "$SOCKET_DIR" -p "$PGPORT" -U aut007 -d postgres -v ON_ERROR_STOP=0 -c \
        "DO \$\$ BEGIN IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='postgres') THEN CREATE ROLE postgres WITH SUPERUSER LOGIN PASSWORD 'qwerty'; END IF; END \$\$;" >/dev/null 2>&1
    "$PGBIN/psql" -h "$SOCKET_DIR" -p "$PGPORT" -U aut007 -d postgres -tc \
        "SELECT 1 FROM pg_database WHERE datname='ekdant_school_db'" | grep -q 1 || \
        "$PGBIN/psql" -h "$SOCKET_DIR" -p "$PGPORT" -U aut007 -d postgres -c "CREATE DATABASE ekdant_school_db OWNER postgres;" >/dev/null 2>&1
    echo "[db] Ready - connection: postgresql+asyncpg://postgres:qwerty@localhost:5432/ekdant_school_db"
}

start_api() {
    if [ ! -d "$VENV" ]; then
        echo "[api] ERROR: no .venv found. Run: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt"
        exit 1
    fi
    echo "[api] Starting uvicorn on http://127.0.0.1:8000 ..."
    exec "$VENV/uvicorn" main:app --reload --host 0.0.0.0 --port 8000
}

stop_api() {
    pkill -f "uvicorn main:app" 2>/dev/null || true
    echo "[api] Stopped."
}

case "${1:-all}" in
    db)    start_db ;;
    api)   start_api ;;
    stop)  stop_api ;;
    all)   start_db; start_api ;;
    *)     echo "Usage: $0 [all|db|api|stop]"; exit 1 ;;
esac