from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
K8S_DIR = REPO_ROOT / "deploy" / "k8s"

EXPECTED_MANIFESTS = {
    "namespace.yaml",
    "configmap.yaml",
    "secret.example.yaml",
    "migration-job.yaml",
    "api-deployment.yaml",
    "worker-deployment.yaml",
    "monthly-billing-cronjob.yaml",
    "ingress.yaml",
    "kustomization.yaml",
}

FORBIDDEN_SECRETS = (
    "msb_admin_dev_password",
    "app_runtime_dev_password",
    "DemoPass123!",
    "dev-modular-saas-jwt-secret",
    "dev-sandbox-hmac-secret",
)


def _load_yaml_docs(filename: str) -> list[dict[str, Any]]:
    path = K8S_DIR / filename
    assert path.exists(), f"Missing Kubernetes manifest: {path}"
    docs = [doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc is not None]
    assert docs, f"Manifest {filename} contains no YAML documents"
    return docs


def _extract_pod_containers(doc: dict[str, Any]) -> list[dict[str, Any]]:
    kind = doc.get("kind")
    if kind in {"Deployment", "Job"}:
        pod_spec = doc["spec"]["template"]["spec"]
        return list(pod_spec.get("containers", []))
    if kind == "CronJob":
        pod_spec = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
        return list(pod_spec.get("containers", []))
    return []


def test_all_expected_k8s_manifests_parse_cleanly() -> None:
    assert K8S_DIR.is_dir(), f"Missing directory: {K8S_DIR}"
    yaml_files = sorted(K8S_DIR.glob("*.yaml"))
    found_names = {p.name for p in yaml_files}
    assert EXPECTED_MANIFESTS.issubset(found_names), (
        f"Missing manifests: {sorted(EXPECTED_MANIFESTS - found_names)}"
    )

    for path in yaml_files:
        docs = [
            doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc is not None
        ]
        assert docs, f"{path.name} parsed to empty document list"
        for doc in docs:
            assert isinstance(doc, dict), f"{path.name} contains non-mapping YAML document"
            assert "apiVersion" in doc and "kind" in doc, f"{path.name} missing apiVersion/kind"


def test_all_workloads_enforce_non_root_security_and_resource_bounds() -> None:
    workload_containers_checked = 0
    for path in sorted(K8S_DIR.glob("*.yaml")):
        for doc in _load_yaml_docs(path.name):
            for container in _extract_pod_containers(doc):
                workload_containers_checked += 1
                sec = container.get("securityContext", {})
                assert sec.get("runAsNonRoot") is True, (
                    f"{path.name}:{container['name']} must set runAsNonRoot: true"
                )
                assert sec.get("runAsUser") == 10001, (
                    f"{path.name}:{container['name']} must set runAsUser: 10001"
                )
                assert sec.get("allowPrivilegeEscalation") is False, (
                    f"{path.name}:{container['name']} must set allowPrivilegeEscalation: false"
                )
                dropped = sec.get("capabilities", {}).get("drop", [])
                assert "ALL" in dropped, (
                    f"{path.name}:{container['name']} must drop ALL Linux capabilities"
                )

                resources = container.get("resources", {})
                requests = resources.get("requests", {})
                limits = resources.get("limits", {})
                assert requests.get("cpu") and requests.get("memory"), (
                    f"{path.name}:{container['name']} must specify CPU/memory requests"
                )
                assert limits.get("cpu") and limits.get("memory"), (
                    f"{path.name}:{container['name']} must specify CPU/memory limits"
                )

    assert workload_containers_checked >= 4


def test_api_deployment_and_service_configuration() -> None:
    docs = _load_yaml_docs("api-deployment.yaml")
    deployments = [d for d in docs if d.get("kind") == "Deployment"]
    services = [d for d in docs if d.get("kind") == "Service"]
    assert len(deployments) == 1
    assert len(services) == 1

    dep = deployments[0]
    assert dep["apiVersion"] == "apps/v1"
    assert dep["metadata"]["name"] == "msb-api"
    assert dep["spec"]["replicas"] >= 2

    container = dep["spec"]["template"]["spec"]["containers"][0]
    assert container["image"] == "ghcr.io/sudaidoanh/modular-saas-backend:latest"
    assert container["livenessProbe"]["httpGet"]["path"] == "/api/health/live"
    assert container["readinessProbe"]["httpGet"]["path"] == "/api/health/ready"
    assert container["securityContext"]["runAsNonRoot"] is True
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    assert container["resources"]["limits"]["cpu"]
    assert container["resources"]["limits"]["memory"]

    svc = services[0]
    assert svc["apiVersion"] == "v1"
    assert svc["metadata"]["name"] == "msb-api"
    ports = svc["spec"]["ports"]
    assert any(p.get("port") == 8000 for p in ports)


