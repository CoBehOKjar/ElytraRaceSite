#!/bin/bash
set -euo pipefail
umask 077

fail() {
    printf 'Error: %s\n' "$*" >&2
    exit 1
}

confirm() {
    local answer
    read -r -p "$1 [yes/no] " answer && [[ "$answer" == yes ]] || fail "Operation cancelled."
}

check_page() {
    local status
    status=$(curl -sS --max-time 20 -o /dev/null -w '%{http_code}' "$site$1")
    printf '%s: %s\n' "$1" "$status"
    [[ "$status" == 200 ]] || fail "Expected HTTP 200."
}

# Git may replace this script. Bash reads the entire function before running it.
update_site() {
    cd /opt/elytra
    exec 9>.git/elytra-update.lock
    flock -n 9 || fail "Another update is already running."
    [[ $(git branch --show-current) == main ]] || fail "Switch to the main branch first."
    git status --short --branch
    git diff --quiet HEAD -- || fail "Save your local changes to tracked files before updating."
    [[ -s .env && -f compose.override.yaml ]] || fail "Check that .env is nonempty and compose.override.yaml exists."
    old=$(git rev-parse HEAD)
    echo "Current commit: $old"
    docker compose ps

    if [[ "$mode" == update ]]; then
        git fetch origin main
        target=$(git rev-parse FETCH_HEAD)
        git merge-base --is-ancestor "$old" "$target" || fail "Cannot fast-forward. Check for local commits or diverging branches."
        if [[ "$old" == "$target" ]]; then
            echo "No new commits."
            return
        fi
        if [[ -n $(git ls-tree --name-only "$target" -- .env compose.override.yaml) ]]; then
            fail "The incoming version tracks .env or compose.override.yaml."
        fi
        git log --oneline "$old..$target"
        git diff --name-status "$old" "$target"
        if git diff --quiet "$old" "$target" -- . ':!docs/' ':!README.md' ':!AGENTS.md'; then
            git merge --ff-only "$target"
            echo "Only documentation changed. No rebuild needed."
            return
        fi
        echo "Record the current commit hash. For schema changes or data migrations, restrict access and wait for background jobs to finish."
        confirm "Create a backup and update the repository?"
        /usr/local/sbin/elytra-backup
        git merge --ff-only "$target"
        if ! git diff --quiet "$old" "$target" -- .env.example; then
            echo ".env.example has changed. Review and update .env in another SSH session."
            confirm "Have you checked the settings?"
        fi
    else
        confirm "Make sure you saved the original commit hash and database backup. Resume from HEAD without fetching changes?"
    fi

    docker compose config --quiet
    # Keep secrets in the Compose configuration out of the terminal.
    docker compose config --format json | python3 -c '
import json, sys
ports = json.load(sys.stdin)["services"]["web"]["ports"]
if len(ports) != 1 or (ports[0].get("host_ip"), str(ports[0]["published"]), ports[0]["target"]) != ("127.0.0.1", "8000", 8000):
    sys.exit("Check compose.override.yaml. The only allowed port mapping is 127.0.0.1:8000:8000.")
'
    docker compose build web worker
    docker compose run --rm --no-deps -T --entrypoint python web manage.py check --deploy --fail-level WARNING
    docker compose run --rm --no-deps -T --entrypoint python web manage.py migrate --plan
    confirm "Review the migration plan. Restart web and worker?"
    docker compose stop worker
    docker compose up -d --no-build --force-recreate --wait web worker
    docker compose ps
    [[ $(docker compose port web 8000) == 127.0.0.1:8000 ]] || fail "Expected web to listen on 127.0.0.1:8000."
    docker compose exec -T web test -s /data/db.sqlite3
    docker compose exec -T web python manage.py migrate --check
    docker compose logs --tail=40 web worker
    check_page /accounts/login/
    check_page /static/img/icons/site-icon.png
    echo "Checks passed. Review the logs, then verify sign-in, data and updated features in your browser."
}

mode=update
if [[ ${1:-} == --resume ]]; then
    mode=resume
    shift
fi
[[ $# -le 1 ]] || fail "Usage: bash docs/update.sh [--resume] [domain]"
domain=${1-elytrarace.c6ey.site}
[[ "$domain" =~ ^[a-zA-Z0-9.-]+$ ]] || fail "Enter a domain without a protocol or path."
site="https://$domain"
update_site
