#!/usr/bin/env bash
# Build-only release candidates from the exact deployed base images.
# No production container is restarted, no database or nginx config is modified.
set -Eeuo pipefail
umask 077
cd /opt/davarna-v2

REF="$1"
BASE=962e14d210ff107a371f7ebdc141f720b8c12fb3
[[ "$REF" =~ ^[0-9a-f]{40}$ ]]
test "$(git rev-parse "$REF^{commit}")" = "$REF"

CORE_BASE=dabarna-backend:core-96e1d04
UI_BASE=dabarna-backend:release-96e1d04
CORE_ID=$(docker inspect -f '{{.Image}}' davarna-backend)
UI_ID=$(docker inspect -f '{{.Image}}' davarna-player-ui-pr70)
test "$CORE_ID" = "$(docker image inspect -f '{{.Id}}' "$CORE_BASE")"
test "$UI_ID" = "$(docker image inspect -f '{{.Id}}' "$UI_BASE")"
test "$CORE_ID" = "sha256:01947a0fb011b7c753d27cb1eeb0ffb414c8ed5eaa92f35eaddfddefad4f6239"
test "$UI_ID" = "sha256:b0a9e829bb8d31f41aa05b7918b6aa3a5d3251bb479348291e91bda8d73c9d88"

SHORT=$(printf '%s' "$REF" | cut -c1-12)
CORE_NEW="dabarna-backend:pr72-core-$SHORT"
UI_NEW="dabarna-backend:pr72-player-$SHORT"
for tag in "$CORE_NEW" "$UI_NEW"; do
  if docker image inspect "$tag" >/dev/null 2>&1; then
    echo "STOP: candidate tag already exists: $tag"
    exit 1
  fi
done

