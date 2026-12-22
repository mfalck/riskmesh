#!/bin/sh
# Gives the API a database role of its own, without superuser rights (run by docker compose before the API).
#
# The PostgreSQL image's own user (POSTGRES_USER, "riskmesh") is a superuser: anyone who could run SQL as it
# could also run commands on the database server (COPY ... TO PROGRAM). So the API logs in as "riskmesh_app",
# which can only work in the riskmesh database: it owns RiskMesh's tables (it creates and upgrades them on
# start-up), and can create no roles or databases. Backups still use the superuser.
#
# The audit log is the exception: it belongs to the superuser, and riskmesh_app can only read it and add to it. So
# it cannot remove the protection against changes, and neither can someone who gets hold of its password. The
# database and the schema belong to the superuser too, since their owner could drop the table. The API makes the
# table on its first start; the service db-protect then runs this script again (see docker-compose.yml).
# RISKMESH_PROTECT_AUDIT=false gives the table back to riskmesh_app, for an upgrade that changes it or to replace all
# data (riskmesh restore --force); run the script again without it afterwards.
#
# Runs on every "docker compose up" and changes only what is needed, so it also moves an existing database
# made before this (whose tables the superuser owns) to the new role, and sets the role's password from
# RISKMESH_DB_PASSWORD.
set -eu

: "${RISKMESH_DB_PASSWORD:?set RISKMESH_DB_PASSWORD in .env}"

# the password goes in as a psql variable and is quoted by PostgreSQL (format %L), never by the shell
case ${RISKMESH_PROTECT_AUDIT:-true} in
  true) audit_owner=riskmesh ;;
  false) audit_owner=riskmesh_app ;;
  *) echo "RISKMESH_PROTECT_AUDIT must be true or false" >&2; exit 2 ;;
esac

psql -h db -U riskmesh -d riskmesh -v ON_ERROR_STOP=1 -q -v pw="$RISKMESH_DB_PASSWORD" \
  -v audit_owner="$audit_owner" <<'SQL'
SELECT 'CREATE ROLE riskmesh_app LOGIN'
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'riskmesh_app') \gexec
SELECT format('ALTER ROLE riskmesh_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS '
              'NOINHERIT PASSWORD %L', :'pw') \gexec
ALTER DATABASE riskmesh OWNER TO riskmesh;
ALTER SCHEMA public OWNER TO riskmesh;
GRANT USAGE, CREATE ON SCHEMA public TO riskmesh_app;
REVOKE ALL ON DATABASE riskmesh FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE riskmesh TO riskmesh_app;
-- tables, views, sequences and functions that an earlier version created as the superuser
DO $$
DECLARE o record;
BEGIN
  FOR o IN SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
              AND pg_get_userbyid(c.relowner) <> 'riskmesh_app' AND c.relname <> 'audit_entrys'
              AND NOT (c.relkind = 'S' AND EXISTS (SELECT 1 FROM pg_depend d   -- owned by their table
                       WHERE d.objid = c.oid AND d.deptype IN ('a', 'i')))
  LOOP
    EXECUTE format('ALTER %s %I OWNER TO riskmesh_app',
                   CASE o.relkind WHEN 'v' THEN 'VIEW' WHEN 'm' THEN 'MATERIALIZED VIEW'
                                  WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END, o.relname);
  END LOOP;
  FOR o IN SELECT p.oid::regprocedure AS sig FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'public' AND pg_get_userbyid(p.proowner) <> 'riskmesh_app'
              AND p.proname <> 'riskmesh_audit_append_only'
  LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO riskmesh_app', o.sig);
  END LOOP;
END $$;
-- the audit log and the function of its trigger, when the API has made them
SELECT format('ALTER TABLE %s OWNER TO %I', to_regclass('public.audit_entrys'), :'audit_owner')
 WHERE to_regclass('public.audit_entrys') IS NOT NULL \gexec
SELECT format('ALTER FUNCTION %s OWNER TO %I', p.oid::regprocedure, :'audit_owner')
  FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
 WHERE n.nspname = 'public' AND p.proname = 'riskmesh_audit_append_only' \gexec
SELECT format('REVOKE ALL ON %s FROM riskmesh_app, PUBLIC', to_regclass('public.audit_entrys'))
 WHERE to_regclass('public.audit_entrys') IS NOT NULL AND :'audit_owner' <> 'riskmesh_app' \gexec
SELECT format('GRANT SELECT, INSERT ON %s TO riskmesh_app', to_regclass('public.audit_entrys'))
 WHERE to_regclass('public.audit_entrys') IS NOT NULL AND :'audit_owner' <> 'riskmesh_app' \gexec
SELECT format('GRANT ALL ON %s TO riskmesh_app', to_regclass('public.audit_entrys'))
 WHERE to_regclass('public.audit_entrys') IS NOT NULL AND :'audit_owner' = 'riskmesh_app' \gexec
SQL
echo "riskmesh_app is ready"
