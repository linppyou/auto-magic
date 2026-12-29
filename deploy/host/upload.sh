#!/bin/bash
# Upload an explicit set of non-secret inputs, leaving the database and packages intact.
set -eu
cd "$(dirname "$0")/../.."
connect=${AM_SSH_WRAPPER:-"$HOME/.config/auto-magic/ssh-prod"}
build=$(date -u +%Y%m%dT%H%M%SZ)
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
uv export --locked --no-dev --extra server --no-emit-project -o "$tmp/requirements.txt" > /dev/null
npm --prefix web run build
mkdir -p "$tmp/web"
cp -R web/dist "$tmp/web/"
cp deploy/host/{Dockerfile,compose.yaml,init.sh,nginx.conf,apply.sh} "$tmp/"
tar -cf - --exclude '__pycache__' --exclude '*.pyc' --exclude '*.local' server contracts | tar -xf - -C "$tmp"
COPYFILE_DISABLE=1 tar -C "$tmp" -czf "$tmp.tar.gz" .
trap 'rm -rf "$tmp"; rm -f "$tmp.tar.gz"' EXIT
"$connect" "set -eu; cd /opt/auto-magic/releases; mkdir $build; cd $build; tar --no-same-owner -xzf -; sh apply.sh" < "$tmp.tar.gz"
