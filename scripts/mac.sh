#!/bin/bash
# Open Karaoke Studio - run it on an Apple silicon Mac, without Docker
# Docker on a Mac can't use the Mac's GPU. This does what docker-compose.yml does
# (install, migrate, start everything), with the same .env, ports and song folder.
#
# What it installs, and where:
#   backend/venv, frontend/node_modules   the app's own packages
#   mac-data/                             database, AI models, logs (more in backend/logs)
#   Python 3.13                           uv's own copy, in uv's folder in your home
#   Homebrew packages                     asks first, and only for what's missing
# Nothing starts at login.

set -e

export PATH="/opt/homebrew/bin:$PATH:/usr/sbin:/sbin"
export LC_ALL=en_US.UTF-8 # Postgres won't start on macOS without a locale

# Run from the project root, wherever the script is called from
cd "$(dirname "$0")/.."
ROOT=$(/bin/pwd -P) # not bash's own pwd, which keeps ~/Code when the folder is ~/code
DATA="$ROOT/mac-data"
VENV="$ROOT/backend/venv"

GREEN='\033[0;32m'
BLUE='\033[0;34m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

fail() {
    echo -e "${RED}❌ $1${NC}"
    shift
    for line in "$@"; do echo "   $line"; done
    exit 1
}

# A setting from .env, without running the file as a script
from_env() {
    local value
    value=$(grep -E "^$1=" .env 2> /dev/null | tail -n 1 | cut -d= -f2-) || true
    value=${value%$'\r'}
    case $value in
        \"*\"*) value=${value#\"} && value=${value%%\"*} ;;
        \'*\'*) value=${value#\'} && value=${value%%\'*} ;;
        *) value=${value%%[[:space:]]#*} ;;
    esac
    echo "$value"
}

# The shell's value, else the one in .env, else the default
setting() {
    local value=${!1}
    [ -n "$value" ] || value=$(from_env "$1")
    echo "${value:-$2}"
}

WEB_PORT=$(setting WEB_PORT 5192)
API_PORT=$(setting API_PORT 15123)
DB_PORT=$(setting DB_PORT 15432)
DB_NAME=$(setting POSTGRES_DB karaoke)
DB_USER=$(setting POSTGRES_USER karaoke_user)
DB_PASSWORD=$(setting POSTGRES_PASSWORD karaoke_pass)

# --- Checks ---

check_mac() {
    [ "$(uname -s)" = "Darwin" ] || fail "This script is for a Mac. Elsewhere, use ./scripts/docker-prod.sh"
    [ "$(sysctl -n hw.optional.arm64 2> /dev/null)" = "1" ] ||
        fail "This needs an Apple silicon Mac (M1 or newer). On an Intel Mac, use ./scripts/docker-prod.sh"
}

