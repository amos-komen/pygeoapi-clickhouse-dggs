#!/usr/bin/env bash
set -euo pipefail

DB_NAME="${1:-dggs_project}"
STAMP="$(date +%Y%m%d_%H%M%S)"
OUT_DIR="/root/ch_backups/${DB_NAME}_${STAMP}"

mkdir -p "$OUT_DIR"

tables=$(clickhouse-client --query="SHOW TABLES FROM ${DB_NAME}")

if [[ -z "$tables" ]]; then
  echo "No tables found in database '${DB_NAME}'."
  exit 0
fi

for tbl in $tables; do
  quoted_tbl="\`${DB_NAME}\`.\`${tbl}\`"
  safe_name=$(printf '%s' "$tbl" | tr -c 'A-Za-z0-9_-' '_')

  echo "Backing up ${quoted_tbl}..."
  clickhouse-client --query="SHOW CREATE TABLE ${quoted_tbl} FORMAT TabSeparatedRaw" \
    > "${OUT_DIR}/${safe_name}.sql"

  clickhouse-client --query="SELECT * FROM ${quoted_tbl} FORMAT Native" \
    > "${OUT_DIR}/${safe_name}.native"
done

echo "Done. Backup saved to: ${OUT_DIR}"