def test_monthly_billing_cronjob_configuration() -> None:
    docs = _load_yaml_docs("monthly-billing-cronjob.yaml")
    assert len(docs) == 1
    cron = docs[0]
    assert cron["apiVersion"] == "batch/v1"
    assert cron["kind"] == "CronJob"
    assert cron["spec"]["schedule"] == "0 0 1 * *"
    assert cron["spec"]["concurrencyPolicy"] == "Forbid"

    pod_spec = cron["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    assert pod_spec["restartPolicy"] == "OnFailure"
    container = pod_spec["containers"][0]
    cmd_parts = list(container.get("command", [])) + list(container.get("args", []))
    assert "app.platform.billing.application.monthly_close_cli" in cmd_parts


def test_migration_job_and_worker_deployment() -> None:
    mig_docs = _load_yaml_docs("migration-job.yaml")
    assert len(mig_docs) == 1
    job = mig_docs[0]
    assert job["apiVersion"] == "batch/v1"
    assert job["kind"] == "Job"
    pod_spec = job["spec"]["template"]["spec"]
    assert pod_spec["restartPolicy"] == "OnFailure"
    mig_container = pod_spec["containers"][0]
    mig_cmd = list(mig_container.get("command", [])) + list(mig_container.get("args", []))
    assert "app.shared_kernel.infrastructure.db.migration_cli" in mig_cmd

    worker_docs = _load_yaml_docs("worker-deployment.yaml")
    assert len(worker_docs) == 1
    worker = worker_docs[0]
    assert worker["apiVersion"] == "apps/v1"
    assert worker["kind"] == "Deployment"
    worker_container = worker["spec"]["template"]["spec"]["containers"][0]
    worker_cmd_str = " ".join(
        str(part)
        for part in (
            list(worker_container.get("command", [])) + list(worker_container.get("args", []))
        )
    )
    assert "app.organization.audit.application.outbox_worker_cli" in worker_cmd_str


def test_configmap_and_ingress_and_kustomization() -> None:
    ns_docs = _load_yaml_docs("namespace.yaml")
    assert ns_docs[0]["kind"] == "Namespace"
    assert ns_docs[0]["metadata"]["name"] == "modular-saas"

    cm_docs = _load_yaml_docs("configmap.yaml")
    assert cm_docs[0]["kind"] == "ConfigMap"
    data = cm_docs[0]["data"]
    assert data["ALLOW_SANDBOX_OTP_HINT"] == "false"
    assert data["CLOUD_PROVIDER"] == "aws_floci"
    assert data["SMTP_HOST"]
    assert data["SMTP_PORT"]
    assert data["MAILPIT_UI_URL"]

    ing_docs = _load_yaml_docs("ingress.yaml")
    ing = ing_docs[0]
    assert ing["apiVersion"] == "networking.k8s.io/v1"
    assert ing["kind"] == "Ingress"
    hosts = {rule["host"] for rule in ing["spec"]["rules"]}
    assert {"api.saas.example.com", "*.saas.example.com"}.issubset(hosts)
    assert ing["spec"]["tls"], "Ingress must configure TLS"
    for rule in ing["spec"]["rules"]:
        paths = rule["http"]["paths"]
        assert any(
            p["path"] == "/api"
            and p["backend"]["service"]["name"] == "msb-api"
            and p["backend"]["service"]["port"]["number"] == 8000
            for p in paths
        )

    kust_docs = _load_yaml_docs("kustomization.yaml")
    resources = set(kust_docs[0]["resources"])
    expected_core = {
        "namespace.yaml",
        "configmap.yaml",
        "migration-job.yaml",
        "api-deployment.yaml",
        "worker-deployment.yaml",
        "monthly-billing-cronjob.yaml",
        "ingress.yaml",
    }
    assert expected_core.issubset(resources)
    assert "secret.example.yaml" not in resources


def test_no_manifest_contains_dev_or_real_secrets() -> None:
    for path in sorted(K8S_DIR.glob("*.yaml")):
        raw = path.read_text(encoding="utf-8")
        for forbidden in FORBIDDEN_SECRETS:
            assert forbidden not in raw, f"{path.name} must not contain secret string {forbidden!r}"

    secret_docs = _load_yaml_docs("secret.example.yaml")
    assert secret_docs[0]["kind"] == "Secret"
    string_data = secret_docs[0].get("stringData", {})
    assert string_data, "secret.example.yaml must define placeholder stringData keys"
    for key, val in string_data.items():
        assert "REPLACE_ME_" in str(val), (
            f"secret.example.yaml key {key} must use a REPLACE_ME_* placeholder"
        )