check_env() {
    [ -f ".env" ] || fail ".env not found" \
        "Create it from the example and fill in the secrets:" "  cp .env.example .env"

    local missing=() var value
    for var in JWT_SECRET_KEY SECRET_KEY CORS_ORIGINS; do
        value=$(from_env "$var")
        if [ -z "$value" ] || [[ "$value" == change-me* ]]; then
            missing+=("$var")
        fi
    done
    [ ${#missing[@]} -eq 0 ] || fail "Set these in .env first: ${missing[*]}" \
        "Generate a secret with:  openssl rand -hex 32"

    if [ -z "$(from_env ADMIN_USERNAME)" ] || [ -z "$(from_env ADMIN_PASSWORD)" ]; then
        echo -e "${YELLOW}⚠️  ADMIN_USERNAME / ADMIN_PASSWORD aren't set in .env.${NC}"
        echo "   Fine if an admin already exists; on a fresh install nobody can sign in."
        echo ""
    fi
}

# The Postgres that made mac-data/postgres, since another major version can't open
# it. For a new database: one that's installed already, else the one Docker uses.
find_postgres() {
    local version
    if [ -f "$DATA/postgres/PG_VERSION" ]; then
        version=$(cat "$DATA/postgres/PG_VERSION")
    else
        for version in 15 16 17 18 none; do
            [ ! -x "/opt/homebrew/opt/postgresql@$version/bin/initdb" ] || break
        done
        [ "$version" != "none" ] || version=15
    fi
    PG_FORMULA="postgresql@$version"
    PG_BIN="/opt/homebrew/opt/$PG_FORMULA/bin"
}

check_tools() {
    command -v brew > /dev/null || fail "Homebrew not found" "Install it from https://brew.sh"

    local missing=() tool answer
    for tool in uv node pnpm ffmpeg; do
        command -v "$tool" > /dev/null || missing+=("$tool")
    done
    [ -x "$PG_BIN/initdb" ] || missing+=("$PG_FORMULA")
    [ ${#missing[@]} -gt 0 ] || return 0

    echo -e "${YELLOW}Missing from this Mac: ${missing[*]}${NC}"
    [ -t 0 ] || fail "Install them first:" "  brew install ${missing[*]}"
    read -r -p "Install with Homebrew, for the whole Mac? [y/N] " answer
    [[ "$answer" == [yY]* ]] || fail "Nothing installed. When you're ready:" "  brew install ${missing[*]}"
    brew install "${missing[@]}"
}

port_busy() { lsof -nP -iTCP:"$1" -sTCP:LISTEN > /dev/null 2>&1; }

check_port() {
    ! port_busy "$2" || fail "Port $2 is in use by another program" \
        "Stop that program, or set another $1 in .env"
}

# --- Processes: one pid file each, in mac-data/run ---

# Whether the pid on a file's first line is a program from this folder. After a
# restart of the Mac the number can belong to something else.
is_ours() {
    local pid
    pid=$(head -n 1 "$1" 2> /dev/null) && [ -n "$pid" ] || return 1
    [[ "$(ps -ww -o command= -p "$pid" 2> /dev/null)" == *"$ROOT/"* ]]
}

running() { is_ours "$DATA/run/$1.pid"; }
db_running() { is_ours "$DATA/postgres/postmaster.pid"; }

# start NAME FOLDER COMMAND...: in the background, output to mac-data/logs/NAME.log
start() {
    local name=$1 folder=$2
    shift 2
    ! running "$name" || return 0
    (cd "$folder" && exec nohup "$@" >> "$DATA/logs/$name.log" 2>&1 < /dev/null) &
    echo $! > "$DATA/run/$name.pid"
}

# stop NAME SECONDS: ask it to stop, and make it after that long. If an earlier stop
# was interrupted, wait for that one: asking the worker twice kills the song it's on.
stop() {
    local pid waited=0
    if running "$1"; then
        pid=$(cat "$DATA/run/$1.pid")
        [ -f "$DATA/run/$1.stopping" ] || kill -TERM "$pid"
        touch "$DATA/run/$1.stopping"
        while kill -0 "$pid" 2> /dev/null; do
            # A second signal has the worker kill its lanes; the song starts over next time
            [ $waited -ne "$2" ] || kill -TERM "$pid" 2> /dev/null || true
            [ $waited -ne $(($2 + 10)) ] || kill -KILL "$pid" 2> /dev/null || true
            sleep 1
            waited=$((waited + 1))
        done
    fi
    rm -f "$DATA/run/$1.pid" "$DATA/run/$1.stopping"
}

wait_for_page() {
    local _
    for _ in $(seq 1 60); do
        ! curl -fs -o /dev/null "$2" || return 0
        running "$1" || break
        sleep 1
    done
    echo -e "${RED}❌ The $1 didn't start. The end of mac-data/logs/$1.log:${NC}"
    tail -n 15 "$DATA/logs/$1.log"
    down
    exit 1
}

# --- Steps ---

# Skipped while nothing it reads has changed, so a start works without internet
install_packages() {
    local wanted
    wanted=$(cat backend/requirements*.txt backend/requirements.lock frontend/pnpm-lock.yaml | shasum)
    if [ -x "$VENV/bin/python" ] && [ -d frontend/node_modules ] &&
        [ "$(cat "$DATA/run/installed" 2> /dev/null)" = "$wanted" ]; then
        return 0
    fi

    rm -f "$DATA/run/installed"
    echo -e "${BLUE}📦 Installing packages (several GB the first time)...${NC}"
    [ -x "$VENV/bin/python" ] || uv venv --python 3.13 "$VENV"

    # The locked versions, minus the packages requirements-mac.txt replaces
    local replaced
    replaced=$(sed -nE 's/^([a-z0-9-]+).*==.*/\1/p' backend/requirements-mac.txt | paste -sd '|' -)
    grep -vE "^($replaced)==" backend/requirements.lock > "$DATA/run/requirements.lock"
    uv pip install --python "$VENV/bin/python" -r backend/requirements.txt \
        --override backend/requirements-mac.txt -c "$DATA/run/requirements.lock"

    (cd frontend && CI=true pnpm install --frozen-lockfile)
    echo "$wanted" > "$DATA/run/installed"
}

build_frontend() {
    echo -e "${BLUE}🏗️  Building the web app...${NC}"
    # Empty, so the pages use the address they were opened at whatever
    # frontend/.env.local (from dev-tmux.sh) says
    export VITE_BACKEND_URL=
    local var
    for var in VITE_DEMO_RECORDING_URL VITE_DOCS_URL VITE_PUBLIC_URL; do
        export "$var=$(from_env $var)"
    done
    (cd frontend && pnpm run build > "$DATA/logs/build.log" 2>&1) ||
        fail "The web app didn't build. See mac-data/logs/build.log"
}

start_database() {
    if [ ! -f "$DATA/postgres/PG_VERSION" ]; then
        echo -e "${BLUE}🗄️  Creating the database...${NC}"
        "$PG_BIN/initdb" -D "$DATA/postgres" -U "$DB_USER" --encoding=UTF8 \
            --auth=scram-sha-256 --pwfile=<(echo "$DB_PASSWORD") > "$DATA/logs/initdb.log"
    fi
    # This Mac only, like Docker's
    db_running || "$PG_BIN/pg_ctl" -D "$DATA/postgres" -l "$DATA/logs/postgres.log" -w \
        -o "-p $DB_PORT -c listen_addresses=127.0.0.1 -c unix_socket_directories=''" start > /dev/null ||
        fail "The database didn't start. See mac-data/logs/postgres.log"

    export PGHOST=127.0.0.1 PGPORT=$DB_PORT PGUSER=$DB_USER PGPASSWORD=$DB_PASSWORD
    "$PG_BIN/psql" -d postgres -Atc "SELECT datname FROM pg_database" | grep -qxF "$DB_NAME" ||
        "$PG_BIN/createdb" "$DB_NAME"
}

# What docker-compose.yml sets for the api and worker containers. The app reads the
# rest of .env itself; what's set here wins.
set_environment() {
    export ENVIRONMENT=production
    export DATABASE_URL="postgresql+psycopg2://$DB_USER:$DB_PASSWORD@127.0.0.1:$DB_PORT/$DB_NAME"
    export FORWARDED_ALLOW_IPS=$(setting FORWARDED_ALLOW_IPS 127.0.0.1)
    export OMP_NUM_THREADS=1
    export PYTHONPATH="$ROOT/backend"
    export PATH="$VENV/bin:$PATH"
    # Without these the models go to a temporary folder and to ~/.cache
    export AUDIO_SEPARATOR_MODEL_DIR="$DATA/models" TORCH_HOME="$DATA/models/torch"
    export HF_HOME="$DATA/models/huggingface"
    export VITE_BACKEND_URL="http://127.0.0.1:$API_PORT"
}

# The same steps as backend/entrypoint.sh
migrate() {
    echo -e "${BLUE}🗄️  Updating the database...${NC}"
    local check=0
    (cd backend && python scripts/db_ahead_of_code.py) || check=$?
    case $check in
        0)
            (cd backend && python scripts/init_db.py > "$DATA/logs/migrate.log" 2>&1) ||
                fail "The database update failed. See mac-data/logs/migrate.log"
            ;;
        3) echo "Rolled back to older code; starting without migrating" ;;
        *) fail "Couldn't check the database" ;;
    esac
}

show_address() {
    local lan_ip
    lan_ip=$(ipconfig getifaddr "$(route -n get default 2> /dev/null | awk '/interface:/ {print $2}')" 2> /dev/null) || true
    echo ""
    echo "   App:       http://${lan_ip:-localhost}:$WEB_PORT"
    echo "              (open the stage at this address too, so its QR code works on phones)"
    echo "   Logs:      ./scripts/mac.sh logs -f"
    echo "   Stop:      ./scripts/mac.sh down"
}

up() {
    check_mac
    check_env
    if ls "$DATA"/run/*.stopping > /dev/null 2>&1; then
        echo "Finishing the last stop first"
        down
    fi
    if db_running && running api && running worker && running web; then
        echo -e "${GREEN}✅ Already running${NC}"
        show_address
        return
    fi

    check_tools
    db_running || check_port DB_PORT "$DB_PORT"
    running api || check_port API_PORT "$API_PORT"
    running web || check_port WEB_PORT "$WEB_PORT"

    (umask 077 && mkdir -p "$DATA/run" "$DATA/logs" "$DATA/models")
    # Not under a part of the app that's still running
    if ! running api && ! running worker && ! running web; then
        install_packages
        build_frontend
    fi
    start_database
    set_environment
    migrate

    echo -e "${BLUE}🚀 Starting...${NC}"
    start api backend "$VENV/bin/python" -m uvicorn app.main:app --host 127.0.0.1 --port "$API_PORT" \
        --timeout-graceful-shutdown 5
    wait_for_page api "http://127.0.0.1:$API_PORT/api/health"
    start worker backend "$VENV/bin/python" -m app.jobs.worker
    start web frontend node "$ROOT/frontend/node_modules/vite/bin/vite.js" preview \
        --host 0.0.0.0 --port "$WEB_PORT" --strictPort
    wait_for_page web "http://127.0.0.1:$WEB_PORT/api/health"
    sleep 3 # long enough for a worker that can't load to have given up
    running worker || fail "The worker stopped. See mac-data/logs/worker.log"

    echo -e "${GREEN}✅ Started${NC}"
    show_address
}

down() {
    echo -e "${BLUE}🛑 Stopping...${NC}"
    stop web 5
    ! running worker || echo "   The worker finishes what it's on first, which can take a few minutes"
    stop worker 600 # as long as Docker gives it
    stop api 10
    ! db_running || "$PG_BIN/pg_ctl" -D "$DATA/postgres" -m fast -w stop > /dev/null
    echo -e "${GREEN}✅ Stopped${NC}"
}

find_postgres

case ${1:-up} in
    up)
        up
        ;;

    down)
        down
        ;;

    restart)
        down
        up
        ;;

    status)
        for name in api worker web; do
            if running "$name"; then echo "$name: running"; else echo "$name: stopped"; fi
        done
        if db_running; then echo "database: running"; else echo "database: stopped"; fi
        ;;

    logs)
        shift
        tail "$@" "$DATA"/logs/{api,worker,web}.log
        ;;

    backup)
        # The database only, like docker-prod.sh backup; copy karaoke_library/ yourself
        db_running || fail "The database isn't running. Start it with: $0 up"
        umask 077 # it can hold a linked YouTube account's sign-in
        BACKUP_DIR="backups/$(date +%Y%m%d_%H%M%S)"
        mkdir -p "$BACKUP_DIR"
        PGPASSWORD=$DB_PASSWORD "$PG_BIN/pg_dump" -h 127.0.0.1 -p "$DB_PORT" -U "$DB_USER" "$DB_NAME" \
            > "$BACKUP_DIR/database.sql"
        echo -e "${GREEN}✅ $BACKUP_DIR/database.sql${NC}"
        ;;

    *)
        echo "Usage: $0 {up|down|restart|status|logs|backup}"
        echo ""
        echo "  up             Install what's missing, update the database and start everything"
        echo "  down           Stop everything"
        echo "  restart        Stop, then up again (after a git pull, say)"
        echo "  status         Show what's running"
        echo "  logs           Show logs (add -f to follow)"
        echo "  backup         Dump the database to backups/"
        exit 1
        ;;
esac
