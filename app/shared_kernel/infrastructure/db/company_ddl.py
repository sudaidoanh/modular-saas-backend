from __future__ import annotations

import re

from sqlalchemy import Connection, text

from app.shared_kernel.domain.constants import APP_RUNTIME_ROLE, DB_OWNER_ROLE, ModuleKey

SAFE_SCHEMA_RE = re.compile(r"\Acompany_[a-z0-9_]{2,64}\Z")

CORE_COMPANY_TABLES: tuple[str, ...] = (
    "branches",
    "workspace_ui_configs",
    "payment_ledger",
    "audit_logs",
    "outbox_events",
    "idempotency_keys",
    "maintenance_access_requests",
    "tenant_messages",
    "kanban_tasks",
    "kanban_task_comments",
)

MODULE_TABLE_GROUPS: dict[ModuleKey, tuple[str, ...]] = {
    ModuleKey.COMMERCE: ("categories", "products", "orders", "order_items", "order_refunds"),
    ModuleKey.INVENTORY: ("branch_inventory", "stock_transfers"),
    ModuleKey.ACCOUNTING: (
        "chart_of_accounts",
        "journal_entries",
        "journal_lines",
        "accounting_period_locks",
    ),
    ModuleKey.HRM: ("employees", "payroll_runs"),
    ModuleKey.LOOKUP: ("lookup_records", "lookup_orders"),
    ModuleKey.BLOG: ("blog_posts",),
    ModuleKey.ASYNC_JOBS: ("async_jobs",),
}

MODULE_PROVISION_ORDER: tuple[ModuleKey, ...] = (
    ModuleKey.COMMERCE,
    ModuleKey.INVENTORY,
    ModuleKey.ACCOUNTING,
    ModuleKey.HRM,
    ModuleKey.LOOKUP,
    ModuleKey.BLOG,
    ModuleKey.ASYNC_JOBS,
)


def assert_safe_schema_name(schema_name: str) -> str:
    if not SAFE_SCHEMA_RE.match(schema_name):
        raise ValueError(f"Unsafe PostgreSQL schema identifier: {schema_name!r}")
    return schema_name


def _grant_and_force_rls(conn: Connection, safe: str, tables: tuple[str, ...]) -> None:
    conn.execute(text(f"GRANT USAGE ON SCHEMA {safe} TO {APP_RUNTIME_ROLE}, {DB_OWNER_ROLE}"))
    for table in tables:
        conn.execute(
            text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {safe}.{table} TO {APP_RUNTIME_ROLE}")
        )
        conn.execute(text(f"GRANT ALL ON {safe}.{table} TO {DB_OWNER_ROLE}"))
        conn.execute(text(f"ALTER TABLE {safe}.{table} ENABLE ROW LEVEL SECURITY"))
        conn.execute(text(f"ALTER TABLE {safe}.{table} FORCE ROW LEVEL SECURITY"))
        conn.execute(text(f"DROP POLICY IF EXISTS company_isolation_policy ON {safe}.{table}"))
        conn.execute(
            text(
                f"""
                CREATE POLICY company_isolation_policy ON {safe}.{table}
                FOR ALL TO {APP_RUNTIME_ROLE}
                USING (
                    company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid
                )
                WITH CHECK (
                    company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid
                )
                """
            )
        )
        conn.execute(text(f"DROP POLICY IF EXISTS owner_isolation_read_policy ON {safe}.{table}"))
        conn.execute(
            text(
                f"""
                CREATE POLICY owner_isolation_read_policy ON {safe}.{table}
                FOR SELECT TO {DB_OWNER_ROLE}
                USING (
                    company_id = NULLIF(current_setting('app.current_company_id', true), '')::uuid
                )
                """
            )
        )


