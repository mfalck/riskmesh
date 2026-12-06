#!/bin/sh
# Gives the API a database role of its own, without superuser rights (run by docker compose before the API).
#
# The PostgreSQL image's own user (POSTGRES_USER, "riskmesh") is a superuser: anyone who could run SQL as it
# could also run commands on the database server (COPY ... TO PROGRAM). So the API logs in as "riskmesh_app",
# which can only work in the riskmesh database: it owns the database, its schema and RiskMesh's tables (it
# creates and upgrades them on start-up), and can create no roles or databases. Backups still use the superuser.
#
# Runs on every "docker compose up" and changes only what is needed, so it also moves an existing database
# made before this (whose tables the superuser owns) to the new role, and sets the role's password from
# RISKMESH_DB_PASSWORD.
set -eu

: "${RISKMESH_DB_PASSWORD:?set RISKMESH_DB_PASSWORD in .env}"

# the password goes in as a psql variable and is quoted by PostgreSQL (format %L), never by the shell
psql -h db -U riskmesh -d riskmesh -v ON_ERROR_STOP=1 -q -v pw="$RISKMESH_DB_PASSWORD" <<'SQL'
SELECT 'CREATE ROLE riskmesh_app LOGIN'
 WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'riskmesh_app') \gexec
SELECT format('ALTER ROLE riskmesh_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS '
              'NOINHERIT PASSWORD %L', :'pw') \gexec
ALTER DATABASE riskmesh OWNER TO riskmesh_app;
ALTER SCHEMA public OWNER TO riskmesh_app;
REVOKE ALL ON DATABASE riskmesh FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE riskmesh TO riskmesh_app;
-- tables, views, sequences and functions that an earlier version created as the superuser
DO $$
DECLARE o record;
BEGIN
  FOR o IN SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
              AND pg_get_userbyid(c.relowner) <> 'riskmesh_app'
              AND NOT (c.relkind = 'S' AND EXISTS (SELECT 1 FROM pg_depend d   -- owned by their table
                       WHERE d.objid = c.oid AND d.deptype IN ('a', 'i')))
  LOOP
    EXECUTE format('ALTER %s %I OWNER TO riskmesh_app',
                   CASE o.relkind WHEN 'v' THEN 'VIEW' WHEN 'm' THEN 'MATERIALIZED VIEW'
                                  WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END, o.relname);
  END LOOP;
  FOR o IN SELECT p.oid::regprocedure AS sig FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname = 'public' AND pg_get_userbyid(p.proowner) <> 'riskmesh_app'
  LOOP
    EXECUTE format('ALTER FUNCTION %s OWNER TO riskmesh_app', o.sig);
  END LOOP;
END $$;
SQL
echo "riskmesh_app is ready"
