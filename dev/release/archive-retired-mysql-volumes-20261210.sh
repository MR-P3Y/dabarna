#!/usr/bin/env bash
# Archive only the five explicitly identified disposable MySQL volumes.
# No production database, container, image or network is modified.
set -Eeuo pipefail
umask 077
test "$(id -u)" = 0
exec 9>/root/davarna-release.lock
flock -n 9

VOLUMES=(
  245b814658b5b825a62187a7ebbf66a5bc88916606757239da6547efc32a312e
  966a8c986941aa507b44a6e85f44e06598ac0b057ac518aef55b9687197c8290
  87290ed7768bf9e2e05b7e34da953c2269a7759d6c6c738ec0d9eef5b7961b9b
  a328f22d2f35ab270eedaa925e084fee4703d22387debd8d50a11a755eb5d4c9
  davarna_zero_mysql_data_20261110
)
SCHEMAS=(davarna_v11_rbac_test davarna_v11_rbac_test davarna_restore_test davarna_restore_test davarna_zero_20261110)
snapshot() {
  docker ps -aq | xargs -r docker inspect --format '{{.Id}} {{.Image}} {{.State.StartedAt}} {{.State.Status}}' | sort
}
BEFORE="$(snapshot)"
test "$(docker ps -q | wc -l)" -eq 9
test "$(docker ps -aq | wc -l)" -eq 12
test ! -e /etc/cron.d/davarna-docker-cleanup

ARCH="$(mktemp -d /root/davarna-retired-volumes-XXXXXXXX)"
chmod 700 "$ARCH"
echo "ARCHIVE_DIR=$ARCH"
guard() {
  local v="$1" schema="$2" mp
  test -z "$(docker ps -aq --filter "volume=$v")"
  test "$(docker volume inspect "$v" --format '{{.Driver}}:{{.Scope}}')" = local:local
  case "$(docker volume inspect "$v" --format '{{json .Options}}')" in
    null|'{}') ;;
    *) echo "UNEXPECTED_VOLUME_OPTIONS=$v"; return 1 ;;
  esac
  mp="$(docker volume inspect "$v" --format '{{.Mountpoint}}')"
  test "$mp" = "/var/lib/docker/volumes/$v/_data"
  test "$(realpath "$mp")" = "$mp"
  test -d "$mp/$schema" && test -f "$mp/ibdata1"
  # Also reject any container using the same host path as a bind mount.
  docker ps -aq | xargs -r docker inspect --format '{{range .Mounts}}{{println .Source}}{{end}}' |
    python3 -c 'import sys,os
p=os.path.realpath(sys.argv[1])
for line in sys.stdin:
 s=line.strip()
 if s:
  q=os.path.realpath(s)
  if os.path.commonpath([p,q]) in (p,q):
   sys.exit("VOLUME_HOST_PATH_IN_USE")
' "$mp"
  test -z "$(find "$mp" -type s -print -quit)"
}
for i in "${!VOLUMES[@]}"; do
  v="${VOLUMES[$i]}"
  guard "$v" "${SCHEMAS[$i]}"
done
for i in "${!VOLUMES[@]}"; do
  v="${VOLUMES[$i]}"
  guard "$v" "${SCHEMAS[$i]}"
  mp="/var/lib/docker/volumes/$v/_data"
  docker volume inspect "$v" > "$ARCH/$v.json"
  tar --numeric-owner --acls --xattrs --sparse -czf "$ARCH/$v.tar.gz" -C "$mp" .
  gzip -t "$ARCH/$v.tar.gz"
  tar --numeric-owner --acls --xattrs -dzf "$ARCH/$v.tar.gz" -C "$mp"
  echo "ARCHIVE_CONTENT_VERIFIED=$v"
done
(
 cd "$ARCH"
 sha256sum -- *.tar.gz *.json > SHA256SUMS
 sha256sum --check --status SHA256SUMS
)
echo "ARCHIVE_CHECKSUM=PASS"
# No removal until ALL five archives pass the checks.
test "$BEFORE" = "$(snapshot)"
for i in "${!VOLUMES[@]}"; do
  guard "${VOLUMES[$i]}" "${SCHEMAS[$i]}"
done
for i in "${!VOLUMES[@]}"; do
  v="${VOLUMES[$i]}"
  guard "$v" "${SCHEMAS[$i]}"
  tar --numeric-owner --acls --xattrs -dzf "$ARCH/$v.tar.gz" -C "/var/lib/docker/volumes/$v/_data"
  docker volume rm "$v"
  echo "RETIRED_VOLUME_REMOVED=$v"
done
test "$BEFORE" = "$(snapshot)"
echo "VOLUME_CLEANUP=PASS"
echo "CONTAINERS_UNCHANGED=YES"
echo "ARCHIVE_DIR=$ARCH"
du -sh "$ARCH"
docker system df
df -h /