def _core_ddl(safe: str) -> str:
    return f"""
        CREATE TABLE IF NOT EXISTS {safe}.branches (
            id UUID PRIMARY KEY,
            company_id UUID NOT NULL,
            code VARCHAR(24) NOT NULL UNIQUE,
            name VARCHAR(120) NOT NULL,
            city VARCHAR(80) NOT NULL DEFAULT '',
            address TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            manager_name VARCHAR(120) NOT NULL DEFAULT '',
            is_headquarters BOOLEAN NOT NULL DEFAULT FALSE,
            is_active BOOLEAN NOT NULL DEFAULT TRUE,
            translations_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            version_lock INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        ALTER TABLE {safe}.branches
            ADD COLUMN IF NOT EXISTS version_lock INTEGER NOT NULL DEFAULT 1;
        ALTER TABLE {safe}.branches
            ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '';
        ALTER TABLE {safe}.branches
            ADD COLUMN IF NOT EXISTS translations_json JSONB NOT NULL DEFAULT '{{}}'::jsonb;

        CREATE TABLE IF NOT EXISTS {safe}.workspace_ui_configs (
            id UUID PRIMARY KEY,
            company_id UUID NOT NULL UNIQUE,
            brand_name VARCHAR(120) NOT NULL,
            tagline VARCHAR(200) NOT NULL DEFAULT '',
            accent_color VARCHAR(24) NOT NULL DEFAULT '#0F766E',
            surface_theme VARCHAR(24) NOT NULL DEFAULT 'light',
            logo_url TEXT,
            seo_title VARCHAR(160) NOT NULL DEFAULT '',
            seo_description VARCHAR(300) NOT NULL DEFAULT '',
            seo_keywords VARCHAR(240) NOT NULL DEFAULT '',
            header_menu_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            homepage_blocks_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            sidebar_items_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            dashboard_panels_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            show_storefront_sidebar BOOLEAN NOT NULL DEFAULT TRUE,
            storefront_sidebar_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            home_featured_limit INTEGER NOT NULL DEFAULT 4,
            home_blog_limit INTEGER NOT NULL DEFAULT 3,
            home_lookup_limit INTEGER NOT NULL DEFAULT 3,
            translations_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            custom_pages_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            version_lock INTEGER NOT NULL DEFAULT 1,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        ALTER TABLE {safe}.workspace_ui_configs
            ADD COLUMN IF NOT EXISTS version_lock INTEGER NOT NULL DEFAULT 1;
        ALTER TABLE {safe}.workspace_ui_configs
            ADD COLUMN IF NOT EXISTS logo_url TEXT;
        ALTER TABLE {safe}.workspace_ui_configs
            ADD COLUMN IF NOT EXISTS show_storefront_sidebar BOOLEAN NOT NULL DEFAULT TRUE;
        ALTER TABLE {safe}.workspace_ui_configs
            ADD COLUMN IF NOT EXISTS storefront_sidebar_json JSONB NOT NULL DEFAULT '[]'::jsonb;
        ALTER TABLE {safe}.workspace_ui_configs
            ADD COLUMN IF NOT EXISTS home_featured_limit INTEGER NOT NULL DEFAULT 4;
        ALTER TABLE {safe}.workspace_ui_configs
            ADD COLUMN IF NOT EXISTS home_blog_limit INTEGER NOT NULL DEFAULT 3;
        ALTER TABLE {safe}.workspace_ui_configs
            ADD COLUMN IF NOT EXISTS home_lookup_limit INTEGER NOT NULL DEFAULT 3;
        ALTER TABLE {safe}.workspace_ui_configs
            ADD COLUMN IF NOT EXISTS translations_json JSONB NOT NULL DEFAULT '{{}}'::jsonb;
        ALTER TABLE {safe}.workspace_ui_configs
            ADD COLUMN IF NOT EXISTS custom_pages_json JSONB NOT NULL DEFAULT '[]'::jsonb;

        CREATE TABLE IF NOT EXISTS {safe}.payment_ledger (
            id UUID PRIMARY KEY,
            company_id UUID NOT NULL,
            branch_id UUID REFERENCES {safe}.branches(id) ON DELETE SET NULL,
            flow_type VARCHAR(32) NOT NULL,
            reference_id UUID NOT NULL,
            intent_id VARCHAR(80) NOT NULL,
            provider VARCHAR(40) NOT NULL DEFAULT 'sandbox_hmac',
            event_type VARCHAR(48) NOT NULL,
            amount_cents INTEGER NOT NULL,
            currency VARCHAR(8) NOT NULL DEFAULT 'USD',
            idempotency_key VARCHAR(128) NOT NULL UNIQUE,
            status VARCHAR(32) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS {safe}.audit_logs (
            id UUID PRIMARY KEY,
            company_id UUID NOT NULL,
            branch_id UUID REFERENCES {safe}.branches(id) ON DELETE SET NULL,
            actor_email VARCHAR(160) NOT NULL,
            actor_role VARCHAR(40) NOT NULL DEFAULT '',
            action VARCHAR(80) NOT NULL,
            resource_type VARCHAR(64) NOT NULL,
            resource_id VARCHAR(80) NOT NULL DEFAULT '',
            metadata_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS {safe}.outbox_events (
            id UUID PRIMARY KEY,
            company_id UUID NOT NULL,
            aggregate_type VARCHAR(64) NOT NULL,
            aggregate_id VARCHAR(80) NOT NULL,
            event_type VARCHAR(80) NOT NULL,
            payload_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
            status VARCHAR(24) NOT NULL DEFAULT 'pending',
            attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
            max_attempts INTEGER NOT NULL DEFAULT 3 CHECK (max_attempts > 0),
            last_error TEXT NOT NULL DEFAULT '',
            available_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            processed_at TIMESTAMPTZ,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        CREATE TABLE IF NOT EXISTS {safe}.idempotency_keys (
            id UUID PRIMARY KEY,
            company_id UUID NOT NULL,
            idempotency_key VARCHAR(128) NOT NULL,
            method VARCHAR(10) NOT NULL,
            path VARCHAR(255) NOT NULL,
            request_hash CHAR(64) NOT NULL,
            status VARCHAR(24) NOT NULL DEFAULT 'processing',
            response_status INTEGER,
            response_body JSONB,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            expires_at TIMESTAMPTZ NOT NULL DEFAULT (NOW() + INTERVAL '24 hours'),
            UNIQUE (company_id, idempotency_key)
        );

        CREATE TABLE IF NOT EXISTS {safe}.maintenance_access_requests (
            id UUID PRIMARY KEY,
            company_id UUID NOT NULL,
            technician_user_id UUID NOT NULL,
            technician_email VARCHAR(160) NOT NULL,
            technician_name VARCHAR(120) NOT NULL DEFAULT '',
            module_code VARCHAR(32) NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            status VARCHAR(24) NOT NULL DEFAULT 'pending',
            requested_duration_hours INTEGER NOT NULL DEFAULT 24
                CHECK (requested_duration_hours > 0),
            approved_by_email VARCHAR(160),
            approved_at TIMESTAMPTZ,
            expires_at TIMESTAMPTZ,
            revoked_at TIMESTAMPTZ,
            review_note TEXT NOT NULL DEFAULT '',
            version_lock INTEGER NOT NULL DEFAULT 1,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        CREATE INDEX IF NOT EXISTS idx_maint_req_company_tech_mod_status
            ON {safe}.maintenance_access_requests (
                company_id, technician_user_id, module_code, status, created_at DESC
            );

        CREATE TABLE IF NOT EXISTS {safe}.tenant_messages (
            id UUID PRIMARY KEY,
            company_id UUID NOT NULL,
            room_key VARCHAR(80) NOT NULL DEFAULT 'general',
            sender_user_id UUID NOT NULL,
            sender_email VARCHAR(160) NOT NULL,
            sender_name VARCHAR(120) NOT NULL DEFAULT '',
            recipient_user_id UUID,
            body TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        CREATE INDEX IF NOT EXISTS idx_tenant_messages_company_room_created
            ON {safe}.tenant_messages (company_id, room_key, created_at DESC);

        CREATE TABLE IF NOT EXISTS {safe}.kanban_tasks (
            id UUID PRIMARY KEY,
            company_id UUID NOT NULL,
            branch_id UUID REFERENCES {safe}.branches(id) ON DELETE SET NULL,
            task_number VARCHAR(32) NOT NULL UNIQUE,
            title VARCHAR(200) NOT NULL,
            description TEXT NOT NULL DEFAULT '',
            status VARCHAR(32) NOT NULL DEFAULT 'todo',
            priority VARCHAR(16) NOT NULL DEFAULT 'medium',
            assignee_user_id UUID,
            assignee_name VARCHAR(120) NOT NULL DEFAULT '',
            assignee_email VARCHAR(160) NOT NULL DEFAULT '',
            due_date VARCHAR(24),
            tags_json JSONB NOT NULL DEFAULT '[]'::jsonb,
            position INTEGER NOT NULL DEFAULT 0,
            version_lock INTEGER NOT NULL DEFAULT 1,
            created_by_email VARCHAR(160) NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        CREATE INDEX IF NOT EXISTS idx_kanban_tasks_company_status_pos
            ON {safe}.kanban_tasks (company_id, status, position);
        CREATE INDEX IF NOT EXISTS idx_kanban_tasks_company_priority
            ON {safe}.kanban_tasks (company_id, priority);
        CREATE INDEX IF NOT EXISTS idx_kanban_tasks_company_branch
            ON {safe}.kanban_tasks (company_id, branch_id);

        CREATE TABLE IF NOT EXISTS {safe}.kanban_task_comments (
            id UUID PRIMARY KEY,
            company_id UUID NOT NULL,
            task_id UUID NOT NULL REFERENCES {safe}.kanban_tasks(id) ON DELETE CASCADE,
            author_user_id UUID,
            author_email VARCHAR(160) NOT NULL,
            author_name VARCHAR(120) NOT NULL,
            body TEXT NOT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );

        CREATE INDEX IF NOT EXISTS idx_kanban_task_comments_company_task_created
            ON {safe}.kanban_task_comments (company_id, task_id, created_at ASC);

        CREATE INDEX IF NOT EXISTS idx_audit_logs_company_branch_created
            ON {safe}.audit_logs (company_id, branch_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_audit_logs_company_action_created
            ON {safe}.audit_logs (company_id, action, created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_outbox_events_company_status_next
            ON {safe}.outbox_events (company_id, status, available_at);
    """