protected=(davarna-backend davarna-player-ui-pr70 davarna-bot davarna-mysql davarna-redis node peymoonnet-bot peymoonnet-backend peymoonnet-db)
snapshot() {
  for n in "${protected[@]}"; do
    local status
    status=$(docker inspect -f '{{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$n")
    [[ "$status" == "true healthy" || "$status" == "true none" ]] || return 1
    docker inspect -f '{{.Name}} {{.Id}} {{.State.StartedAt}}' "$n"
  done
}
BEFORE=$(snapshot)
D=$(mktemp -d /root/pr72-candidate-XXXXXX)
cleanup() {
  local rc=$? after
  set +e
  trap - EXIT
  if after=$(snapshot) && [[ "$after" == "$BEFORE" ]]; then
    echo "PRODUCTION_CONTAINERS_UNCHANGED=YES"
  else
    echo "PRODUCTION_CHECK=REVIEW_REQUIRED"
    rc=1
  fi
  echo "CANDIDATE_DIR=$D"
  echo "BUILD_EXIT_CODE=$rc"
  exit "$rc"
}
trap cleanup EXIT
mkdir -p "$D/core" "$D/player" "$D/audit"

echo "===== LIVE SOURCE GUARDS ====="
# The live core intentionally omits the dedicated player-only endpoint.
F=app/routers/mini_router.py
git show "$BASE:backend/$F" > "$D/audit/base.py"
git show "$REF:backend/$F" > "$D/audit/candidate.py"
docker exec davarna-backend cat "/app/$F" > "$D/audit/live.py"
test "$(sha256sum "$D/audit/live.py" | cut -d' ' -f1)" = 1591bb1ce5bb41c495a802befb4acad4d93d121c115a1fdd281c69ab96f9f848
python3 - "$D" <<'PY'
import sys
from pathlib import Path
d = Path(sys.argv[1])
def read(name):
    return (d / "audit" / name).read_bytes().replace(b"\r\n", b"\n").decode()
def remove_player_only_route(source):
    start = '@router.get("/me/active-games")\ndef my_active_games('
    end = '@router.get("/me/cards", response_model=MiniUserCardListOut)'
    assert source.count(start) == source.count(end) == 1
    a = source.index(start)
    b = source.index(end, a)
    return source[:a] + source[b:]
base, live, candidate = [read(name) for name in ("base.py", "live.py", "candidate.py")]
assert remove_player_only_route(base) == live, "Unexpected live core difference"
merged = remove_player_only_route(candidate)
assert '@router.put("/admin/autopilot/maintenance")' in merged
(d / "core" / "mini_router.py").write_text(merged, encoding="utf-8")
PY
echo "CORE_PLAYER_ONLY_ROUTE_PRESERVED=PASS"

for f in app/services/game_autopilot_config_service.py app/services/game_autopilot_worker.py app/services/game_service.py; do
  expected=$(git show "$BASE:backend/$f" | sha256sum | cut -d' ' -f1)
  actual=$(docker exec davarna-backend sha256sum "/app/$f" | cut -d' ' -f1)
  [[ "$actual" == "$expected" ]] || { echo "STOP: different core file $f"; exit 1; }
  if [[ "$f" != app/services/game_service.py ]]; then
    git show "$REF:backend/$f" > "$D/core/$(basename "$f")"
  fi
done
for name in app.js app.en.js index.html en.html; do
  f="app/static/mini/$name"
  expected=$(git show "$BASE:backend/$f" | sha256sum | cut -d' ' -f1)
  actual=$(docker exec davarna-player-ui-pr70 sha256sum "/app/$f" | cut -d' ' -f1)
  [[ "$actual" == "$expected" ]] || { echo "STOP: different player file $f"; exit 1; }
  git show "$REF:backend/$f" > "$D/player/$name"
done

# Writable-layer code modifications outside these approved files need review.
for n in davarna-backend davarna-player-ui-pr70; do
  docker diff "$n" > "$D/audit/$n.diff"
  # The explicitly verified core router difference is preserved in the candidate.
  changes=$(grep -E '^[ACD] /app/app/.*\.(py|js|mjs|html|css|json)$' "$D/audit/$n.diff" | grep -v '/__pycache__/' || true)
  if [[ "$n" == davarna-backend ]]; then
    changes=$(printf '%s\n' "$changes" | grep -v '^C /app/app/routers/mini_router\.py$' || true)
  fi
  if [[ -n "$changes" ]]; then
    printf '%s\n' "$changes"
    echo "STOP: review writable-layer app code differences in $n"
    exit 1
  fi
done

echo "===== BILINGUAL SOURCE TEST ====="
git show "$REF:dev/release/test-autopilot-control-ui-20261209.cjs" > "$D/audit/test.cjs"
for name in app app.en; do
  cp "$D/player/$name.js" "$D/audit/$name.mjs"
  node --check "$D/audit/$name.mjs"
done
node "$D/audit/test.cjs" "$D/audit/app.mjs" fa
node "$D/audit/test.cjs" "$D/audit/app.en.mjs" en
grep -q 'autopilot-control=20261209-maintenance' "$D/player/index.html"
grep -q 'autopilot-control=20261209-maintenance' "$D/player/en.html"
python3 -m py_compile "$D/core/"*.py
echo "BILINGUAL_AND_CORE_SYNTAX=PASS"

# The parent directory stays root-only; static/image files must be readable by
# the unprivileged player runtime. No production config or env is copied.
chmod 644 "$D/core/"*.py "$D/player/"*.js "$D/player/"*.html
cat > "$D/core/Dockerfile" <<'EOF'
FROM dabarna-backend:core-96e1d04
COPY mini_router.py /app/app/routers/mini_router.py
COPY game_autopilot_config_service.py game_autopilot_worker.py /app/app/services/
EOF
cat > "$D/player/Dockerfile" <<'EOF'
FROM dabarna-backend:release-96e1d04
COPY app.js app.en.js index.html en.html /app/app/static/mini/
EOF
printf '__pycache__/\n' > "$D/core/.dockerignore"

echo "===== BUILD LOCAL CANDIDATES ====="
docker build --pull=false --network none \
  --label "org.opencontainers.image.revision=$REF" \
  --label "davarna.release.role=core" \
  -t "$CORE_NEW" "$D/core"
docker build --pull=false --network none \
  --label "org.opencontainers.image.revision=$REF" \
  --label "davarna.release.role=player" \
  -t "$UI_NEW" "$D/player"
test "$(docker image inspect -f '{{.Id}}' "$CORE_BASE")" = "$CORE_ID"
test "$(docker image inspect -f '{{.Id}}' "$UI_BASE")" = "$UI_ID"

echo "===== IMAGE CONTRACT ====="
python3 - "$CORE_BASE" "$CORE_NEW" "$UI_BASE" "$UI_NEW" <<'PY'
import json, subprocess, sys
def inspect(tag):
    return json.loads(subprocess.check_output(["docker", "image", "inspect", tag]))[0]
for old, new in zip(sys.argv[1::2], sys.argv[2::2]):
    a, b = inspect(old), inspect(new)
    for key in ("Env", "User", "WorkingDir", "Entrypoint", "Cmd", "ExposedPorts", "Healthcheck", "Volumes"):
        assert a["Config"].get(key) == b["Config"].get(key), f"{new}: config changed: {key}"
    assert b["RootFS"]["Layers"][:len(a["RootFS"]["Layers"])] == a["RootFS"]["Layers"], new
    print(new, "IMAGE_CONTRACT=PASS")
PY

# Import the candidate core with no production DB, env, mounts or network.
# No application lifespan, seed, migration or worker is started.
echo "===== ISOLATED CORE ROUTE SMOKE ====="
docker run --rm --pull never --network none --memory 256m --memory-swap 256m \
  --entrypoint python -w /app \
  -e DATABASE_URL=sqlite:////tmp/pr72-smoke.db \
  -e REDIS_URL=redis://127.0.0.1:1/0 \
  -e RECEIPTS_DIR=/tmp/pr72-receipts \
  -e MINI_SESSION_SECRET=pr72_smoke_only \
  -e TELEGRAM_BOT_TOKEN=123456:PR72_SMOKE \
  "$CORE_NEW" -c '
from app.routers.mini_router import router
routes = {(r.path, method) for r in router.routes for method in (getattr(r, "methods", None) or set())}
assert ("/mini-api/me/active-games", "GET") not in routes
assert ("/mini-api/admin/autopilot/runtime", "GET") in routes
assert ("/mini-api/admin/autopilot/maintenance", "PUT") in routes
assert ("/mini-api/admin/games/{game_id}/close-lobby", "POST") in routes
print("CORE_ROUTE_CONTRACT=PASS")
'

echo "===== ISOLATED PLAYER FILE SMOKE ====="
docker run --rm --pull never --network none --memory 128m --memory-swap 128m \
  --user 65534:65534 --entrypoint python \
  "$UI_NEW" -c '
from pathlib import Path
root = Path("/app/app/static/mini")
for name in ("app.js", "app.en.js"):
    data = (root / name).read_text()
    assert "saveAutopilotMaintenance" in data and "closeSystemLobby" in data
for name in ("index.html", "en.html"):
    data = (root / name).read_text()
    assert "adminAutopilotMaintenanceBtn" in data
    assert "autopilot-control=20261209-maintenance" in data
print("PLAYER_STATIC_CONTRACT=PASS")
'
# The dedicated player API router must remain byte-identical.
expected=$(docker exec davarna-player-ui-pr70 sha256sum /app/app/routers/mini_router.py | cut -d' ' -f1)
actual=$(docker run --rm --pull never --network none --entrypoint sha256sum "$UI_NEW" /app/app/routers/mini_router.py | cut -d' ' -f1)
test "$expected" = "$actual"
echo "PLAYER_ROUTER_UNCHANGED=PASS"

echo "CORE_IMAGE=$CORE_NEW"
echo "CORE_IMAGE_ID=$(docker image inspect -f '{{.Id}}' "$CORE_NEW")"
echo "PLAYER_IMAGE=$UI_NEW"
echo "PLAYER_IMAGE_ID=$(docker image inspect -f '{{.Id}}' "$UI_NEW")"
echo "PR72_CANDIDATE_BUILD=PASS"
echo "DEPLOYMENT=PENDING"
