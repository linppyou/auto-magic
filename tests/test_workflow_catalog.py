from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_server import device_login, heartbeat, login
from test_server import system as system

from contracts.ads_catalog import NODE_LABELS, WORKFLOW_ID, graph_digest, normalize_graph
from server.models import Audit, WorkflowVersion

PUBLIC = "/api/v1/workflows"
MANAGE = "/api/v1/admin/workflows"
PUBLISH = f"{MANAGE}/{WORKFLOW_ID}/publish"


def export(interval=15):
    nodes = [{"id": str(i), "label": label, "data": {}} for i, label in enumerate(NODE_LABELS)]
    nodes[0]["data"]["type"] = "manual"
    nodes[3]["data"]["description"] = "private draft"
    nodes[-1]["data"]["intervalSeconds"] = interval
    edges = [
        {
            "source": str(i),
            "target": str(i + 1),
            "sourceHandle": f"{i}-output-1",
            "targetHandle": f"{i + 1}-input-1",
        }
        for i in range(len(nodes) - 1)
    ]
    return {"drawflow": {"nodes": nodes[::-1], "edges": edges[::-1]}, "globalData": "private draft"}


def test_catalog_requires_manual_ordered_graph():
    graph = normalize_graph(export())
    assert normalize_graph(graph) == graph
    assert tuple(node["label"] for node in graph["nodes"]) == NODE_LABELS
    assert "private draft" not in str(graph)
    for interval in (False, "15", 9, 61):
        with pytest.raises(ValueError):
            normalize_graph(export(interval))
    graph["nodes"][0]["data"]["type"] = "schedule"
    with pytest.raises(ValueError):
        normalize_graph(graph)
    for key, value in (("sourceHandle", "0-output-2"), ("target", "3")):
        graph = normalize_graph(export())
        graph["edges"][0][key] = value
        with pytest.raises(ValueError):
            normalize_graph(graph)


def test_catalog_publication_activation_and_pinned_download(system):
    http, engine, *_ = system
    device = device_login(system, platform="macos", arch="arm64")
    headers = device[1]
    path = PUBLIC + "/catalog"
    v1 = {"version": "1.0.0", "expected_revision": 0, "graph": export()}
    assert http.get(path).status_code == 401
    assert http.get(path, headers=headers).json() == {
        "username": "alice",
        "role": "member",
        "revision": 0,
        "items": [],
    }
    login(http, "alice")
    assert http.get(MANAGE).status_code == 403
    assert http.post(PUBLISH, json=v1).status_code == 403
    login(http)
    assert http.post(PUBLISH, headers={"X-CSRF-Token": "invalid"}, json=v1).status_code == 403
    assert http.get(path).status_code == 401
    unsafe = export()
    unsafe["drawflow"]["nodes"][2]["label"] = "javascript-code"
    assert http.post(PUBLISH, json={**v1, "graph": unsafe}).status_code == 422
    assert http.post(PUBLISH, json={**v1, "version": "../2"}).status_code == 422

    with ThreadPoolExecutor(max_workers=2) as pool:
        first, retry = pool.map(lambda _: http.post(PUBLISH, json=v1), range(2))
    assert first.status_code == retry.status_code == 200
    assert first.json() == retry.json()
    assert first.json()["revision"] == 1
    assert http.post(PUBLISH, json={**v1, "graph": export(25)}).status_code == 409
    v2 = {"version": "1.0.1", "expected_revision": 1, "graph": export(25)}
    assert http.post(PUBLISH, json={**v2, "expected_revision": 0}).status_code == 409
    assert http.get(MANAGE).json()["total"] == 1
    assert http.post(PUBLISH, json=v2).json()["revision"] == 2
    assert http.post(PUBLISH, json=v1).status_code == 409
    assert heartbeat(http, device, platform="macos", arch="arm64").json()["workflow_revision"] == 2
    assert http.get(path, headers=headers).json()["items"][0]["version"] == "1.0.1"

    restore = f"{MANAGE}/{WORKFLOW_ID}/1.0.0/activate"
    assert http.post(restore, json={"expected_revision": 1}).status_code == 409
    assert http.post(restore, json={"expected_revision": 2}).json()["revision"] == 3
    assert http.post(restore, json={"expected_revision": 2}).json()["revision"] == 3
    late = device_login(system, "admin")[1]
    current = http.get(path, headers=late).json()
    assert current["revision"] == 3 and current["role"] == "admin"
    assert current["items"][0]["version"] == "1.0.0"
    pinned = http.get(f"{PUBLIC}/{WORKFLOW_ID}/1.0.1", headers=headers).json()
    assert pinned["graph"] == normalize_graph(export(25))
    assert pinned["digest"] == graph_digest(pinned["graph"])
    assert "private draft" not in str(pinned)
    assert http.get(f"{PUBLIC}/{WORKFLOW_ID}/1.0.2", headers=headers).status_code == 404
    with Session(engine) as db:
        rows = db.scalars(select(WorkflowVersion)).all()
        assert len(rows) == 2 and all("private draft" not in str(row.graph) for row in rows)
        audit = db.scalars(select(Audit).where(Audit.resource == WORKFLOW_ID).order_by(Audit.id)).all()
        assert [event.changes["revision"] for event in audit] == [1, 2, 3]