def _module_ddl(safe: str, module_key: ModuleKey) -> str:
    if module_key == ModuleKey.COMMERCE:
        return f"""
            CREATE TABLE IF NOT EXISTS {safe}.categories (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                name VARCHAR(120) NOT NULL,
                slug VARCHAR(80) NOT NULL UNIQUE,
                description TEXT NOT NULL DEFAULT '',
                icon VARCHAR(32) NOT NULL DEFAULT 'tag',
                sort_order INTEGER NOT NULL DEFAULT 0,
                is_visible BOOLEAN NOT NULL DEFAULT TRUE,
                translations_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                version_lock INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            ALTER TABLE {safe}.categories
                ADD COLUMN IF NOT EXISTS version_lock INTEGER NOT NULL DEFAULT 1;
            ALTER TABLE {safe}.categories
                ADD COLUMN IF NOT EXISTS translations_json JSONB NOT NULL DEFAULT '{{}}'::jsonb;

            CREATE TABLE IF NOT EXISTS {safe}.products (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                branch_id UUID REFERENCES {safe}.branches(id) ON DELETE SET NULL,
                category_id UUID REFERENCES {safe}.categories(id) ON DELETE SET NULL,
                sku VARCHAR(64) NOT NULL UNIQUE,
                name VARCHAR(160) NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
                currency VARCHAR(8) NOT NULL DEFAULT 'USD',
                stock_qty INTEGER NOT NULL DEFAULT 0 CHECK (stock_qty >= 0),
                image_url TEXT NOT NULL DEFAULT '',
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                translations_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                version_lock INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            ALTER TABLE {safe}.products
                ADD COLUMN IF NOT EXISTS version_lock INTEGER NOT NULL DEFAULT 1;
            ALTER TABLE {safe}.products
                ADD COLUMN IF NOT EXISTS translations_json JSONB NOT NULL DEFAULT '{{}}'::jsonb;

            CREATE TABLE IF NOT EXISTS {safe}.orders (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                branch_id UUID NOT NULL REFERENCES {safe}.branches(id) ON DELETE RESTRICT,
                order_number VARCHAR(40) NOT NULL UNIQUE,
                customer_email VARCHAR(160) NOT NULL,
                customer_name VARCHAR(120) NOT NULL,
                status VARCHAR(32) NOT NULL DEFAULT 'pending_payment',
                payment_status VARCHAR(32) NOT NULL DEFAULT 'unpaid',
                total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
                commission_cents INTEGER NOT NULL DEFAULT 0 CHECK (commission_cents >= 0),
                refunded_cents INTEGER NOT NULL DEFAULT 0 CHECK (refunded_cents >= 0),
                currency VARCHAR(8) NOT NULL DEFAULT 'USD',
                notes TEXT NOT NULL DEFAULT '',
                version_lock INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            ALTER TABLE {safe}.orders
                ADD COLUMN IF NOT EXISTS refunded_cents INTEGER NOT NULL DEFAULT 0
                CHECK (refunded_cents >= 0);
            ALTER TABLE {safe}.orders
                ADD COLUMN IF NOT EXISTS version_lock INTEGER NOT NULL DEFAULT 1;

            CREATE TABLE IF NOT EXISTS {safe}.order_items (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                order_id UUID NOT NULL REFERENCES {safe}.orders(id) ON DELETE CASCADE,
                product_id UUID REFERENCES {safe}.products(id) ON DELETE SET NULL,
                product_name VARCHAR(160) NOT NULL,
                sku VARCHAR(64) NOT NULL,
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                unit_price_cents INTEGER NOT NULL CHECK (unit_price_cents >= 0)
            );

            CREATE TABLE IF NOT EXISTS {safe}.order_refunds (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                order_id UUID NOT NULL REFERENCES {safe}.orders(id) ON DELETE CASCADE,
                branch_id UUID NOT NULL REFERENCES {safe}.branches(id) ON DELETE RESTRICT,
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                commission_reversal_cents INTEGER NOT NULL DEFAULT 0
                    CHECK (commission_reversal_cents >= 0),
                reason TEXT NOT NULL DEFAULT '',
                restock_items BOOLEAN NOT NULL DEFAULT FALSE,
                refunded_by_email VARCHAR(160) NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS idx_products_company_cat_active_created
                ON {safe}.products (company_id, category_id, is_active, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_products_company_branch_active_created
                ON {safe}.products (company_id, branch_id, is_active, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_products_company_lower_sku
                ON {safe}.products (company_id, lower(sku));
            CREATE INDEX IF NOT EXISTS idx_products_company_lower_name
                ON {safe}.products (company_id, lower(name));
            CREATE INDEX IF NOT EXISTS idx_categories_company_vis_sort
                ON {safe}.categories (company_id, is_visible, sort_order, name);
            CREATE INDEX IF NOT EXISTS idx_orders_company_branch_status_created
                ON {safe}.orders (company_id, branch_id, status, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_orders_company_status_created
                ON {safe}.orders (company_id, status, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_orders_company_email_created
                ON {safe}.orders (company_id, lower(customer_email), created_at DESC);
        """

    if module_key == ModuleKey.INVENTORY:
        return f"""
            CREATE TABLE IF NOT EXISTS {safe}.branch_inventory (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                branch_id UUID NOT NULL REFERENCES {safe}.branches(id) ON DELETE CASCADE,
                product_id UUID NOT NULL REFERENCES {safe}.products(id) ON DELETE CASCADE,
                stock_qty INTEGER NOT NULL DEFAULT 0 CHECK (stock_qty >= 0),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (branch_id, product_id)
            );

            CREATE TABLE IF NOT EXISTS {safe}.stock_transfers (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                product_id UUID NOT NULL REFERENCES {safe}.products(id) ON DELETE CASCADE,
                from_branch_id UUID NOT NULL REFERENCES {safe}.branches(id) ON DELETE RESTRICT,
                to_branch_id UUID NOT NULL REFERENCES {safe}.branches(id) ON DELETE RESTRICT,
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                notes TEXT NOT NULL DEFAULT '',
                transferred_by_email VARCHAR(160) NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                CHECK (from_branch_id <> to_branch_id)
            );

            CREATE INDEX IF NOT EXISTS idx_branch_inv_company_branch_prod
                ON {safe}.branch_inventory (company_id, branch_id, product_id);
            CREATE INDEX IF NOT EXISTS idx_stock_transfers_company_created
                ON {safe}.stock_transfers (company_id, created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_stock_transfers_company_from_to
                ON {safe}.stock_transfers (
                    company_id, from_branch_id, to_branch_id, created_at DESC
                );
        """

    if module_key == ModuleKey.ACCOUNTING:
        return f"""
            CREATE TABLE IF NOT EXISTS {safe}.chart_of_accounts (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                code VARCHAR(16) NOT NULL UNIQUE,
                name VARCHAR(120) NOT NULL,
                account_type VARCHAR(24) NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS {safe}.journal_entries (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                branch_id UUID REFERENCES {safe}.branches(id) ON DELETE SET NULL,
                entry_number VARCHAR(48) NOT NULL UNIQUE,
                reference_type VARCHAR(40) NOT NULL,
                reference_id UUID NOT NULL,
                description TEXT NOT NULL,
                entry_date DATE NOT NULL DEFAULT CURRENT_DATE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE TABLE IF NOT EXISTS {safe}.journal_lines (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                journal_entry_id UUID NOT NULL REFERENCES {safe}.journal_entries(id)
                    ON DELETE CASCADE,
                account_code VARCHAR(16) NOT NULL REFERENCES {safe}.chart_of_accounts(code),
                debit_cents BIGINT NOT NULL DEFAULT 0 CHECK (debit_cents >= 0),
                credit_cents BIGINT NOT NULL DEFAULT 0 CHECK (credit_cents >= 0),
                memo VARCHAR(200) NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS {safe}.accounting_period_locks (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                period_month VARCHAR(7) NOT NULL UNIQUE,
                locked_by_email VARCHAR(160) NOT NULL DEFAULT '',
                locked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS idx_journal_entries_company_branch_date
                ON {safe}.journal_entries (company_id, branch_id, entry_date DESC);
        """

    if module_key == ModuleKey.HRM:
        return f"""
            CREATE TABLE IF NOT EXISTS {safe}.employees (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                branch_id UUID NOT NULL REFERENCES {safe}.branches(id) ON DELETE RESTRICT,
                employee_code VARCHAR(32) NOT NULL UNIQUE,
                full_name VARCHAR(120) NOT NULL,
                email VARCHAR(160) NOT NULL,
                department VARCHAR(64) NOT NULL,
                job_title VARCHAR(80) NOT NULL,
                monthly_salary_cents INTEGER NOT NULL CHECK (monthly_salary_cents >= 0),
                status VARCHAR(24) NOT NULL DEFAULT 'active',
                version_lock INTEGER NOT NULL DEFAULT 1,
                hired_at DATE NOT NULL DEFAULT CURRENT_DATE
            );

            ALTER TABLE {safe}.employees
                ADD COLUMN IF NOT EXISTS version_lock INTEGER NOT NULL DEFAULT 1;

            CREATE TABLE IF NOT EXISTS {safe}.payroll_runs (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                branch_id UUID NOT NULL REFERENCES {safe}.branches(id) ON DELETE RESTRICT,
                pay_month VARCHAR(7) NOT NULL,
                employee_count INTEGER NOT NULL CHECK (employee_count > 0),
                total_salary_cents BIGINT NOT NULL CHECK (total_salary_cents > 0),
                journal_entry_id UUID,
                status VARCHAR(24) NOT NULL DEFAULT 'posted',
                run_by_email VARCHAR(160) NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (pay_month, branch_id)
            );

            ALTER TABLE {safe}.payroll_runs
                ALTER COLUMN journal_entry_id DROP NOT NULL;
            ALTER TABLE {safe}.payroll_runs
                DROP CONSTRAINT IF EXISTS payroll_runs_journal_entry_id_fkey;

            CREATE INDEX IF NOT EXISTS idx_employees_company_branch_status
                ON {safe}.employees (company_id, branch_id, status, hired_at DESC);
            CREATE INDEX IF NOT EXISTS idx_payroll_runs_company_branch_month
                ON {safe}.payroll_runs (company_id, branch_id, pay_month DESC);
        """

    if module_key == ModuleKey.LOOKUP:
        return f"""
            CREATE TABLE IF NOT EXISTS {safe}.lookup_records (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                record_code VARCHAR(64) NOT NULL UNIQUE,
                category VARCHAR(64) NOT NULL,
                subject_name VARCHAR(160) NOT NULL,
                status_badge VARCHAR(40) NOT NULL DEFAULT 'verified',
                summary TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                details_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                translations_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                query_fee_cents INTEGER NOT NULL DEFAULT 250 CHECK (query_fee_cents >= 0),
                version_lock INTEGER NOT NULL DEFAULT 1,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            ALTER TABLE {safe}.lookup_records
                ADD COLUMN IF NOT EXISTS version_lock INTEGER NOT NULL DEFAULT 1;
            ALTER TABLE {safe}.lookup_records
                ADD COLUMN IF NOT EXISTS description TEXT NOT NULL DEFAULT '';
            ALTER TABLE {safe}.lookup_records
                ADD COLUMN IF NOT EXISTS translations_json JSONB NOT NULL DEFAULT '{{}}'::jsonb;

            CREATE TABLE IF NOT EXISTS {safe}.lookup_orders (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                record_code VARCHAR(64) NOT NULL REFERENCES {safe}.lookup_records(record_code),
                requester_email VARCHAR(160) NOT NULL,
                fee_cents INTEGER NOT NULL,
                payment_status VARCHAR(24) NOT NULL DEFAULT 'unpaid',
                intent_id VARCHAR(80) NOT NULL,
                unlocked_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS idx_lookup_records_company_cat_created
                ON {safe}.lookup_records (company_id, category, created_at DESC);
        """

    if module_key == ModuleKey.BLOG:
        return f"""
            CREATE TABLE IF NOT EXISTS {safe}.blog_posts (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                slug VARCHAR(120) NOT NULL UNIQUE,
                title VARCHAR(180) NOT NULL,
                excerpt TEXT NOT NULL DEFAULT '',
                content_md TEXT NOT NULL DEFAULT '',
                cover_image_url TEXT NOT NULL DEFAULT '',
                seo_title VARCHAR(160) NOT NULL DEFAULT '',
                seo_description VARCHAR(300) NOT NULL DEFAULT '',
                author_name VARCHAR(120) NOT NULL DEFAULT '',
                is_published BOOLEAN NOT NULL DEFAULT TRUE,
                translations_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                version_lock INTEGER NOT NULL DEFAULT 1,
                published_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            ALTER TABLE {safe}.blog_posts
                ADD COLUMN IF NOT EXISTS cover_image_url TEXT NOT NULL DEFAULT '';
            ALTER TABLE {safe}.blog_posts
                ADD COLUMN IF NOT EXISTS version_lock INTEGER NOT NULL DEFAULT 1;
            ALTER TABLE {safe}.blog_posts
                ADD COLUMN IF NOT EXISTS translations_json JSONB NOT NULL DEFAULT '{{}}'::jsonb;

            CREATE INDEX IF NOT EXISTS idx_blog_posts_company_pub_created
                ON {safe}.blog_posts (company_id, is_published, published_at DESC NULLS LAST);
        """

    if module_key == ModuleKey.ASYNC_JOBS:
        return f"""
            CREATE TABLE IF NOT EXISTS {safe}.async_jobs (
                id UUID PRIMARY KEY,
                company_id UUID NOT NULL,
                job_type VARCHAR(32) NOT NULL,
                status VARCHAR(32) NOT NULL DEFAULT 'queued',
                cloud_provider VARCHAR(32) NOT NULL DEFAULT 'local',
                storage_bucket VARCHAR(120) NOT NULL DEFAULT '',
                storage_key TEXT NOT NULL DEFAULT '',
                queue_lane VARCHAR(48) NOT NULL DEFAULT 'relay-fast',
                message_id VARCHAR(128) NOT NULL DEFAULT '',
                summary_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                error_message TEXT NOT NULL DEFAULT '',
                created_by VARCHAR(160) NOT NULL DEFAULT '',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );

            CREATE INDEX IF NOT EXISTS idx_async_jobs_company_status_created
                ON {safe}.async_jobs (company_id, status, created_at DESC);
        """

    raise ValueError(f"Unsupported module key for DDL provisioning: {module_key!r}")


