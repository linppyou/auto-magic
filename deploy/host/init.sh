#!/bin/sh
set -eu
psql --username "$POSTGRES_USER" --dbname postgres --set ON_ERROR_STOP=1 --set app_password="$AM_DB_PASSWORD" <<'SQL'
CREATE ROLE automagic LOGIN PASSWORD :'app_password' NOSUPERUSER NOCREATEROLE NOCREATEDB;
CREATE DATABASE automagic OWNER automagic;
SQL
