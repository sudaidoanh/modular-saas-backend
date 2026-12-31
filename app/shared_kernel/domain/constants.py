from __future__ import annotations

from enum import StrEnum

APP_RUNTIME_ROLE = "app_runtime"
DB_OWNER_ROLE = "msb_owner"
DEFAULT_CURRENCY = "USD"
DEFAULT_ACCENT_COLOR = "#0F766E"
DEFAULT_SURFACE_THEME = "light"
PLATFORM_COMMISSION_RATE_BPS = 100  # 1.00% GMV commission due on the 1st of each month

MAX_PAGE = 200
MAX_PAGE_SIZE = 200
DEFAULT_PAGE_SIZE = 20

DEFAULT_TECH_TTL_DAYS = 3
MAX_TECH_TTL_DAYS = 30
TRACEABLE_MODULES: tuple[str, ...] = (
    "commerce",
    "inventory",
    "accounting",
    "hrm",
    "lookup",
    "blog",
    "async_jobs",
    "audit",
)

RESERVED_SUBDOMAINS: frozenset[str] = frozenset({"www", "platform", "api", "admin"})

COMPANY_TABLES: tuple[str, ...] = (
    "branches",
    "workspace_ui_configs",
    "categories",
    "products",
    "branch_inventory",
    "stock_transfers",
    "orders",
    "order_items",
    "order_refunds",
    "payment_ledger",
    "chart_of_accounts",
    "journal_entries",
    "journal_lines",
    "accounting_period_locks",
    "employees",
    "payroll_runs",
    "lookup_records",
    "lookup_orders",
    "blog_posts",
    "async_jobs",
    "audit_logs",
    "outbox_events",
    "idempotency_keys",
    "maintenance_access_requests",
    "tenant_messages",
    "kanban_tasks",
    "kanban_task_comments",
)


class AuthRealm(StrEnum):
    PLATFORM = "platform"
    TENANT = "tenant"


class ModuleKey(StrEnum):
    COMMERCE = "commerce"
    INVENTORY = "inventory"
    ACCOUNTING = "accounting"
    HRM = "hrm"
    LOOKUP = "lookup"
    BLOG = "blog"
    ASYNC_JOBS = "async_jobs"


class PlanCode(StrEnum):
    STARTER = "starter"
    GROWTH = "growth"
    ENTERPRISE = "enterprise"


class Role(StrEnum):
    PLATFORM_ADMIN = "platform_admin"
    COMPANY_OWNER = "company_owner"
    BRANCH_MANAGER = "branch_manager"
    ACCOUNTANT = "accountant"
    SELLER = "seller"
    CUSTOMER_SERVICE = "customer_service"
    MAINTENANCE_TECH = "maintenance_tech"


class Permission(StrEnum):
    PLATFORM_MANAGE = "platform:manage"
    COMPANY_BILLING = "company:billing"
    BRANCHES_MANAGE = "branches:manage"
    TEAM_MANAGE = "team:manage"
    DASHBOARD_VIEW = "dashboard:view"
    CATALOG_READ = "catalog:read"
    CATALOG_WRITE = "catalog:write"
    ORDERS_READ = "orders:read"
    ORDERS_MANAGE = "orders:manage"
    ACCOUNTING_READ = "accounting:read"
    ACCOUNTING_WRITE = "accounting:write"
    HRM_READ = "hrm:read"
    HRM_WRITE = "hrm:write"
    LOOKUP_MANAGE = "lookup:manage"
    BLOG_WRITE = "blog:write"
    LAYOUT_WRITE = "layout:write"
    JOBS_IMPORT = "jobs:import"
    JOBS_EXPORT = "jobs:export"
    ISOLATION_INSPECT = "isolation:inspect"
    MAINTENANCE_MANAGE = "maintenance:manage"
    MAINTENANCE_TRACE = "maintenance:trace"


class PaymentFlowType(StrEnum):
    SUBSCRIPTION = "subscription"
    ORDER = "order"
    LOOKUP = "lookup"
    COMMISSION_INVOICE = "commission_invoice"


class OrderStatus(StrEnum):
    PENDING_PAYMENT = "pending_payment"
    PAID = "paid"
    PROCESSING = "processing"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    CANCELLED = "cancelled"
    REFUNDED = "refunded"


class PaymentStatus(StrEnum):
    UNPAID = "unpaid"
    PAID = "paid"
    FAILED = "failed"
    PARTIALLY_REFUNDED = "partially_refunded"
    REFUNDED = "refunded"


class PaymentEventType(StrEnum):
    SUCCEEDED = "payment.succeeded"
    FAILED = "payment.failed"
    REFUNDED = "payment.refunded"


class QueueLane(StrEnum):
    FAST = "relay-fast"
    BATCH = "pdf-batch"


class StorageBucketKind(StrEnum):
    UPLOADS = "uploads"
    EXPORTS = "exports"


class CloudProviderKind(StrEnum):
    LOCAL = "local"
    AWS_FLOCI = "aws_floci"
    AZURE_FLOCI = "azure_floci"


class JobType(StrEnum):
    IMPORT_PRODUCTS = "import_products"
    EXPORT_ORDERS = "export_orders"


class JobStatus(StrEnum):
    QUEUED = "queued"
    COMPLETED = "completed"
    DEAD_LETTERED = "dead_lettered"


class SupportTicketStatus(StrEnum):
    NEW = "new"
    TRIAGING = "triaging"
    INVESTIGATING = "investigating"
    WAITING_TENANT = "waiting_tenant"
    RESOLVED = "resolved"
    CLOSED = "closed"


class SupportTicketPriority(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    URGENT = "urgent"


class SupportTicketCategory(StrEnum):
    BUG = "bug"
    INVESTIGATION = "investigation"
    BILLING = "billing"
    MODULE_HELP = "module_help"
    SECURITY = "security"