def provision_company_core_schema(conn: Connection, schema_name: str) -> None:
    """Idempotently provision the isolated schema and core tables with FORCE RLS."""
    safe = assert_safe_schema_name(schema_name)
    conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {safe}"))
    conn.execute(text(_core_ddl(safe)))
    _grant_and_force_rls(conn, safe, CORE_COMPANY_TABLES)


def provision_company_module_schema(
    conn: Connection, schema_name: str, module_key: ModuleKey
) -> None:
    """Idempotently provision one module's tables and FORCE RLS inside an existing schema."""
    safe = assert_safe_schema_name(schema_name)
    conn.execute(text(_module_ddl(safe, module_key)))
    _grant_and_force_rls(conn, safe, MODULE_TABLE_GROUPS[module_key])


def drop_company_module_tables(
    conn: Connection, schema_name: str, module_key: ModuleKey
) -> list[str]:
    """Drop all tables owned by a single module in reverse dependency order."""
    safe = assert_safe_schema_name(schema_name)
    dropped: list[str] = []
    for table in reversed(MODULE_TABLE_GROUPS[module_key]):
        conn.execute(text(f"DROP TABLE IF EXISTS {safe}.{table} CASCADE"))
        dropped.append(table)
    return dropped


def drop_company_schema(conn: Connection, schema_name: str) -> None:
    """Drop an entire isolated tenant schema (used by DB-owner retention purge)."""
    safe = assert_safe_schema_name(schema_name)
    conn.execute(text(f"DROP SCHEMA IF EXISTS {safe} CASCADE"))


def provision_company_schema(conn: Connection, schema_name: str) -> None:
    """Idempotently provision core + all 7 modules (legacy full-schema backfill)."""
    provision_company_core_schema(conn, schema_name)
    for module_key in MODULE_PROVISION_ORDER:
        provision_company_module_schema(conn, schema_name, module_key)
