#!/bin/bash
# Init script of a Postgres instance that restores a running older instance into itself.
#
# The postgres image's entrypoint sources it on an empty data directory only, while its
# temporary server listens on the local socket. The script leaves $PGDATA/$PG_RESTORE_MARKER
# in place until the restore and the comparison both pass, and the instance's readiness probe
# fails while that file exists.
#
# Env: POSTGRES_USER and POSTGRES_DB (the image's superuser and its database),
# POSTGRES_PASSWORD (the older instance's superuser password too), PGDATA,
# PG_RESTORE_MARKER (the marker's file name) and PG_RESTORE_SOURCE_HOST (the older
# instance's Service). A caller that wants the functions alone sets PG_RESTORE_FUNCTIONS_ONLY.
#
# The text never holds a brace expansion, because Flux substitutes inside a ConfigMap.

# pg_wait HOST: wait up to two minutes for HOST to accept connections.
pg_wait() {
  local tries=0
  until pg_isready -q -h "$1" -U "$POSTGRES_USER" -d "$POSTGRES_DB"; do
    tries=$((tries + 1))
    if [[ "$tries" -ge 60 ]]; then
      echo "pg_restore: $1 never accepted a connection" >&2
      return 1
    fi
    sleep 2
  done
}

# pg_query HOST DB SQL: print SQL's rows, one per line, from DB on HOST. An empty HOST is
# the local socket.
pg_query() {
  PGHOST=$1 psql -X -A -t -q -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$2" -c "$3"
}

# pg_facts HOST DIR: write what the instance at HOST holds into DIR, one sorted file per kind:
# roles, databases, extensions (database|extension) and counts (database|table|rows).
pg_facts() {
  local host=$1 dir=$2 db table rows
  mkdir -p "$dir" || return 1
  pg_query "$host" "$POSTGRES_DB" \
    "SELECT rolname FROM pg_roles WHERE left(rolname, 3) <> 'pg_'" |
    LC_ALL=C sort >"$dir/roles" || return 1
  pg_query "$host" "$POSTGRES_DB" \
    "SELECT datname FROM pg_database WHERE NOT datistemplate" |
    LC_ALL=C sort >"$dir/databases" || return 1
  : >"$dir/extensions.unsorted"
  : >"$dir/counts.unsorted"
  while IFS= read -r db; do
    [[ -n "$db" ]] || continue
    pg_query "$host" "$db" \
      "SELECT current_database() || '|' || extname FROM pg_extension" \
      >>"$dir/extensions.unsorted" || return 1
    while IFS= read -r table; do
      [[ -n "$table" ]] || continue
      rows=$(pg_query "$host" "$db" "SELECT count(*) FROM $table") || return 1
      printf '%s|%s|%s\n' "$db" "$table" "$rows" >>"$dir/counts.unsorted"
    done < <(pg_query "$host" "$db" \
      "SELECT quote_ident(schemaname) || '.' || quote_ident(tablename) FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema')")
  done <"$dir/databases"
  LC_ALL=C sort "$dir/extensions.unsorted" >"$dir/extensions"
  LC_ALL=C sort "$dir/counts.unsorted" >"$dir/counts"
}

# pg_compare OLD_DIR NEW_DIR: print each kind of fact that differs and fail if any does.
pg_compare() {
  local old=$1 new=$2 kind status=0
  for kind in roles databases extensions counts; do
    if ! diff "$old/$kind" "$new/$kind" >"$new/$kind.diff"; then
      echo "pg_restore: the $kind differ (< old, > new):" >&2
      cat "$new/$kind.diff" >&2
      status=1
    fi
  done
  return "$status"
}

# pg_unexpected_errors FILE: print each ERROR, FATAL or PANIC line of the restore's stderr
# except the two the image causes: the superuser role and the database it created already
# exist in the new instance.
pg_unexpected_errors() {
  local line
  while IFS= read -r line; do
    case $line in
      *"ERROR:  role \"$POSTGRES_USER\" already exists" | *"ERROR:  database \"$POSTGRES_DB\" already exists") ;;
      *ERROR:* | *FATAL:* | *PANIC:*) printf '%s\n' "$line" ;;
    esac
  done <"$1"
}

pg_restore_main() {
  local work
  work=$(mktemp -d) || return 1
  touch "$PGDATA/$PG_RESTORE_MARKER" || return 1
  export PGPASSWORD=$POSTGRES_PASSWORD
  set -o pipefail

  pg_wait "$PG_RESTORE_SOURCE_HOST" || return 1
  echo "pg_restore: restoring $PG_RESTORE_SOURCE_HOST into the local instance"
  if ! pg_dumpall -h "$PG_RESTORE_SOURCE_HOST" -U "$POSTGRES_USER" --no-password |
    psql -X -q -U "$POSTGRES_USER" -d "$POSTGRES_DB" >/dev/null 2>"$work/restore.err"; then
    cat "$work/restore.err" >&2
    echo "pg_restore: the dump or the restore failed" >&2
    return 1
  fi
  cat "$work/restore.err" >&2
  pg_unexpected_errors "$work/restore.err" >"$work/unexpected"
  if [[ -s "$work/unexpected" ]]; then
    echo "pg_restore: the restore raised errors the image does not cause:" >&2
    cat "$work/unexpected" >&2
    return 1
  fi

  pg_facts "$PG_RESTORE_SOURCE_HOST" "$work/old" || return 1
  pg_facts "" "$work/new" || return 1
  echo "pg_restore: rows per table in the restored instance (database|table|rows):"
  cat "$work/new/counts"
  pg_compare "$work/old" "$work/new" || return 1

  rm -f "$PGDATA/$PG_RESTORE_MARKER"
  echo "pg_restore: the restored instance matches $PG_RESTORE_SOURCE_HOST"
}

if [[ -z "$PG_RESTORE_FUNCTIONS_ONLY" ]]; then
  (pg_restore_main) || exit 1
fi
