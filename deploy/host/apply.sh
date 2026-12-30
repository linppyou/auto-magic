#!/bin/sh
# Run from an unpacked /opt/auto-magic/releases/<build> directory on the host.
set -eu
base=/opt/auto-magic
build=$(basename "$PWD")
[ "$PWD" = "$base/releases/$build" ]
[ -s "$base/data/root.json" ]
install -d -m 0700 -o 10001 -g 10001 "$base/data/plugin-packages"
printf 'AM_BUILD=%s\n' "$build" > build.env
compose() {
  docker compose --env-file "$base/private/db.env" --env-file build.env -p auto-magic -f compose.yaml "$@"
}
compose config --quiet
compose build api
# A code-only update should not restart PostgreSQL just because the path of its
# first-boot script changed. Database configuration changes are separate operations.
db=$(compose ps -q db)
if [ -n "$db" ] && [ "$(docker inspect -f '{{.State.Health.Status}}' "$db")" = healthy ]; then
  compose up -d --no-deps --wait --wait-timeout 100 api
else
  compose up -d --wait --wait-timeout 100
fi
curl -fsS http://127.0.0.1:18793/ >/dev/null
compose exec -T api test -w /data/plugin-packages
ln -sfn "$PWD" "$base/next"
mv -Tf "$base/next" "$base/current"
