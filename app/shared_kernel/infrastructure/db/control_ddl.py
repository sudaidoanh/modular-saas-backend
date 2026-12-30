from __future__ import annotations

from sqlalchemy import Connection, text

CONTROL_PLANE_DDL = """
CREATE TABLE IF NOT EXISTS public.plans (
    code VARCHAR(32) PRIMARY KEY,
    name VARCHAR(80) NOT NULL,
    monthly_price_cents INTEGER NOT NULL CHECK (monthly_price_cents >= 0),
    commission_rate_bps INTEGER NOT NULL DEFAULT 100 CHECK (commission_rate_bps >= 0),
    max_branches INTEGER NOT NULL CHECK (max_branches > 0),
    included_modules JSONB NOT NULL DEFAULT '[]'::jsonb,
    description TEXT NOT NULL DEFAULT '',
    version_lock INTEGER NOT NULL DEFAULT 1
);

ALTER TABLE public.plans
    ADD COLUMN IF NOT EXISTS version_lock INTEGER NOT NULL DEFAULT 1;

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
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS public.monthly_commission_invoices (
    id UUID PRIMARY KEY,
    invoice_number VARCHAR(48) NOT NULL UNIQUE,
    company_id UUID NOT NULL REFERENCES public.companies(id) ON DELETE CASCADE,
    billing_month VARCHAR(7) NOT NULL,
    due_date DATE NOT NULL,
    gross_sales_cents BIGINT NOT NULL DEFAULT 0,
    refunds_cents BIGINT NOT NULL DEFAULT 0,
    net_sales_cents BIGINT NOT NULL DEFAULT 0,
    commission_rate_bps INTEGER NOT NULL DEFAULT 100,
    commission_due_cents BIGINT NOT NULL DEFAULT 0,
    status VARCHAR(24) NOT NULL DEFAULT 'issued',
    branch_breakdown_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    payment_idempotency_key VARCHAR(128),
    paid_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (company_id, billing_month)
);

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
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (user_id, company_id)
);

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
    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (target_schema, version)
);

ALTER TABLE public.schema_migration_history
    ALTER COLUMN version TYPE VARCHAR(64);

GRANT USAGE ON SCHEMA public TO app_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO app_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.customer_otp_codes TO app_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.platform_idempotency_keys TO app_runtime;
GRANT SELECT, INSERT, UPDATE, DELETE ON public.schema_migration_history TO app_runtime;
"""


def ensure_control_plane_tables(conn: Connection) -> None:
    conn.execute(text(CONTROL_PLANE_DDL))


def init_control_plane(conn: Connection) -> None:
    ensure_control_plane_tables(conn)
