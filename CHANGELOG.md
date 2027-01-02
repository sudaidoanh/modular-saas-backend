# Changelog

## [0.11.0](https://github.com/sudaidoanh/modular-saas-backend/compare/v0.10.0...v0.11.0) (2027-01-02)


### Features

* **arch:** wave 1 shared kernel clean ports, pure domain sanitizers & module_wiring AST gate ([#33](https://github.com/sudaidoanh/modular-saas-backend/issues/33)) ([d1f7ca2](https://github.com/sudaidoanh/modular-saas-backend/commit/d1f7ca24c12c184972b343a511a7c7852dada976))
* **arch:** wave 2 strict clean architecture (100% DIP, domain entities & wiring) for 7 business modules ([#34](https://github.com/sudaidoanh/modular-saas-backend/issues/34)) ([f59e630](https://github.com/sudaidoanh/modular-saas-backend/commit/f59e630d1f1b1aaa28c4279a29e02d2d2f2e0d13))
* **arch:** wave 3 strict clean architecture (100% DIP, domain rules & wiring) for 9 organization contexts ([#35](https://github.com/sudaidoanh/modular-saas-backend/issues/35)) ([415aaf0](https://github.com/sudaidoanh/modular-saas-backend/commit/415aaf0fa5772472c45247f2d05d2258214acf12))
* **arch:** wave 4 platform strict clean architecture, global ARCH504/ARCH802/ARCH905 lock & docs ([#36](https://github.com/sudaidoanh/modular-saas-backend/issues/36)) ([0744798](https://github.com/sudaidoanh/modular-saas-backend/commit/07447984bca8a92f0d398fe28c709638c923c5f4))
* **perf:** integrate Redis TTL cache, atomic Lua rate limiter & multi-node WS Pub/Sub ([#30](https://github.com/sudaidoanh/modular-saas-backend/issues/30)) ([d84a348](https://github.com/sudaidoanh/modular-saas-backend/commit/d84a3484e57cc96dccf2503aac2789fb7f2b8790))
* **perf:** thread-safe LocalQueueAdapter, configurable DB pools & read/write replica routing ([#29](https://github.com/sudaidoanh/modular-saas-backend/issues/29)) ([89f5a22](https://github.com/sudaidoanh/modular-saas-backend/commit/89f5a22d8607f0853e7a098af5ca5737b2c6756d))


### Bug Fixes

* **docs:** fix Mermaid syntax in PROJECT_OVERVIEW_VISUAL, remove angle-bracket tags & fix cross-repo GitHub URL ([#39](https://github.com/sudaidoanh/modular-saas-backend/issues/39)) ([ebc9af4](https://github.com/sudaidoanh/modular-saas-backend/commit/ebc9af459ce6a8aababc76931d29d757a3b2bf57))
* **multiworker:** serialize startup bootstrap lock, cross-process file locks & Redis queue adapter ([#32](https://github.com/sudaidoanh/modular-saas-backend/issues/32)) ([6e7af5c](https://github.com/sudaidoanh/modular-saas-backend/commit/6e7af5cfc6d6994bfff59f4a77c6bcc24c2e9508))


### Documentation

* add human-friendly mind map & system block diagrams to README and visual guide ([#37](https://github.com/sudaidoanh/modular-saas-backend/issues/37)) ([e8561ff](https://github.com/sudaidoanh/modular-saas-backend/commit/e8561ff26250ba1a6d4dcb9ddc4b240fbb227bdb))
* add performance benchmarks (4 vCPU / 8 GB RAM) and 4 ADRs ([#40](https://github.com/sudaidoanh/modular-saas-backend/issues/40)) ([7ae8823](https://github.com/sudaidoanh/modular-saas-backend/commit/7ae882380ac48d3faddd87ddbaa2226e6a95a293))
* streamline README for 30s portfolio scan & extract operations guide ([#38](https://github.com/sudaidoanh/modular-saas-backend/issues/38)) ([3bc7db4](https://github.com/sudaidoanh/modular-saas-backend/commit/3bc7db497967f01ad690188043ab0d63635631d3))

## [0.10.0](https://github.com/sudaidoanh/modular-saas-backend/compare/v0.9.0...v0.10.0) (2026-12-31)


### Features

* **db:** integrate Alembic multi-tenant migrations for control plane, company schemas & modules ([#22](https://github.com/sudaidoanh/modular-saas-backend/issues/22)) ([d6d05d9](https://github.com/sudaidoanh/modular-saas-backend/commit/d6d05d970d670233a0a29453c7d7156989c856a8))
* **kanban:** add tenant-isolated Notion Kanban board module with FORCE RLS, atomic audit & WS events ([#21](https://github.com/sudaidoanh/modular-saas-backend/issues/21)) ([7cc4e18](https://github.com/sudaidoanh/modular-saas-backend/commit/7cc4e1812669d1ae3d14c460e96a63aa9bf54333))
* **observability:** add end-to-end request_id trace logging, Alembic 0002 indexes & trace timeline API ([#28](https://github.com/sudaidoanh/modular-saas-backend/issues/28)) ([cdecc56](https://github.com/sudaidoanh/modular-saas-backend/commit/cdecc565b155913638a47aa0d9929b36555cc8e6))
* **portal:** add tenant-isolated Custom Pages CMS storage, public SSR API & sitemap indexing ([#19](https://github.com/sudaidoanh/modular-saas-backend/issues/19)) ([7445dae](https://github.com/sudaidoanh/modular-saas-backend/commit/7445dae166fef40a105ef01a8a673a082403b565))

## [0.9.0](https://github.com/sudaidoanh/modular-saas-backend/compare/v0.8.0...v0.9.0) (2026-12-30)


### Features

* Phase 4A platform-tenant isolation, db_owner migrations, modular pricing & retention ([#15](https://github.com/sudaidoanh/modular-saas-backend/issues/15)) ([18f3f29](https://github.com/sudaidoanh/modular-saas-backend/commit/18f3f29f189ca2efc0d2f438fae2ca61b3d3c618))
* Phase 4B dynamic auto-scaling outbox queue and realm-isolated WebSocket notifications ([#17](https://github.com/sudaidoanh/modular-saas-backend/issues/17)) ([fdb90b5](https://github.com/sudaidoanh/modular-saas-backend/commit/fdb90b5cdd728a7a3486d54d2c31c656e8d2b692))
* Phase 4C Trace & Maintain (JIT read-only tech), realm-isolated messaging & Support Kanban ([#18](https://github.com/sudaidoanh/modular-saas-backend/issues/18)) ([e0877e9](https://github.com/sudaidoanh/modular-saas-backend/commit/e0877e9a60d2e51dc5b3810fff93cc7e13a2a5a3))

## [0.8.0](https://github.com/sudaidoanh/modular-saas-backend/compare/v0.7.0...v0.8.0) (2026-12-30)


### Features

* add composite indexes, max-200 pagination, bilingual i18n & secure logo upload ([#13](https://github.com/sudaidoanh/modular-saas-backend/issues/13)) ([dbf7c80](https://github.com/sudaidoanh/modular-saas-backend/commit/dbf7c8096e74fe4919901dd2c0c05d1474ac81e7))

## [0.7.0](https://github.com/sudaidoanh/modular-saas-backend/compare/v0.6.0...v0.7.0) (2026-12-30)


### Features

* add version_lock OCC, Idempotency-Key guard, detail APIs & OWASP Top 10 hardening ([#11](https://github.com/sudaidoanh/modular-saas-backend/issues/11)) ([d566abd](https://github.com/sudaidoanh/modular-saas-backend/commit/d566abd73a5942ed9b5ca637244f4316c86671c3))

## [0.6.0](https://github.com/sudaidoanh/modular-saas-backend/compare/v0.5.0...v0.6.0) (2026-12-30)


### Features

* tenant-aware migrations, audit log, transactional outbox worker & Kubernetes manifests ([#8](https://github.com/sudaidoanh/modular-saas-backend/issues/8)) ([cfd35b7](https://github.com/sudaidoanh/modular-saas-backend/commit/cfd35b77236fb446c560e826bc8c13865c806698))

## [0.5.0](https://github.com/sudaidoanh/modular-saas-backend/compare/v0.4.0...v0.5.0) (2026-12-30)


### Features

* multi-branch inventory & transfers, public SEO APIs, search/pagination & OTP customer portal ([#6](https://github.com/sudaidoanh/modular-saas-backend/issues/6)) ([4a8bdb4](https://github.com/sudaidoanh/modular-saas-backend/commit/4a8bdb44639be7c0040f433b1090a3b095883207))

## [0.4.0](https://github.com/sudaidoanh/modular-saas-backend/compare/v0.3.0...v0.4.0) (2026-12-30)


### Features

* finance & ops interlocking (admin refunds, HRM payroll, P&L/balance sheet, period locks & billing dunning) ([#4](https://github.com/sudaidoanh/modular-saas-backend/issues/4)) ([f93e38b](https://github.com/sudaidoanh/modular-saas-backend/commit/f93e38b242732e94bdcaef4827f1c76833716f88))

## [0.3.0](https://github.com/sudaidoanh/modular-saas-backend/compare/v0.2.0...v0.3.0) (2026-12-30)


### Features

* branch-scoped access control, team management, platform governance & full module CRUD ([#2](https://github.com/sudaidoanh/modular-saas-backend/issues/2)) ([114d463](https://github.com/sudaidoanh/modular-saas-backend/commit/114d46359230b8d30d59ad98edb92bd5962d67aa))

## [0.2.0](https://github.com/sudaidoanh/modular-saas-backend/compare/v0.1.0...v0.2.0) (2026-12-29)


### Features

* 3-tier modular multi-tenant enterprise SaaS backend (FastAPI DDD, Schema+FORCE RLS, 1% billing, Floci) ([fc90807](https://github.com/sudaidoanh/modular-saas-backend/commit/fc90807699146ed93f71017dc036cea8449ba77c))
