from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.shared_kernel.infrastructure.security.rate_limiter import security_rate_limiter


@pytest.fixture(autouse=True)
def _reset_rate_limiter() -> Iterator[None]:
    security_rate_limiter.reset()
    yield
    security_rate_limiter.reset()


@pytest.fixture(scope="session")
def client() -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


def login_as(client: TestClient, email: str, password: str = "DemoPass123!") -> str:
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    return str(resp.json()["access_token"])
