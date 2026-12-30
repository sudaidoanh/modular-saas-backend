from __future__ import annotations

from sqlalchemy import Connection, text

CONTROL_PLANE_DDL = """
CREATE TABLE IF NOT EXISTS public.plans (
    code VARCHAR(32) PRIMARY KEY,
    name VARCHAR(80) NOT NULL,
    monthly_price_cents INTEGER NOT NULL CHECK (monthly_price_cents >= 0),
    commission_rate_bps INTEGER NOT NULL DEFAULT 100 CHECK (commission_rate_bps >= 0),
    max_branches INTEGER NOT NULL CHECK (max_branches > 0),
    module_discount_pct INTEGER NOT NULL DEFAULT 0
        CHECK (module_discount_pct >= 0 AND module_discount_pct <= 90),
    default_modules JSONB NOT NULL DEFAULT '["blog"]'::jsonb,
    included_modules JSONB NOT NULL DEFAULT '[]'::jsonb,
    description TEXT NOT NULL DEFAULT '',
    version_lock INTEGER NOT NULL DEFAULT 1
);

ALTER TABLE public.plans
    ADD COLUMN IF NOT EXISTS version_lock INTEGER NOT NULL DEFAULT 1;
ALTER TABLE public.plans
    ADD COLUMN IF NOT EXISTS module_discount_pct INTEGER NOT NULL DEFAULT 0
    CHECK (module_discount_pct >= 0 AND module_discount_pct <= 90);
ALTER TABLE public.plans
    ADD COLUMN IF NOT EXISTS default_modules JSONB NOT NULL DEFAULT '["blog"]'::jsonb;

CREATE TABLE IF NOT EXISTS public.module_catalog (
    code VARCHAR(32) PRIMARY KEY,
    name VARCHAR(80) NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    base_monthly_price_cents INTEGER NOT NULL CHECK (base_monthly_price_cents >= 0),
    depends_on JSONB NOT NULL DEFAULT '[]'::jsonb,
    is_default_free BOOLEAN NOT NULL DEFAULT FALSE,
    sort_order INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS public.companies (
    id UUID PRIMARY KEY,
    slug VARCHAR(64) NOT NULL UNIQUE,
    name VARCHAR(120) NOT NULL,
    industry VARCHAR(64) NOT NULL,
    schema_name VARCHAR(80) NOT NULL UNIQUE,
    owner_email VARCHAR(160) NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'active',
    version_lock INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.companies
    ADD COLUMN IF NOT EXISTS version_lock INTEGER NOT NULL DEFAULT 1;

CREATE TABLE IF NOT EXISTS public.company_subscriptions (
    id UUID PRIMARY KEY,
    company_id UUID NOT NULL UNIQUE REFERENCES public.companies(id) ON DELETE CASCADE,
    plan_code VARCHAR(32) NOT NULL REFERENCES public.plans(code),
    enabled_modules JSONB NOT NULL DEFAULT '[]'::jsonb,
    status VARCHAR(24) NOT NULL DEFAULT 'active',
    current_period_start DATE NOT NULL DEFAULT CURRENT_DATE,
    current_period_end DATE NOT NULL DEFAULT (CURRENT_DATE + INTERVAL '30 days')::date,
    registered_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    billing_anchor_day INTEGER NOT NULL DEFAULT 1,
    next_billing_at TIMESTAMPTZ,
    cancelled_at TIMESTAMPTZ,
    purge_after TIMESTAMPTZ,
    warning_email_sent_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.company_subscriptions
    ADD COLUMN IF NOT EXISTS registered_at TIMESTAMPTZ NOT NULL DEFAULT NOW();
ALTER TABLE public.company_subscriptions
    ADD COLUMN IF NOT EXISTS billing_anchor_day INTEGER NOT NULL DEFAULT 1;
ALTER TABLE public.company_subscriptions
    ADD COLUMN IF NOT EXISTS next_billing_at TIMESTAMPTZ;
ALTER TABLE public.company_subscriptions
    ADD COLUMN IF NOT EXISTS cancelled_at TIMESTAMPTZ;
ALTER TABLE public.company_subscriptions
    ADD COLUMN IF NOT EXISTS purge_after TIMESTAMPTZ;
ALTER TABLE public.company_subscriptions
    ADD COLUMN IF NOT EXISTS warning_email_sent_at TIMESTAMPTZ;

UPDATE public.company_subscriptions
SET billing_anchor_day = EXTRACT(DAY FROM registered_at)::int,
    next_billing_at = registered_at + INTERVAL '1 month'
WHERE next_billing_at IS NULL;

CREATE TABLE IF NOT EXISTS public.company_module_subscriptions (
    id UUID PRIMARY KEY,
    company_id UUID NOT NULL REFERENCES public.companies(id) ON DELETE CASCADE,
    module_code VARCHAR(32) NOT NULL REFERENCES public.module_catalog(code),
    status VARCHAR(24) NOT NULL DEFAULT 'active',
    effective_price_cents INTEGER NOT NULL DEFAULT 0 CHECK (effective_price_cents >= 0),
    subscribed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    cancelled_at TIMESTAMPTZ,
    purge_after TIMESTAMPTZ,
    warning_email_sent_at TIMESTAMPTZ,
    migrated_at TIMESTAMPTZ,
    version_lock INTEGER NOT NULL DEFAULT 1,
    UNIQUE (company_id, module_code)
);

CREATE INDEX IF NOT EXISTS idx_company_mod_subs_company_status
    ON public.company_module_subscriptions (company_id, status);
CREATE INDEX IF NOT EXISTS idx_company_mod_subs_purge
    ON public.company_module_subscriptions (status, purge_after);

CREATE TABLE IF NOT EXISTS public.monthly_commission_invoices (
    id UUID PRIMARY KEY,
    invoice_number VARCHAR(48) NOT NULL UNIQUE,
    company_id UUID NOT NULL REFERENCES public.companies(id) ON DELETE CASCADE,
    billing_month VARCHAR(7) NOT NULL,
    invoice_type VARCHAR(24) NOT NULL DEFAULT 'commission',
    due_date DATE NOT NULL,
    gross_sales_cents BIGINT NOT NULL DEFAULT 0,
    refunds_cents BIGINT NOT NULL DEFAULT 0,
    net_sales_cents BIGINT NOT NULL DEFAULT 0,
    commission_rate_bps INTEGER NOT NULL DEFAULT 100,
    commission_due_cents BIGINT NOT NULL DEFAULT 0,
    plan_fee_cents BIGINT NOT NULL DEFAULT 0,
    modules_fee_cents BIGINT NOT NULL DEFAULT 0,
    total_due_cents BIGINT NOT NULL DEFAULT 0,
    period_start TIMESTAMPTZ,
    period_end TIMESTAMPTZ,
    module_breakdown_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    calculated_by_role VARCHAR(40) NOT NULL DEFAULT 'app_runtime',
    status VARCHAR(24) NOT NULL DEFAULT 'issued',
    branch_breakdown_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    payment_idempotency_key VARCHAR(128),
    paid_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT monthly_commission_invoices_company_month_type_key
        UNIQUE (company_id, billing_month, invoice_type)
);

ALTER TABLE public.monthly_commission_invoices
    ADD COLUMN IF NOT EXISTS invoice_type VARCHAR(24) NOT NULL DEFAULT 'commission';
ALTER TABLE public.monthly_commission_invoices
    ADD COLUMN IF NOT EXISTS plan_fee_cents BIGINT NOT NULL DEFAULT 0;
ALTER TABLE public.monthly_commission_invoices
    ADD COLUMN IF NOT EXISTS modules_fee_cents BIGINT NOT NULL DEFAULT 0;
ALTER TABLE public.monthly_commission_invoices
    ADD COLUMN IF NOT EXISTS total_due_cents BIGINT NOT NULL DEFAULT 0;
ALTER TABLE public.monthly_commission_invoices
    ADD COLUMN IF NOT EXISTS period_start TIMESTAMPTZ;
ALTER TABLE public.monthly_commission_invoices
    ADD COLUMN IF NOT EXISTS period_end TIMESTAMPTZ;
ALTER TABLE public.monthly_commission_invoices
    ADD COLUMN IF NOT EXISTS module_breakdown_json JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE public.monthly_commission_invoices
    ADD COLUMN IF NOT EXISTS calculated_by_role VARCHAR(40) NOT NULL DEFAULT 'app_runtime';

UPDATE public.monthly_commission_invoices
SET invoice_type = 'anniversary'
WHERE (invoice_number LIKE 'INV-ANN-%' OR invoice_number LIKE 'INV-ANV-%')
  AND invoice_type = 'commission';

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'monthly_commission_invoices_company_id_billing_month_key'
          AND conrelid = 'public.monthly_commission_invoices'::regclass
    ) THEN
        ALTER TABLE public.monthly_commission_invoices
            DROP CONSTRAINT monthly_commission_invoices_company_id_billing_month_key;
    END IF;
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'monthly_commission_invoices_company_month_type_key'
          AND conrelid = 'public.monthly_commission_invoices'::regclass
    ) THEN
        ALTER TABLE public.monthly_commission_invoices
            ADD CONSTRAINT monthly_commission_invoices_company_month_type_key
            UNIQUE (company_id, billing_month, invoice_type);
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS public.commission_accruals (
    id UUID PRIMARY KEY,
    company_id UUID NOT NULL REFERENCES public.companies(id) ON DELETE CASCADE,
    branch_id UUID NOT NULL,
    branch_name VARCHAR(120) NOT NULL DEFAULT '',
    order_id UUID NOT NULL,
    order_number VARCHAR(48) NOT NULL,
    billing_month VARCHAR(7) NOT NULL,
    entry_type VARCHAR(24) NOT NULL,
    gross_amount_cents BIGINT NOT NULL,
    commission_rate_bps INTEGER NOT NULL DEFAULT 100,
    commission_cents BIGINT NOT NULL,
    invoice_id UUID REFERENCES public.monthly_commission_invoices(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.users (
    id UUID PRIMARY KEY,
    email VARCHAR(160) NOT NULL UNIQUE,
    full_name VARCHAR(120) NOT NULL,
    password_hash TEXT NOT NULL,
    is_platform_admin BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.company_memberships (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    company_id UUID NOT NULL REFERENCES public.companies(id) ON DELETE CASCADE,
    role VARCHAR(32) NOT NULL,
    branch_id UUID,
    is_temp_maintenance BOOLEAN NOT NULL DEFAULT FALSE,
    expires_at TIMESTAMPTZ,
    revoked_at TIMESTAMPTZ,
    notes TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, company_id)
);

ALTER TABLE public.company_memberships
    ADD COLUMN IF NOT EXISTS is_temp_maintenance BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE public.company_memberships
    ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;
ALTER TABLE public.company_memberships
    ADD COLUMN IF NOT EXISTS revoked_at TIMESTAMPTZ;
ALTER TABLE public.company_memberships
    ADD COLUMN IF NOT EXISTS notes TEXT NOT NULL DEFAULT '';

CREATE INDEX IF NOT EXISTS idx_company_memberships_company_temp
    ON public.company_memberships (company_id, is_temp_maintenance, expires_at);

CREATE TABLE IF NOT EXISTS public.payment_webhook_events (
    id UUID PRIMARY KEY,
    idempotency_key VARCHAR(128) NOT NULL UNIQUE,
    company_id UUID NOT NULL REFERENCES public.companies(id) ON DELETE CASCADE,
    flow_type VARCHAR(32) NOT NULL,
    reference_id UUID NOT NULL,
    event_type VARCHAR(48) NOT NULL,
    status VARCHAR(32) NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.customer_otp_codes (
    id UUID PRIMARY KEY,
    company_id UUID NOT NULL REFERENCES public.companies(id) ON DELETE CASCADE,
    email VARCHAR(160) NOT NULL,
    code_hash VARCHAR(128) NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

ALTER TABLE public.customer_otp_codes
    ADD COLUMN IF NOT EXISTS failed_attempts INTEGER NOT NULL DEFAULT 0;

CREATE INDEX IF NOT EXISTS idx_customer_otp_codes_lookup
    ON public.customer_otp_codes (company_id, lower(email), created_at DESC);

CREATE TABLE IF NOT EXISTS public.platform_idempotency_keys (
    id UUID PRIMARY KEY,
    idempotency_key VARCHAR(128) NOT NULL UNIQUE,
    method VARCHAR(10) NOT NULL,
    path VARCHAR(255) NOT NULL,
    request_hash CHAR(64) NOT NULL,
    status VARCHAR(24) NOT NULL DEFAULT 'processing',
    response_status INTEGER,
    response_body JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL DEFAULT (NOW() + INTERVAL '24 hours')
);

CREATE TABLE IF NOT EXISTS public.schema_migration_history (
    id UUID PRIMARY KEY,
    target_schema VARCHAR(80) NOT NULL,
    version VARCHAR(64) NOT NULL,
    description VARCHAR(200) NOT NULL,
    checksum VARCHAR(64) NOT NULL,
    executed_by_role VARCHAR(40) NOT NULL DEFAULT 'msb_owner',
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (target_schema, version)
);

ALTER TABLE public.schema_migration_history
    ALTER COLUMN version TYPE VARCHAR(64);
ALTER TABLE public.schema_migration_history
    ADD COLUMN IF NOT EXISTS executed_by_role VARCHAR(40) NOT NULL DEFAULT 'msb_owner';

CREATE TABLE IF NOT EXISTS public.platform_messages (
    id UUID PRIMARY KEY,
    room_key VARCHAR(80) NOT NULL DEFAULT 'ops-general',
    sender_user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    sender_email VARCHAR(160) NOT NULL,
    sender_name VARCHAR(120) NOT NULL DEFAULT '',
    recipient_user_id UUID REFERENCES public.users(id) ON DELETE SET NULL,
    body TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_platform_messages_room_created
    ON public.platform_messages (room_key, created_at DESC);

CREATE TABLE IF NOT EXISTS public.support_tickets (
    id UUID PRIMARY KEY,
    ticket_number VARCHAR(32) NOT NULL UNIQUE,
    company_id UUID NOT NULL REFERENCES public.companies(id) ON DELETE CASCADE,
    company_slug VARCHAR(64) NOT NULL,
    company_name VARCHAR(120) NOT NULL,
    created_by_user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    created_by_email VARCHAR(160) NOT NULL,
    subject VARCHAR(200) NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    category VARCHAR(32) NOT NULL DEFAULT 'investigation',
    priority VARCHAR(24) NOT NULL DEFAULT 'medium',
    module_code VARCHAR(32) NOT NULL DEFAULT 'general',
    status VARCHAR(32) NOT NULL DEFAULT 'new',
    assignee_user_id UUID REFERENCES public.users(id) ON DELETE SET NULL,
    assignee_email VARCHAR(160),
    assignee_name VARCHAR(120),
    resolution_summary TEXT NOT NULL DEFAULT '',
    version_lock INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_support_tickets_status_priority_created
    ON public.support_tickets (status, priority, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_support_tickets_company_status_created
    ON public.support_tickets (company_id, status, created_at DESC);

CREATE TABLE IF NOT EXISTS public.support_ticket_messages (
    id UUID PRIMARY KEY,
    ticket_id UUID NOT NULL REFERENCES public.support_tickets(id) ON DELETE CASCADE,
    sender_realm VARCHAR(16) NOT NULL,
    sender_user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
    sender_email VARCHAR(160) NOT NULL,
    sender_name VARCHAR(120) NOT NULL DEFAULT '',
    body TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_support_ticket_msgs_ticket_created
    ON public.support_ticket_messages (ticket_id, created_at ASC);

GRANT USAGE ON SCHEMA public TO app_runtime, msb_owner;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO app_runtime;
GRANT ALL ON ALL TABLES IN SCHEMA public TO msb_owner;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app_runtime;
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO msb_owner;
"""


def ensure_control_plane_tables(conn: Connection) -> None:
    conn.execute(text(CONTROL_PLANE_DDL))


def init_control_plane(conn: Connection) -> None:
    ensure_control_plane_tables(conn)
