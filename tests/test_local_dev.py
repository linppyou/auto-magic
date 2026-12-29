"""Isolated console bootstrap and access checks. No listening server or external requests."""

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.engine import make_url

from deploy import local_dev


@pytest.fixture
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path.resolve() / "local-p0"
    monkeypatch.setattr(local_dev, "LOCAL", root)
    monkeypatch.setattr(os, "environ", os.environ.copy())
    monkeypatch.setenv("AM_DATA_DIR", str(tmp_path / "other"))
    monkeypatch.setenv("AM_DATABASE_URL", f"sqlite:///{tmp_path / 'other.db'}")
    monkeypatch.setenv("AM_CLIENT_DIR", str(tmp_path / "unused"))
    return root


def test_local_setup_and_restart(sandbox: Path, capsys: pytest.CaptureFixture[str]) -> None:
    app = local_dev.create_local_app()
    settings = app.state.settings
    assert "AM_CLIENT_DIR" not in os.environ
    assert settings.data_dir == sandbox / "server"
    assert Path(make_url(settings.database_url).database) == sandbox / "server.db"
    assert not (sandbox.parent / "other").exists() and not (sandbox.parent / "other.db").exists()
    credentials_file = sandbox / "credentials.json"
    saved = json.loads(credentials_file.read_text("utf-8"))
    assert saved["member"]["password"] != saved["admin"]["password"]
    endpoint = "/api/v1/admin/workflows"
    with TestClient(app, base_url=local_dev.ORIGIN, client=(local_dev.HOST, 30000)) as api:
        login = api.post("/api/v1/auth/login", json=saved["member"])
        assert login.json()["role"] == "member"
        assert api.get(endpoint).status_code == 403
        login = api.post("/api/v1/auth/login", json=saved["admin"])
        assert login.json()["role"] == "admin"
        initial = api.get(endpoint).json()
        assert initial["current_version"] == "1.0.0" and initial["revision"] == 1
        graph = json.loads(local_dev.WORKFLOW.read_text("utf-8"))["drawflow"]
        response = api.post(
            endpoint + "/ads-onboarding/publish",
            headers={"X-CSRF-Token": login.json()["csrf_token"]},
            json={"version": "1.0.1", "graph": graph, "expected_revision": 1},
        )
        assert response.status_code == 200
    with TestClient(
        local_dev.create_local_app(), base_url=local_dev.ORIGIN, client=(local_dev.HOST, 30001)
    ) as api:
        assert api.post("/api/v1/auth/login", json=saved["admin"]).status_code == 200
        updated = api.get(endpoint).json()
        assert updated["current_version"] == "1.0.1" and updated["revision"] == 2
        assert updated["total"] == 2
        assert api.get("/credentials.json").status_code == 404
    captured = capsys.readouterr()
    assert all(user["password"] not in captured.out + captured.err for user in saved.values())


def test_only_local_origin_and_exact_host(sandbox: Path) -> None:
    app = local_dev.create_local_app()
    url = "/api/v1/auth/me"
    with TestClient(app, base_url=local_dev.ORIGIN, client=(local_dev.HOST, 30000)) as api:
        assert api.get(url, headers={"Origin": local_dev.ORIGIN}).status_code == 401
        for headers in ({"Host": "other.invalid:18791"}, {"Host": "127.0.0.1"}, {"Origin": "null"}):
            assert api.get(url, headers=headers).status_code == 403
    with TestClient(app, base_url=local_dev.ORIGIN, client=("testclient", 30001)) as api:
        assert api.get(url).status_code == 403
