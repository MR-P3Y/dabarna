#!/usr/bin/env bash
# PR72: run pinned UI + isolated MySQL tests, never production migrations.
set -Eeuo pipefail
umask 077

REF="${1:?pass the exact PR72 commit SHA}"
[[ "$REF" =~ ^[0-9a-f]{40}$ ]]
cd /opt/davarna-v2
test "$(git rev-parse "$REF^{commit}")" = "$REF"

# Avoid taking memory from live games/other services.
available_kib=$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)
if (( available_kib < 1450000 )); then
  echo "STOP: insufficient available memory for disposable MySQL test"
  exit 1
fi

protected=(
  davarna-bot davarna-backend davarna-player-ui-pr70
  davarna-mysql davarna-redis node
  peymoonnet-bot peymoonnet-backend peymoonnet-db
)
snapshot() {
  for name in "${protected[@]}"; do
    local status
    status=$(docker inspect -f '{{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$name")
    [[ "$status" == "true healthy" || "$status" == "true none" ]] || {
      echo "Not healthy: $name" >&2
      return 1
    }
    docker inspect -f '{{.Name}} {{.Id}} {{.State.StartedAt}}' "$name"
  done
}
before=$(snapshot)
echo "PRODUCTION_PREFLIGHT=PASS"

# Use the exact locally available image IDs; no production environment or mounts.
backend_image=$(docker inspect -f '{{.Image}}' davarna-backend)
mysql_image=$(docker inspect -f '{{.Image}}' davarna-mysql)
test "$backend_image" = "$(docker image inspect -f '{{.Id}}' dabarna-backend:core-96e1d04)"
test "$mysql_image" = "$(docker image inspect -f '{{.Id}}' mysql:8.0)"

D=$(mktemp -d)
TAG="pr72-$(date +%s)-$$-$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
NET="$TAG-net"
DB="$TAG-db"
TEST="$TAG-test"

cleanup() {
  local rc=$? label after
  set +e
  trap - EXIT
  for c in "$TEST" "$DB"; do
    label=$(docker inspect -f '{{ index .Config.Labels "davarna.pr72.test" }}' "$c" 2>/dev/null)
    if [[ "$label" == "$TAG" ]]; then
      docker rm -f -v "$c" >/dev/null || rc=1
    fi
  done
  label=$(docker network inspect -f '{{ index .Labels "davarna.pr72.test" }}' "$NET" 2>/dev/null)
  if [[ "$label" == "$TAG" ]]; then
    docker network rm "$NET" >/dev/null || rc=1
  fi
  rm -rf -- "$D"
  if after=$(snapshot) && [[ "$after" == "$before" ]]; then
    echo "PRODUCTION_CONTAINERS_UNCHANGED=YES"
  else
    echo "PRODUCTION_CHECK=REVIEW_REQUIRED"
    rc=1
  fi
  echo "TEST_EXIT_CODE=$rc"
  exit "$rc"
}
trap cleanup EXIT

echo "===== EXTRACT PINNED FILES ====="
git show "$REF:backend/app/static/mini/app.js" > "$D/app.mjs"
git show "$REF:backend/app/static/mini/index.html" > "$D/index.html"
git show "$REF:backend/app/static/mini/app.en.js" > "$D/app.en.mjs"
git show "$REF:backend/app/static/mini/en.html" > "$D/en.html"
git show "$REF:dev/release/test-autopilot-control-ui-20261209.cjs" > "$D/test.cjs"
git show "$REF:backend/app/services/game_autopilot_config_service.py" > "$D/game_autopilot_config_service.py"
git show "$REF:backend/app/services/game_autopilot_worker.py" > "$D/game_autopilot_worker.py"
git show "$REF:backend/app/routers/mini_router.py" > "$D/mini_router.py"
git show "$REF:dev/release/test-autopilot-maintenance-20261209.py" > "$D/test.py"

echo "===== UI REGRESSION ====="
node --check "$D/app.mjs"
node "$D/test.cjs" "$D/app.mjs" fa
node --check "$D/app.en.mjs"
node "$D/test.cjs" "$D/app.en.mjs" en
grep -q 'autopilot-control=20261209-maintenance' "$D/index.html"
grep -q 'autopilot-control=20261209-maintenance' "$D/en.html"
echo "BILINGUAL_UI_REGRESSION=PASS"
python3 -m py_compile "$D/"*.py
echo "SOURCE_SYNTAX_AND_CACHE=PASS"

ROOT_PW=$(python3 -c 'import secrets; print(secrets.token_hex(18))')
TEST_PW=$(python3 -c 'import secrets; print(secrets.token_hex(18))')

echo "===== DISPOSABLE MYSQL ====="
docker network create --internal --label "davarna.pr72.test=$TAG" "$NET" >/dev/null

docker run -d --pull never --name "$DB" \
  --label "davarna.pr72.test=$TAG" \
  --network "$NET" --network-alias mysql-pr72 \
  --memory 768m --memory-swap 768m --cpus 1 \
  -e MYSQL_ROOT_PASSWORD="$ROOT_PW" \
  -e MYSQL_DATABASE=davarna_pr72_test \
  -e MYSQL_USER=pr72_test -e MYSQL_PASSWORD="$TEST_PW" \
  "$mysql_image" \
  --event-scheduler=OFF --performance-schema=OFF \
  --innodb-buffer-pool-size=96M --max-connections=30 \
  --default-authentication-plugin=mysql_native_password \
  >/dev/null

ready=0
for ((i=0;i<90;i++)); do
  if docker exec "$DB" sh -ec '
      export MYSQL_PWD="$MYSQL_PASSWORD"
      mysql -h127.0.0.1 -u"$MYSQL_USER" -NB "$MYSQL_DATABASE" -e "SELECT 1"
    ' >/dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
if [[ "$ready" != 1 ]]; then
  echo "DISPOSABLE_MYSQL_START=FAILED"
  docker logs --tail 35 "$DB" 2>&1
  exit 1
fi
echo "DISPOSABLE_MYSQL_START=PASS"

echo "===== BACKEND INTEGRATION ====="
docker run --rm --pull never --name "$TEST" \
  --label "davarna.pr72.test=$TAG" --network "$NET" \
  --memory 512m --memory-swap 512m --cpus 1 \
  --workdir /app --entrypoint python \
  -e PYTHONPATH=/app -e PYTHONDONTWRITEBYTECODE=1 \
  -e DATABASE_URL="mysql+pymysql://pr72_test:$TEST_PW@mysql-pr72:3306/davarna_pr72_test" \
  -e REDIS_URL=redis://127.0.0.1:1/0 \
  -e DAVARNA_PR72_DISPOSABLE=YES \
  -e GAME_AUTOPILOT_RUNTIME_ENABLED=true \
  -e GAME_AUTO_DRAW_ENABLED=true \
  -e GAME_AUTOPILOT_SYSTEM_USER_ID=1 \
  -e USER_FORUM_CHAT_ID=-100123 \
  -e USER_TOPIC_GAME_LOW_ID=6 \
  -e USER_TOPIC_GAME_MEDIUM_ID=7 \
  -e USER_TOPIC_GAME_HIGH_ID=8 \
  -e TELEGRAM_BOT_TOKEN=123456:PR72_DISPOSABLE_TEST \
  -e MINI_SESSION_SECRET=pr72_disposable_only \
  -v "$D/game_autopilot_config_service.py:/app/app/services/game_autopilot_config_service.py:ro" \
  -v "$D/game_autopilot_worker.py:/app/app/services/game_autopilot_worker.py:ro" \
  -v "$D/mini_router.py:/app/app/routers/mini_router.py:ro" \
  -v "$D/test.py:/tmp/pr72_test.py:ro" \
  "$backend_image" -u /tmp/pr72_test.py

echo "PR72_PHASE2_TEST=PASS"
echo "DEPLOYMENT=PENDING"
