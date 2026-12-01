#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -lt 1 ]; then
  echo "Usage: $0 <backup_dir> [--drop-existing]" >&2
  exit 1
fi

BACKUP_DIR="$1"
DROP_EXISTING="${2:-}"
DB_NAME="${CLICKHOUSE_DB:-dggs_project}"
CH_HOST="${CLICKHOUSE_HOST:-127.0.0.1}"
CH_PORT="${CLICKHOUSE_PORT:-9000}"

if [ ! -d "$BACKUP_DIR" ]; then
  echo "Error: backup directory not found: $BACKUP_DIR" >&2
  exit 1
fi

if ! command -v clickhouse-client >/dev/null 2>&1; then
  echo "Error: clickhouse-client is not installed or not in PATH." >&2
  exit 1
fi

CH=(clickhouse-client --host "$CH_HOST" --port "$CH_PORT")

if [ "$DROP_EXISTING" = "--drop-existing" ]; then
  echo "Dropping database '$DB_NAME' if it exists..."
  "${CH[@]}" --query "DROP DATABASE IF EXISTS ${DB_NAME} SYNC"
fi

echo "Ensuring database '$DB_NAME' exists..."
"${CH[@]}" --query "CREATE DATABASE IF NOT EXISTS ${DB_NAME}"

shopt -s nullglob
schema_files=("$BACKUP_DIR"/*.sql "$BACKUP_DIR"/schemas/*.sql)
if [ "${#schema_files[@]}" -gt 0 ]; then
  for sql_file in "${schema_files[@]}"; do
    echo "Applying schema: $sql_file"
    "${CH[@]}" --database "$DB_NAME" < "$sql_file"
  done
else
  echo "No .sql schema files found in $BACKUP_DIR; expecting tables to already exist."
fi

native_files=("$BACKUP_DIR"/*.native "$BACKUP_DIR"/data/*.native)
if [ "${#native_files[@]}" -eq 0 ]; then
  echo "Error: no .native files found in $BACKUP_DIR" >&2
  exit 1
fi

for native_file in "${native_files[@]}"; do
  base_name="$(basename "$native_file" .native)"
  table_name="${base_name#${DB_NAME}.}"
  echo "Restoring ${DB_NAME}.${table_name} from $native_file..."
  "${CH[@]}" --query "INSERT INTO ${DB_NAME}.${table_name} FORMAT Native" < "$native_file"
done

echo "Row counts after restore:"
"${CH[@]}" --database "$DB_NAME" --query "SHOW TABLES" | while read -r tbl; do
  [ -n "$tbl" ] || continue
  count="$("${CH[@]}" --database "$DB_NAME" --query "SELECT count() FROM \`${tbl}\`")"
  printf "  %-24s %s\n" "$tbl" "$count"
done

echo "Restore complete from $BACKUP_DIR."
