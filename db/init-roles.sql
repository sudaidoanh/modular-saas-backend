-- Restricted non-superuser runtime role (NOSUPERUSER, NOBYPASSRLS)
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_runtime') THEN
    CREATE ROLE app_runtime LOGIN PASSWORD 'app_runtime_dev_password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  END IF;
END
$$;

GRANT CONNECT ON DATABASE modular_saas TO app_runtime;
GRANT USAGE ON SCHEMA public TO app_runtime;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_runtime;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO app_runtime;

-- Dedicated replication role for PostgreSQL 16 streaming read replica
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'replicator') THEN
    CREATE ROLE replicator WITH REPLICATION LOGIN PASSWORD 'replicator_dev_password';
  END IF;
END
$$;

-- Dedicated DB-owner role for tenant DDL migrations, retention purges & anniversary billing
-- (NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOBYPASSRLS)
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'msb_owner') THEN
    CREATE ROLE msb_owner LOGIN PASSWORD 'msb_owner_dev_password' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
  END IF;
END
$$;

GRANT CONNECT, CREATE ON DATABASE modular_saas TO msb_owner;
GRANT ALL ON SCHEMA public TO msb_owner;
GRANT ALL ON ALL TABLES IN SCHEMA public TO msb_owner;
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO msb_owner;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO msb_owner;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO msb_owner;

-- Idempotently transfer ownership of any existing company_* schemas, tables & sequences
-- to msb_owner and attach scoped SELECT RLS policy for owner_company_read_session().
DO $$
DECLARE
  s RECORD;
  t RECORD;
  seq RECORD;
  has_company_id BOOLEAN;
BEGIN
  FOR s IN
    SELECT nspname FROM pg_namespace WHERE nspname LIKE 'company\_%' ESCAPE '\'
  LOOP
    EXECUTE format('ALTER SCHEMA %I OWNER TO msb_owner', s.nspname);
    FOR t IN
      SELECT tablename FROM pg_tables WHERE schemaname = s.nspname
    LOOP
      EXECUTE format('ALTER TABLE %I.%I OWNER TO msb_owner', s.nspname, t.tablename);
      SELECT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = s.nspname
          AND table_name = t.tablename
          AND column_name = 'company_id'
      ) INTO has_company_id;
      IF has_company_id THEN
        EXECUTE format('DROP POLICY IF EXISTS owner_isolation_read_policy ON %I.%I', s.nspname, t.tablename);
        EXECUTE format(
          'CREATE POLICY owner_isolation_read_policy ON %I.%I FOR SELECT TO msb_owner USING (company_id = NULLIF(current_setting(''app.current_company_id'', true), '''')::uuid)',
          s.nspname,
          t.tablename
        );
      END IF;
    END LOOP;
    FOR seq IN
      SELECT sequencename FROM pg_sequences WHERE schemaname = s.nspname
    LOOP
      EXECUTE format('ALTER SEQUENCE %I.%I OWNER TO msb_owner', s.nspname, seq.sequencename);
    END LOOP;
  END LOOP;
END
$$;
