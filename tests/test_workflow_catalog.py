from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_server import device_login, heartbeat, login
from test_server import system as system

from client import ads_catalog, storage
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


def edited_export():
    nodes = [
        {"id": "start", "label": "trigger", "data": {"type": "manual"}},
        {
            "id": "custom-website",
            "label": "ads-action",
            "data": {
                "control": "business.website",
                "label": " Website address ",
                "value": "private draft",
            },
        },
        {"id": "custom-next", "label": "ads-action", "data": {"control": "business.next"}},
        {
            "id": "business",
            "label": "ads-business",
            "data": {"actions": {"goal.account": "Account only", "review.next": " "}},
        },
    ]
    edges = [
        {
            "source": source,
            "target": target,
            "sourceHandle": f"{source}-output-1",
            "targetHandle": f"{target}-input-1",
        }
        for source, target in ((prev["id"], node["id"]) for prev, node in zip(nodes, nodes[1:]))
    ]
    return {"drawflow": {"schemaVersion": 2, "nodes": nodes[::-1], "edges": edges[::-1]}}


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


def test_editable_graph_uses_connections_and_only_public_action_settings():
    graph = normalize_graph(edited_export())
    assert graph["schemaVersion"] == 2 and normalize_graph(graph) == graph
    assert [node["id"] for node in graph["nodes"]] == [
        "start",
        "custom-website",
        "custom-next",
        "business",
    ]
    assert graph["nodes"][1]["data"] == {"control": "business.website", "label": "Website address"}
    assert graph["nodes"][2]["data"] == {"control": "business.next", "label": ""}
    assert graph["nodes"][3]["data"] == {"actions": {"goal.account": "Account only"}}
    assert "private draft" not in str(graph)

    invalid = edited_export()
    invalid["drawflow"]["edges"][0].update(source="start", sourceHandle="start-output-1")
    with pytest.raises(ValueError, match="分支"):
        normalize_graph(invalid)

    loop = edited_export()
    loop["drawflow"]["edges"][1].update(source="business", sourceHandle="business-output-1")
    with pytest.raises(ValueError, match="单一路径"):
        normalize_graph(loop)


@pytest.mark.parametrize("bad_label", ["<Next>", "Line\nBreak", "Next\u200d", "字" * 101])
def test_editable_graph_rejects_unsafe_labels_and_guarded_standalone_actions(bad_label):
    graph = normalize_graph(edited_export())
    graph["nodes"][1]["data"]["label"] = bad_label
    with pytest.raises(ValueError, match="控件名称"):
        normalize_graph(graph)
    graph["nodes"][1]["data"] = {"control": "billing.submit"}
    with pytest.raises(ValueError, match="独立动作"):
        normalize_graph(graph)
    graph = normalize_graph(edited_export())
    graph["nodes"][-1]["data"] = {"actions": {"settings.continue": "Continue"}}
    with pytest.raises(ValueError, match="所属"):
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


def test_editable_publication_keeps_last_activated_legacy_default(system):
    http, *_ = system
    headers = device_login(system)[1]
    login(http)
    for revision, version in enumerate(("1.0.0", "1.0.1")):
        response = http.post(
            PUBLISH, json={"version": version, "expected_revision": revision, "graph": export()}
        )
        assert response.status_code == 200
    reactivated = http.post(f"{MANAGE}/{WORKFLOW_ID}/1.0.0/activate", json={"expected_revision": 2})
    assert reactivated.status_code == 200

    draft = {"version": "2.0.0", "expected_revision": 3, "graph": edited_export()}
    response = http.post(PUBLISH, json=draft)
    assert response.status_code == 200
    assert response.json()["revision"] == 4
    assert http.get(MANAGE).json()["current_version"] == "2.0.0"

    legacy = http.get(f"{PUBLIC}/catalog", headers=headers).json()
    editable = http.get(f"{PUBLIC}/catalog", headers=headers, params={"schema_version": 2}).json()
    assert legacy["revision"] == editable["revision"] == 4
    assert legacy["items"][0]["version"] == "1.0.0"
    assert editable["items"][0]["version"] == "2.0.0"
    result = http.get(f"{PUBLIC}/{WORKFLOW_ID}/2.0.0", headers=headers).json()
    assert result["graph"] == normalize_graph(draft["graph"])
    assert result["digest"] == editable["items"][0]["digest"] == graph_digest(result["graph"])
    old = http.get(f"{PUBLIC}/{WORKFLOW_ID}/1.0.1", headers=headers).json()
    assert old["graph"] == normalize_graph(export())


def test_first_sync_rechecks_schema_capability_at_cached_revision(tmp_path, monkeypatch):
    storage.initialize(tmp_path)
    profile = replace(storage.profile(tmp_path), member="tester", token_ref="fake-ref")
    storage.save_profile(tmp_path, profile)
    with storage.writing(tmp_path) as db:
        db.execute("INSERT INTO ads_catalog VALUES(?,?,?,?)", (profile.device_id, 4, "1.0.0", "member"))

    graph = normalize_graph(edited_export())
    item = {"workflow_id": WORKFLOW_ID, "version": "2.0.0", "digest": graph_digest(graph)}
    calls = []

    def get(request_profile, path):
        assert request_profile == profile
        calls.append(path)
        if path == "catalog":
            return {"username": "tester", "role": "member", "revision": 4, "items": [item]}
        return {**item, "graph": graph}

    monkeypatch.setattr(ads_catalog, "_get", get)
    assert ads_catalog.sync(tmp_path, revision=4)["items"] == [item]
    assert ads_catalog.cached(tmp_path)["items"] == [item]
    assert ads_catalog.sync(tmp_path, revision=4) == {}
    assert calls == ["catalog", f"{WORKFLOW_ID}/2.0.0"]
