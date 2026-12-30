"""Exercise the HTTP contract, Alembic migration and real signed packages."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from uuid import uuid4
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from contracts.release import artifact_name
from deploy.release import initialize, sign
from server import cli
from server.auth import COOKIE, digest, passwords
from server.db import Settings, migrate
from server.main import create_app
from server.models import Audit, Device, Member, UpdateEvent

API = "/api/v1"
LOGIN = API + "/auth/login"
DEVICE_LOGIN = API + "/ingest/login"
DEVICE_LOGOUT = API + "/ingest/logout"
USERS = API + "/admin/users"
HEARTBEAT = API + "/ingest/heartbeat"
EVENT = API + "/ingest/update-events"
DEVICES = API + "/dashboard/devices"
RELEASES = API + "/admin/releases"
CHECK = API + "/updates/check"
PACKAGES = API + "/updates/packages/"
PASSWORD = "test-only-password"
INFO = {"platform": "windows", "arch": "x64", "app_version": "1.0.0", "updater_version": "1.0.0"}


@pytest.fixture()
def system(tmp_path, database):
    keys = tmp_path / "keys"
    initialize(keys)
    settings = Settings(database, tmp_path, keys / "root.json")
    now = [datetime.now(UTC)]
    app = create_app(settings, clock=lambda: now[0])
    engine = app.state.engine
    migrate(engine)
    with Session(engine) as db:
        password_hash = passwords.hash(PASSWORD)
        for name in ("admin", "alice", "bob"):
            db.add(
                Member(
                    username=name,
                    role="admin" if name == "admin" else "member",
                    password_hash=password_hash,
                )
            )
        db.commit()
    with TestClient(app) as http:
        yield http, engine, now, keys


def login(http, name="admin"):
    reply = http.post(LOGIN, json={"username": name, "password": PASSWORD})
    assert reply.status_code == 200, reply.text
    http.headers["X-CSRF-Token"] = reply.json()["csrf_token"]
    return reply.json()


def login_data(member="alice", **overrides):
    return {
        **INFO,
        "username": member,
        "password": PASSWORD,
        "alias": "电脑 " + member,
        "device_id": str(uuid4()),
        **overrides,
    }


def device_login(system, member="alice", **overrides):
    http = system[0]
    data = login_data(member, **overrides)
    reply = http.post(DEVICE_LOGIN, json=data)
    assert reply.status_code == 200, reply.text
    assert set(reply.json()) == {"device_id", "token", "member"}
    assert reply.json()["member"] == member
    return data["device_id"], {"Authorization": "Bearer " + reply.json()["token"]}


def heartbeat(http, device, **overrides):
    device_id, headers = device
    return http.post(
        HEARTBEAT,
        headers=headers,
        json={
            **INFO,
            "last_policy_revision": 0,
            "device_id": device_id,
            **overrides,
        },
    )


def package_files(keys, version="1.1.0", revision=1, minimum="1.0.0"):
    package = keys.parent / artifact_name(version)
    with ZipFile(package, "w") as archive:
        archive.writestr("AutoMagicApp.exe", b"unit test " + version.encode())
    metadata = sign(keys, package, version, revision, minimum)
    return {"package": (package.name, package.read_bytes()), "metadata": ("metadata.json", metadata)}


def upload(http, files):
    return http.post(RELEASES, files=files, data={"changelog": "  更新测试  "})


def draft(http, files):
    response = upload(http, files)
    assert response.status_code == 200, response.text
    release = response.json()
    assert release["changelog"] == "更新测试" and release["status"] == "DRAFT"
    return RELEASES + "/" + release["id"]


def publish(http, url, key=None, preview=None):
    if preview is None:
        preview = http.post(url + "/preview").json()["preview_revision"]
    return http.post(
        url + "/publish",
        json={"preview_revision": preview},
        headers={"Idempotency-Key": key or str(uuid4())},
    )


def test_cli_and_migration(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AM_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("AM_DATABASE_URL", raising=False)
    monkeypatch.setenv("AM_PASSWORD", PASSWORD)
    cli.main(["migrate"])
    cli.main(["migrate"])
    cli.main(["create-user", "admin", "--role", "admin"])
    assert PASSWORD not in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["pair-code", "admin"])
    with TestClient(create_app()) as http:
        login(http)
        data = login_data("admin")
        result = http.post(DEVICE_LOGIN, json=data).json()
        device = data["device_id"], {"Authorization": "Bearer " + result["token"]}
        assert heartbeat(http, device).is_success
        cli.main(["revoke-device", data["device_id"]])
        assert heartbeat(http, device).status_code == 401
        assert http.get(CHECK, headers=device[1]).status_code == 401
        assert http.post(DEVICE_LOGIN, json=data).status_code == 403


def test_identity_scope_and_heartbeat_boundaries(system):
    http, _, now, _ = system
    assert http.get(DEVICES).status_code == 401
    a = device_login(system)
    b = device_login(system, "bob")
    token = a[1]["Authorization"].split(" ")[1]
    assert heartbeat(http, a, device_id=b[0]).status_code == 403
    assert http.get(RELEASES, headers=a[1]).status_code == 401
    # Invalid multipart input must never be parsed for an unauthenticated caller.
    assert (
        http.post(
            RELEASES, headers={**a[1], "Content-Type": "multipart/form-data"}, content=b"invalid"
        ).status_code
        == 401
    )
    assert http.get(DEVICES, headers=a[1]).status_code == 401
    assert http.post(LOGIN, json={"username": "alice", "password": token}).status_code == 401
    member = login(http, "alice")
    assert http.get(API + "/auth/me").json() == member
    assert http.get(RELEASES).status_code == 403
    assert http.get(DEVICES, params={"q": "bob"}).json()["total"] == 0
    assert http.get(DEVICES).json()["total"] == 1
    item = http.get(DEVICES).json()["items"][0]
    assert item["status"] == "NEVER" and item["app_version"] is None and item["last_seen_at"] is None
    assert set(item) == {
        "device_id",
        "alias",
        "member",
        "platform",
        "arch",
        "status",
        "activity",
        "runtime",
        "last_seen_at",
        "app_version",
        "updater_version",
        "target_version",
        "stage",
        "error_code",
    }
    assert heartbeat(http, a, app_version="1.0").status_code == 422
    assert heartbeat(http, a, secret=token).status_code == 422
    assert heartbeat(http, a).is_success
    now[0] += timedelta(seconds=45)
    assert http.get(DEVICES, params={"status": "ONLINE"}).json()["total"] == 1
    now[0] += timedelta(microseconds=1)
    item = http.get(DEVICES, params={"status": "OFFLINE", "version": "1.0.0"}).json()["items"][0]
    assert item["app_version"] == "1.0.0" and item["device_id"] == a[0]
    assert heartbeat(http, a, app_version="1.2.0").is_success
    login(http)
    assert http.get(DEVICES, params={"status": "ONLINE"}).json()["total"] == 1
    page = http.get(DEVICES, params={"page": 2, "page_size": 1}).json()
    assert page["total"] == 2 and page["items"][0]["member"] == "bob"
    assert http.get(DEVICES, params={"page_size": 101}).status_code == 422
    assert http.post(API + "/auth/logout", headers={"X-CSRF-Token": "bad"}).status_code == 403
    assert http.post(API + "/auth/logout").status_code == 204
    assert http.get(API + "/auth/me").status_code == 401


def test_member_management_requires_admin_and_csrf(system):
    http, engine, _, _ = system
    payload = {"username": "新增成员", "password": PASSWORD}
    assert http.post(USERS, json=payload).status_code == 401
    assert http.get(USERS).status_code == 401
    login(http, "alice")
    assert http.get(USERS).status_code == 403
    assert http.post(USERS, json=payload).status_code == 403
    login(http)
    assert http.post(USERS, json=payload, headers={"X-CSRF-Token": "bad"}).status_code == 403
    for invalid in (
        {"role": "admin"},
        {"enabled": True},
        {"username": " user"},
        {"username": "a" * 65},
        {"password": ""},
        {"password": None},
    ):
        result = http.post(USERS, json={**payload, **invalid})
        assert result.status_code == 422 and PASSWORD not in result.text
    member = {"username": "新增成员", "role": "member", "enabled": True}
    assert http.post(USERS, json=payload).json() == member
    assert http.post(USERS, json=payload).status_code == 409
    result = http.get(USERS).json()
    assert result["total"] == 4 and member in result["items"]
    assert all(set(item) == set(member) for item in result["items"])
    page = http.get(USERS, params={"page": 2, "page_size": 2}).json()
    assert page == {"items": result["items"][2:], "page": 2, "page_size": 2, "total": 4}
    with Session(engine) as db:
        record = db.get(Member, member["username"])
        assert record.password_hash != PASSWORD and passwords.verify(record.password_hash, PASSWORD)
        audit = db.scalars(select(Audit).where(Audit.action == "create_user")).one()
        assert audit.actor == "admin" and audit.resource == member["username"]
        assert audit.changes == {"role": "member"}
    login(http, member["username"])
    assert http.get(USERS).status_code == 403
    assert heartbeat(http, device_login(system, member["username"])).is_success


@pytest.mark.parametrize("method, body", [("PATCH", {"enabled": False}), ("DELETE", None)])
def test_member_edits_require_admin_and_csrf(system, method, body):
    http, *_ = system
    target = {"username": "alice"}
    assert http.request(method, USERS, params=target, json=body).status_code == 401
    login(http, "alice")
    assert http.request(method, USERS, params=target, json=body).status_code == 403
    login(http)
    assert (
        http.request(
            method, USERS, params=target, json=body, headers={"X-CSRF-Token": "bad"}
        ).status_code
        == 403
    )
    assert http.request(method, USERS, params={"username": "missing"}, json=body).status_code == 404
    assert http.request(method, USERS, params={"username": "admin"}, json=body).status_code == 409


def test_member_edits_revoke_sessions_without_restoring_old_credentials(system):
    http, engine, *_ = system
    target = {"username": "alice"}
    login(http, "alice")
    first_session = {"Cookie": f"{COOKIE}={http.cookies.get(COOKIE)}"}
    device = device_login(system)
    assert heartbeat(http, device).is_success
    login(http)

    edited = http.patch(USERS, params=target, json={"enabled": False})
    assert edited.json() == {**target, "enabled": False, "role": "member"}
    assert http.get(API + "/auth/me", headers=first_session).status_code == 401
    assert heartbeat(http, device).status_code == 401
    assert http.post(LOGIN, json={**target, "password": PASSWORD}).status_code == 401
    assert http.post(DEVICE_LOGIN, json=login_data()).status_code == 401
    [offline] = http.get(DEVICES, params={"status": "OFFLINE"}).json()["items"]
    assert offline["device_id"] == device[0] and offline["member"] is None and offline["last_seen_at"]

    edited = http.patch(USERS, params=target, json={"enabled": True})
    assert edited.json() == {**target, "enabled": True, "role": "member"}
    assert http.get(API + "/auth/me", headers=first_session).status_code == 401
    assert heartbeat(http, device).status_code == 401
    login(http, "alice")
    second_session = {"Cookie": f"{COOKIE}={http.cookies.get(COOKIE)}"}
    second_device = device_login(system, device_id=device[0])
    login(http)

    for invalid in ({"role": "admin"}, {"username": "new-name"}, {"password": ""}):
        assert http.patch(USERS, params=target, json=invalid).status_code == 422
    replacement = " another test password "
    edited = http.patch(USERS, params=target, json={"password": replacement})
    assert edited.json() == {**target, "enabled": True, "role": "member"}
    assert http.get(API + "/auth/me", headers=second_session).status_code == 401
    assert heartbeat(http, second_device).status_code == 401
    assert http.post(LOGIN, json={**target, "password": PASSWORD}).status_code == 401
    assert http.post(DEVICE_LOGIN, json=login_data(device_id=device[0])).status_code == 401
    assert http.post(LOGIN, json={**target, "password": replacement}).is_success
    assert heartbeat(http, device_login(system, device_id=device[0], password=replacement)).is_success
    with Session(engine) as db:
        audits = db.scalars(select(Audit).where(Audit.action == "update_user").order_by(Audit.id)).all()
        assert [(audit.actor, audit.resource, audit.changes) for audit in audits] == [
            ("admin", "alice", {"enabled": False}),
            ("admin", "alice", {"enabled": True}),
            ("admin", "alice", {"password_changed": True}),
        ]


def test_admin_password_reset_keeps_current_web_session(system):
    http, *_ = system
    login(http)
    other_session = {"Cookie": f"{COOKIE}={http.cookies.get(COOKIE)}"}
    current = login(http)
    reply = http.patch(USERS, params={"username": "admin"}, json={"password": "new test password"})
    assert reply.is_success
    assert http.get(API + "/auth/me").json() == current
    assert http.get(API + "/auth/me", headers=other_session).status_code == 401


@pytest.mark.parametrize("endpoint", [LOGIN, DEVICE_LOGIN])
def test_password_reset_rejects_sign_in_already_using_old_password(system, monkeypatch, endpoint):
    http, *_ = system
    login(http)
    verified, resume = Event(), Event()
    original_verify = type(passwords).verify

    def slow_verify(hasher, password_hash, password):
        result = original_verify(hasher, password_hash, password)
        verified.set()
        assert resume.wait(timeout=5)
        return result

    monkeypatch.setattr(type(passwords), "verify", slow_verify)
    payload = {"username": "alice", "password": PASSWORD} if endpoint == LOGIN else login_data()
    with ThreadPoolExecutor(1) as pool:
        attempt = pool.submit(http.post, endpoint, json=payload)
        try:
            assert verified.wait(timeout=5)
            reply = http.patch(
                USERS, params={"username": "alice"}, json={"password": "new test password"}
            )
            assert reply.is_success
        finally:
            resume.set()
        assert attempt.result(timeout=5).status_code == 401


def test_existing_accounts_and_legacy_tokens_remain_valid(system):
    http, engine, _, _ = system
    assert "/api/v1/ingest/pair" not in http.app.openapi()["paths"]
    device_id = str(uuid4())
    old = device_id, {"Authorization": "Bearer legacy-device-token"}
    with Session(engine) as db:
        db.get(Member, "admin").password_hash = passwords.hash("short")
        db.add(
            Device(
                device_id=device_id,
                member="admin",
                alias="legacy",
                platform="windows",
                arch="x64",
                token_digest=digest("legacy-device-token"),
                registered_version="1.0.0",
                updater_version="1.0.0",
            )
        )
        db.commit()
    assert heartbeat(http, old).is_success
    assert http.post(LOGIN, json={"username": "admin", "password": "short"}).is_success
    replacement = device_login(system, "admin", password="short", device_id=device_id)
    assert heartbeat(http, old).status_code == 401
    assert heartbeat(http, replacement).is_success
    assert http.get(DEVICES).json()["total"] == 1


def test_login_logout_preserves_identity_and_revokes_exact_token(system):
    http, engine, _, _ = system
    data = login_data()
    for invalid in ({"username": "unknown"}, {"password": "wrong"}):
        assert http.post(DEVICE_LOGIN, json={**data, **invalid}).status_code == 401
    assert http.post(DEVICE_LOGIN, json={**data, "role": "admin"}).status_code == 422
    first = device_login(system, device_id=data["device_id"])
    assert heartbeat(http, first, app_version="1.0.1").is_success
    assert http.get(API + "/auth/me").status_code == 401
    assert http.post(DEVICE_LOGIN, json={**data, "username": "bob"}).status_code == 409
    assert http.post(DEVICE_LOGIN, json={**data, "password": "wrong"}).status_code == 401
    assert http.get(CHECK, headers=first[1]).is_success
    second = device_login(system, device_id=data["device_id"], alias="新别名")
    assert second[1] != first[1]
    assert http.post(DEVICE_LOGOUT, headers=first[1]).status_code == 401
    assert heartbeat(http, first).status_code == 401
    assert http.post(DEVICE_LOGOUT, headers=second[1]).status_code == 204
    assert http.get(CHECK, headers=second[1]).status_code == 401
    assert http.post(DEVICE_LOGOUT, headers=second[1]).status_code == 401
    assert http.post(DEVICE_LOGIN, json={**data, "username": "bob"}).status_code == 409
    renewed = device_login(system, device_id=data["device_id"], alias="新别名")
    login(http)
    page = http.get(DEVICES).json()
    assert page["total"] == 1 and page["items"][0]["alias"] == "新别名"
    assert page["items"][0]["app_version"] == "1.0.1" and page["items"][0]["last_seen_at"]
    assert heartbeat(http, renewed).is_success
    with Session(engine) as db:
        db.get(Member, "alice").enabled = False
        db.commit()
    assert http.post(DEVICE_LOGIN, json=data).status_code == 401
    assert heartbeat(http, renewed).status_code == 401
    assert http.post(LOGIN, json={"username": "alice", "password": PASSWORD}).status_code == 401


def test_concurrent_logins_cannot_claim_another_members_device(system):
    http = system[0]
    first = login_data()
    second = {**first, "username": "bob"}
    with ThreadPoolExecutor(2) as pool:
        outcomes = list(pool.map(lambda data: http.post(DEVICE_LOGIN, json=data), (first, second)))
    assert sorted(item.status_code for item in outcomes) == [200, 409]
    winner = next(item.json() for item in outcomes if item.is_success)
    assert http.get(CHECK, headers={"Authorization": "Bearer " + winner["token"]}).is_success


def test_signed_publication_access_and_replay(system):
    http, engine, _, keys = system
    a = device_login(system)
    b = device_login(system, "bob", updater_version="0.9.0")
    assert heartbeat(http, a).is_success
    files = package_files(keys, "1.9.0")
    path = PACKAGES + files["package"][0]
    login(http, "bob")
    assert upload(http, files).status_code == 403
    login(http)
    assert (
        http.post(
            RELEASES, headers={"X-CSRF-Token": "bad"}, files=files, data={"changelog": "update"}
        ).status_code
        == 403
    )
    assert upload(http, {**files, "metadata": ("bad.json", b"{}")}).status_code == 422
    assert upload(http, {**files, "package": ("bad.zip", b"invalid")}).status_code == 422
    url = draft(http, files)
    assert upload(http, files).status_code == 409
    assert http.get(path, headers=a[1]).status_code == 404
    assert http.get(CHECK, headers=a[1]).json()["metadata"] is None
    result = http.post(url + "/preview").json()
    assert result["total"] == 1 and result["incompatible"] == 1 and result["offline"] == 0
    assert http.patch(url, json={"changelog": "改了说明"}).is_success
    assert publish(http, url, preview=result["preview_revision"]).status_code == 409
    device_login(system)
    preview = http.post(url + "/preview").json()
    assert preview["total"] == 2 and preview["offline"] == 1
    key = str(uuid4())
    with ThreadPoolExecutor(2) as pool:
        responses = list(
            pool.map(lambda _: publish(http, url, key, preview["preview_revision"]), range(2))
        )
    assert all(r.status_code == 200 for r in responses), [r.text for r in responses]
    assert responses[0].json() == responses[1].json() == http.get(url).json()
    assert http.get(url).json()["published_by"] == "admin"
    assert http.get(RELEASES).json()["items"] == [http.get(url).json()]
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(Audit).where(Audit.action == "publish")) == 1
    assert http.patch(url, json={"changelog": "禁止修改"}).status_code == 409
    assert http.get(CHECK, headers=b[1]).json()["metadata"] is None
    assert http.get(path, headers=b[1]).status_code == 404
    assert http.get(path).status_code == 401
    assert http.get(path, headers=a[1]).content == files["package"][1]
    assert http.get(CHECK, headers=a[1]).json()["metadata"] == json.loads(files["metadata"][1])
    late = device_login(system, "bob")
    assert http.get(CHECK, headers=late[1]).json()["changelog"] == "改了说明"
    assert http.get(url + "/devices").json()["total"] == 3
    older = draft(http, package_files(keys, "1.8.0", 2))
    assert http.post(older + "/preview").status_code == 409
    next_url = draft(http, package_files(keys, "1.10.0", 3))
    assert publish(http, next_url, key=key).status_code == 409
    assert publish(http, next_url).json()["status"] == "ACTIVE"
    assert http.get(path, headers=a[1]).status_code == 404
    assert http.get(url).json()["status"] == "SUPERSEDED"


def test_tampered_package_cannot_replace_baseline(system):
    http, _, _, keys = system
    login(http)
    device = device_login(system)
    first = draft(http, package_files(keys))
    assert publish(http, first).is_success
    second = draft(http, package_files(keys, "1.2.0", 2))
    info = http.get(second).json()
    (keys.parent / "packages" / info["sha256"]).write_bytes(b"corrupt")
    assert publish(http, second).status_code == 422
    assert http.get(CHECK, headers=device[1]).json()["release_id"] == http.get(first).json()["id"]


def test_event_sequence_and_actual_version_are_independent(system):
    http, engine, now, keys = system
    login(http)
    a = device_login(system)
    heartbeat(http, a)
    url = draft(http, package_files(keys))
    release_id = publish(http, url).json()["id"]
    body = {
        "device_id": a[0],
        "release_id": release_id,
        "policy_revision": 1,
        "update_id": str(uuid4()),
        "sequence": 3,
        "from_version": "1.0.0",
        "target_version": "1.1.0",
        "actual_version": "1.0.0",
        "stage": "ROLLED_BACK",
        "occurred_at": now[0].isoformat(),
        "error_code": "UPDATE_ROLLED_BACK",
    }

    def send(**kwargs):
        return http.post(EVENT, json={**body, **kwargs}, headers=a[1])

    assert send(device_id=str(uuid4())).status_code == 403
    assert send(stage="SUCCEEDED").status_code == 422
    assert send(extra="unsupported").status_code == 422
    assert send().is_success and send().is_success
    assert send(sequence=1, stage="DOWNLOADING", error_code=None).is_success
    assert send(stage="FAILED").status_code == 409
    current = http.get(DEVICES).json()["items"][0]
    assert current["stage"] == "ROLLED_BACK" and current["error_code"] == "UPDATE_ROLLED_BACK"
    a = device_login(system, device_id=a[0])
    assert http.get(url + "/devices").json()["items"] == [current]
    with Session(engine) as db:
        assert db.scalar(select(func.count()).select_from(UpdateEvent)) == 2
        assert db.scalar(select(Audit).where(Audit.action == "update_event_conflict"))
    assert send(
        stage="SUCCEEDED", actual_version="1.1.0", sequence=4, update_id=str(uuid4()), error_code=None
    ).is_success
    info = http.get(DEVICES).json()["items"][0]
    assert info["stage"] == "SUCCEEDED" and info["app_version"] == "1.0.0"
    assert heartbeat(http, a, app_version="1.1.0").is_success
    assert http.get(DEVICES).json()["items"][0]["app_version"] == "1.1.0"
    assert publish(http, draft(http, package_files(keys, "1.2.0", 2))).is_success
    assert http.get(DEVICES).json()["items"][0]["stage"] == "PENDING"
    assert http.get(url + "/devices").json()["items"][0]["stage"] == "SUCCEEDED"


def test_signed_unsafe_archive_is_rejected_before_activation(system):
    http, _, _, keys = system
    login(http)
    package = keys.parent / "unsafe.zip"
    for entry in ("../outside", "App/data.txt"):
        with ZipFile(package, "w") as archive:
            if entry.startswith("../"):
                archive.writestr("AutoMagicApp.exe", b"program")
            archive.writestr(entry, b"sample")
        metadata = sign(keys, package, "1.1.0", 1)
        files = {
            "package": (package.name, package.read_bytes()),
            "metadata": ("metadata.json", metadata),
        }
        assert upload(http, files).status_code == 422
    assert http.get(RELEASES).json()["total"] == 0
    assert not (keys.parent / "outside").exists()


def test_previews_and_device_eligibility_are_rechecked(system):
    http, _, _, keys = system
    login(http)
    url = draft(http, package_files(keys))
    initial = http.post(url + "/preview").json()
    device = device_login(system)
    assert publish(http, url, preview=initial["preview_revision"]).status_code == 409
    assert publish(http, url).is_success
    assert http.get(CHECK, headers=device[1]).json()["metadata"]
    for versions in ({"last_policy_revision": 2}, {"app_version": "1.2.0"}):
        assert heartbeat(http, device, **versions).is_success
        assert http.get(CHECK, headers=device[1]).json()["metadata"] is None
        assert http.get(DEVICES).json()["items"][0]["target_version"] is None
        assert http.get(PACKAGES + artifact_name("1.1.0"), headers=device[1]).status_code == 404


@pytest.mark.parametrize(
    "secret", ["x", "a" * 1025, "  x  "], ids=["one", "long", "whitespace-preserved"]
)
def test_member_password_has_no_length_policy(system, secret):
    http, _, _, _ = system
    login(http)
    data = {"username": "new-member", "password": secret}
    assert http.post(USERS, json=data).is_success
    assert http.post(LOGIN, json=data).is_success
    assert heartbeat(http, device_login(system, "new-member", password=secret)).is_success


def test_single_installation_active_login_and_immediate_logout(system):
    http, engine, now, keys = system
    login(http)
    key = str(uuid4())
    one = login_data("alice", installation_key=key, alias="前台")
    two = login_data("bob", installation_key=key, alias="二楼")
    first = http.post(DEVICE_LOGIN, json=one).raise_for_status().json()
    a = one["device_id"], {"Authorization": "Bearer " + first["token"]}
    assert first["installation_id"] == one["device_id"]
    assert heartbeat(http, a, installation_key=key).is_success
    assert http.post(DEVICE_LOGIN, json=two).status_code == 409
    other = device_login(system, "bob", alias="前台")
    assert heartbeat(http, other).is_success
    assert http.get(DEVICES, params={"q": "前台"}).json()["total"] == 2
    release = draft(http, package_files(keys))
    assert publish(http, release).is_success
    # No advancement of the clock. A successful logout wins over a fresh heartbeat.
    assert http.post(DEVICE_LOGOUT, headers=a[1]).status_code == 204
    offline = http.get(DEVICES, params={"status": "OFFLINE"}).json()
    assert offline["total"] == 1
    row = offline["items"][0]
    assert row["device_id"] == first["installation_id"]
    assert row["status"] == "OFFLINE" and row["member"] is None and row["last_seen_at"]
    assert http.get(DEVICES, params={"q": "alice"}).json()["total"] == 0
    assert http.get(DEVICES, params={"status": "ONLINE"}).json()["total"] == 1
    assert heartbeat(http, a).status_code == 401
    assert http.post(DEVICE_LOGIN, json={**two, "password": "invalid"}).status_code == 401
    assert http.get(DEVICES, params={"status": "OFFLINE"}).json() == offline

    switched = http.post(DEVICE_LOGIN, json=two).raise_for_status().json()
    assert switched["installation_id"] == first["installation_id"]
    b = two["device_id"], {"Authorization": "Bearer " + switched["token"]}
    assert heartbeat(http, b, installation_key=key).is_success
    assert http.post(DEVICE_LOGOUT, headers=a[1]).status_code == 401
    assert heartbeat(http, a).status_code == 401
    assert http.get(DEVICES, params={"page_size": 1}).json()["total"] == 2
    assert http.get(DEVICES, params={"status": "OFFLINE"}).json()["total"] == 0
    assert http.get(DEVICES, params={"q": "alice"}).json()["total"] == 0
    result = http.get(DEVICES, params={"q": "二楼"}).json()
    assert result["total"] == 1 and result["items"][0]["member"] == "bob"
    assert key not in json.dumps(result)
    assert http.get(release + "/devices").json()["total"] == 2
    files = package_files(keys, "1.2.0", 2)
    second = draft(http, files)
    assert http.post(second + "/preview").json()["total"] == 2
    login(http, "alice")
    assert http.get(DEVICES).json()["total"] == 0
    assert http.post(DEVICE_LOGOUT, headers=b[1]).status_code == 204
    # Inactive and never-connected are different even if the first heartbeat failed.
    again = http.post(DEVICE_LOGIN, json=one).raise_for_status().json()
    assert again["installation_id"] == first["installation_id"]
    a2 = one["device_id"], {"Authorization": "Bearer " + again["token"]}
    assert heartbeat(http, a2, installation_key=str(uuid4())).status_code == 409
    assert heartbeat(http, a2, installation_key=key).is_success
    assert http.get(DEVICES).json()["items"][0]["member"] == "alice"


def test_legacy_grouping_before_upgrade_and_heartbeat(system):
    from server.installations import link_legacy

    http, engine, now, _ = system
    login(http)
    old = device_login(system, "alice", alias="工作电脑 A")
    live = device_login(system, "bob", alias="改名后 B")
    assert heartbeat(http, live).is_success
    with Session(engine) as db, pytest.raises(ValueError):
        link_legacy(db, live[0], [old[0]], now[0])
    assert http.post(DEVICE_LOGOUT, headers=old[1]).is_success
    with Session(engine) as db:
        link_legacy(db, live[0], [old[0]], now[0])
        db.commit()
    assert http.get(DEVICES).json()["total"] == 1
    assert http.get(DEVICES).json()["items"][0]["member"] == "bob"
    key = str(uuid4())
    assert heartbeat(http, live, installation_key=key).is_success
    assert http.post(DEVICE_LOGOUT, headers=live[1]).is_success
    response = http.post(
        DEVICE_LOGIN, json=login_data("alice", device_id=old[0], installation_key=key)
    ).raise_for_status()
    assert response.json()["installation_id"] == live[0]
    page = http.get(DEVICES).json()
    assert page["total"] == 1 and page["items"][0]["member"] == "alice"
    assert http.get(DEVICES, params={"q": "改名后"}).json()["total"] == 0


def test_signed_out_before_any_heartbeat(system):
    http = system[0]
    device = device_login(system)
    login(http)
    assert http.get(DEVICES, params={"status": "NEVER"}).json()["total"] == 1
    assert http.post(DEVICE_LOGOUT, headers=device[1]).status_code == 204
    assert http.get(DEVICES, params={"status": "NEVER"}).json()["total"] == 0
    row = http.get(DEVICES, params={"status": "OFFLINE"}).json()["items"][0]
    assert row["last_seen_at"] is None and row["member"] is None
    assert row["status"] == "OFFLINE"


def test_competing_accounts_cannot_select_same_installation(system):
    http = system[0]
    key = str(uuid4())
    logins = [login_data(member, installation_key=key) for member in ("alice", "bob")]
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda data: http.post(DEVICE_LOGIN, json=data), logins))
    assert sorted(r.status_code for r in results) == [200, 409]
    login(http)
    assert http.get(DEVICES).json()["total"] == 1


def test_upgrade_of_preexisting_logout_and_merge(tmp_path, database):
    """The migration may be applied while a 1.0.6 device still has a valid session."""
    from alembic import command
    from sqlalchemy import DateTime, bindparam, text

    from server.db import build_engine, migration_config
    from server.installations import link_legacy

    now = datetime.now(UTC)
    engine = build_engine(Settings(database, tmp_path, tmp_path / "root.json"))
    old, current = str(uuid4()), str(uuid4())
    with engine.begin() as connection:
        command.upgrade(migration_config(connection), "0001")
        for name, device_id, state in (
            ("old", old, "revoked:" + "0" * 56),
            ("current", current, digest("valid-session")),
        ):
            connection.execute(
                text(
                    "INSERT INTO members(username,password_hash,role,enabled) VALUES(:name,'disabled','member',TRUE)"
                ),
                {"name": name},
            )
            connection.execute(
                text(
                    "INSERT INTO devices(device_id,alias,member,token_digest,enabled,platform,arch,"
                    "registered_version,app_version,updater_version,last_policy_revision,last_seen_at)"
                    " VALUES(:id, 'Workstation', :name, :token, TRUE, 'windows','x64',"
                    "'1.0.6','1.0.6','1.0.0',0,:seen)"
                ).bindparams(bindparam("seen", type_=DateTime(timezone=True))),
                {"name": name, "id": device_id, "token": state, "seen": now},
            )
    migrate(engine)
    migrate(engine)
    with Session(engine) as db:
        assert db.get(Device, old).signed_out
        assert not db.get(Device, current).signed_out
        assert db.get(Device, old).last_seen_at is not None
        link_legacy(db, current, [old], now)
        db.commit()
        assert db.get(Device, current).token_digest == digest("valid-session")
        assert db.get(Device, old).installation_id == current
        assert db.scalar(select(func.count()).select_from(Device)) == 2
    engine.dispose()


TASK_REPORT = API + "/ingest/task-events"
TASKS = API + "/dashboard/tasks"


def task_event(**changes):
    return {
        "run_id": uuid4().hex,
        "batch_id": uuid4().hex,
        "row_number": 2,
        "workflow_id": "registration",
        "version": "1.0.0",
        "sequence": 1,
        "occurred_at": datetime.now(UTC).isoformat(),
        "step": "queue",
        "status": "queued",
        **changes,
    }


def report(http, device, *events):
    device_id, headers = device
    return http.post(TASK_REPORT, headers=headers, json={"device_id": device_id, "events": events})


def test_ads_api_mixed_reports_and_outcome_filters(system):
    http = system[0]
    sender = device_login(system)
    login(http, "alice")
    states = ("api_disabled", "api_test", "api_pending", "api_approved", "api_denied")
    for status in states:
        start = task_event(workflow_id="ads-onboarding", step="ads_api", status="running")
        result = dict(start, sequence=2, step="finish", status=status)
        ordinary = task_event(workflow_id="ads-onboarding", step="ads_review", status="running")
        assert report(http, sender, ordinary, start, result).json() == {"accepted": 3}
        items = http.get(TASKS, params={"status": status}).raise_for_status().json()["items"]
        assert [row["run_id"] for row in items] == [start["run_id"]]
        events = http.get(TASKS + "/" + start["run_id"]).raise_for_status().json()["events"]
        assert [(e["step"], e["status"]) for e in events] == [("ads_api", "running"), ("finish", status)]
        assert report(http, sender, task_event(step="finish", status=status)).status_code == 422


def test_deleting_member_preserves_task_history_and_allows_installation_to_switch(system):
    http, engine, *_ = system
    username = "研发/测试?组#一"
    target = {"username": username}
    credentials = {**target, "password": PASSWORD}
    login(http)
    assert http.post(USERS, json=credentials).is_success

    login(http, username)
    former_session = {"Cookie": f"{COOKIE}={http.cookies.get(COOKIE)}"}
    key = str(uuid4())
    setup = login_data(username, installation_key=key)
    first = http.post(DEVICE_LOGIN, json=setup).raise_for_status().json()
    device = first["device_id"], {"Authorization": "Bearer " + first["token"]}
    assert heartbeat(http, device, installation_key=key).is_success
    event = task_event()
    assert report(http, device, event).is_success
    login(http)

    assert http.delete(USERS, params=target).status_code == 204
    assert http.get(USERS).json()["total"] == 3
    assert http.get(API + "/auth/me", headers=former_session).status_code == 401
    assert http.post(LOGIN, json=credentials).status_code == 401
    assert http.post(DEVICE_LOGIN, json=setup).status_code == 401
    assert heartbeat(http, device, installation_key=key).status_code == 401
    assert http.patch(USERS, params=target, json={"enabled": True}).status_code == 404
    assert http.delete(USERS, params=target).status_code == 404
    assert http.post(USERS, json=credentials).status_code == 409

    second = (
        http.post(DEVICE_LOGIN, json=login_data("bob", installation_key=key)).raise_for_status().json()
    )
    assert second["installation_id"] == first["installation_id"]
    history = http.get(f"{TASKS}/{event['run_id']}").raise_for_status().json()
    assert history["member"] == username and history["device_status"] == "OFFLINE"
    assert len(history["events"]) == 1 and history["events"][0]["step"] == event["step"]
    with Session(engine) as db:
        audit = db.scalars(select(Audit).where(Audit.action == "delete_user")).one()
        assert (audit.actor, audit.resource, audit.changes) == ("admin", username, {})


def test_device_activity_uses_latest_heartbeat_and_only_while_online(system):
    http, _, now, _ = system
    login(http)
    device = device_login(system)
    idle = {"cpu_percent": 55, "available_mb": 3072, "max_concurrency": 2, "running": 0, "queued": 0}
    for bad in ({"cpu_percent": True}, {"running": 3}, {"queued": -1}, {"message": "secret"}):
        assert heartbeat(http, device, runtime={**idle, **bad}).status_code == 422
    for state, fields in (
        ("IDLE", {}),
        ("QUEUED", {"queued": 4}),
        ("RUNNING", {"queued": 1, "running": 2}),
        ("BLOCKED", {"queued": 1, "running": 1, "blocked_reason": "memory"}),
    ):
        now[0] += timedelta(seconds=1)
        runtime = {**idle, "blocked_reason": None, **fields}
        assert heartbeat(http, device, runtime=runtime).is_success
        page = http.get(DEVICES, params={"activity": state}).json()
        assert page["total"] == 1
        row = page["items"][0]
        assert row["status"] == "ONLINE" and row["activity"] == state and row["runtime"] == runtime
    now[0] -= timedelta(seconds=1)
    assert heartbeat(http, device, runtime=idle).is_success
    now[0] += timedelta(seconds=46)
    assert http.get(DEVICES, params={"activity": "BLOCKED"}).json()["total"] == 1
    now[0] += timedelta(microseconds=1)
    assert http.get(DEVICES, params={"activity": "BLOCKED"}).json()["total"] == 0
    item = http.get(DEVICES).json()["items"][0]
    assert item["status"] == "OFFLINE" and item["runtime"] is item["activity"] is None
    assert heartbeat(http, device).is_success
    item = http.get(DEVICES).json()["items"][0]
    assert item["status"] == "ONLINE" and item["runtime"] is item["activity"] is None
    assert heartbeat(http, device, runtime=idle).is_success
    device_login(system, device_id=device[0])
    assert http.get(DEVICES).json()["items"][0]["runtime"] is None


def test_task_event_backfill_stalls_and_distinct_cleanup_status(system):
    http, _, now, _ = system
    device = device_login(system)
    first = task_event(occurred_at=(now[0] - timedelta(minutes=5)).isoformat())
    url = TASKS + "/" + first["run_id"]
    opening = {**first, "sequence": 3, "status": "running", "step": "open"}
    assert http.get(TASKS, headers=device[1]).status_code == http.get(url).status_code == 401
    login(http)
    assert heartbeat(http, device).is_success
    assert report(http, device, opening, opening).json() == {"accepted": 2}
    current = http.get(url).json()
    assert current["started_at"] is None and not current["stalled"]
    assert len(current["events"]) == 1 and current["step"] == "open"
    now[0] += timedelta(seconds=180)
    assert report(http, device, first, opening).json() == {"accepted": 2}
    assert http.get(TASKS, params={"stalled": True}).json()["total"] == 0
    now[0] += timedelta(microseconds=1)
    stalled = http.get(TASKS, params={"stalled": True}).json()["items"][0]
    assert stalled["sequence"] == 3 and stalled["received_at"] == current["received_at"]
    assert stalled["stalled"] and stalled["device_status"] == "OFFLINE"
    assert datetime.fromisoformat(stalled["started_at"]) == datetime.fromisoformat(first["occurred_at"])
    assert heartbeat(http, device).is_success
    assert http.get(url).json()["stalled"]
    done = {
        **first,
        "sequence": 4,
        "status": "previewed",
        "step": "finish",
        "error_code": "CLEANUP",
        "failed_step": "close",
        "needs_check": True,
    }
    assert report(http, device, done, {**opening, "sequence": 2, "step": "prepare"}).is_success
    result = http.get(url).json()
    assert not result["stalled"] and result["device_status"] == "ONLINE"
    assert result["status"] == "previewed" and result["needs_check"]
    assert result["failed_step"] == "close" and result["error_code"] == "CLEANUP"
    assert [event["step"] for event in result["events"]] == ["queue", "prepare", "open", "finish"]
    assert report(http, device, {**opening, "sequence": 5}).status_code == 409
    assert http.get(url).json() == result


def test_task_event_validation_atomicity_and_conflict_audit(system):
    http, engine, *_ = system
    alice = device_login(system)
    bob = device_login(system, "bob")
    login(http)
    event = task_event()
    assert http.post(TASK_REPORT, json={"device_id": alice[0], "events": [event]}).status_code == 401
    assert report(http, (bob[0], alice[1]), event).status_code == 403
    assert report(http, alice).status_code == report(http, alice, *[event] * 101).status_code == 422
    for invalid in (
        {"row_number": 0},
        {"step": "finish"},
        {"sequence": 0},
        {"run_id": "bad"},
        {"occurred_at": "2026-01-01T00:00:00"},
        {"container_code": "secret"},
        {"inputs": {"display_name": "secret"}},
        {"status": "failed", "step": "finish", "error_code": "secret"},
    ):
        response = report(http, alice, event, {**task_event(), **invalid})
        assert response.status_code == 422 and "secret" not in response.text
    assert http.get(TASKS).json()["total"] == 0
    assert report(http, alice, event).is_success
    assert report(http, bob, event).status_code == 409
    other = task_event()
    assert report(http, alice, other, {**event, "step": "resources"}).status_code == 409
    assert report(http, alice, {**event, "sequence": 2, "row_number": 4}).status_code == 409
    assert http.get(TASKS).json()["total"] == 1
    with Session(engine) as db:
        conflicts = db.scalars(select(Audit).where(Audit.action == "task_event_conflict")).all()
        assert len(conflicts) == 3 and all(row.resource == event["run_id"] for row in conflicts)
        assert all(set(row.changes) == {"sequence"} for row in conflicts)


def test_task_permissions_search_paging_and_history_on_account_switch(system):
    http, *_ = system
    key = str(uuid4())

    def machine(name):
        reply = http.post(DEVICE_LOGIN, json=login_data(name, installation_key=key)).json()
        return reply["device_id"], {"Authorization": "Bearer " + reply["token"]}

    alice = machine("alice")
    first = task_event()
    second = task_event(batch_id=first["batch_id"], row_number=3)
    url = TASKS + "/" + first["run_id"]
    assert report(http, alice, second, first).is_success
    assert http.post(DEVICE_LOGOUT, headers=alice[1]).is_success
    assert report(http, alice, second).status_code == 401
    bob = machine("bob")
    assert report(http, bob, task_event(step="finish", status="failed", failed_step="open")).is_success
    login(http, "bob")
    assert http.get(url).status_code == 404
    assert http.get(TASKS).json()["total"] == 1
    assert http.get(TASKS, params={"q": "alice"}).json()["total"] == 0
    login(http, "alice")
    assert http.get(DEVICES).json()["total"] == 0
    assert http.get(url).json()["device_status"] == "OFFLINE"
    page = http.get(TASKS, params={"page": 2, "page_size": 1}).json()
    assert page["total"] == 2 and page["items"][0]["run_id"] == second["run_id"]
    login(http)
    for params, count in (
        ({"device_id": alice[0]}, 3),
        ({"device_id": bob[0]}, 0),
        ({"q": "电脑 alice"}, 2),
        ({"q": "bob"}, 1),
        ({"q": "%"}, 0),
        ({"q": first["run_id"][:12].upper()}, 1),
        ({"q": first["batch_id"][:12]}, 2),
        ({"batch_id": first["batch_id"]}, 2),
        ({"status": "failed"}, 1),
    ):
        result = http.get(TASKS, params=params).json()
        assert result["total"] == count
        assert key not in json.dumps(result)
        assert all(item["device_id"] == alice[0] for item in result["items"])


def test_task_concurrent_replay_appends_once(system):
    http = system[0]
    device = device_login(system)
    login(http)
    first = task_event()
    end = {**first, "sequence": 2, "step": "finish", "status": "cancelled"}
    with ThreadPoolExecutor(3) as pool:
        replies = list(pool.map(lambda _: report(http, device, end, first), range(3)))
    assert all(r.json() == {"accepted": 2} for r in replies)
    detail = http.get(TASKS + "/" + first["run_id"]).json()
    assert detail["status"] == "cancelled" and len(detail["events"]) == 2


def test_mac_devices_report_tasks_without_receiving_windows_releases(system):
    http, _, _, keys = system
    login(http)
    windows = device_login(system)
    for invalid in ({"arch": "arm64"}, {"platform": "linux"}, {"platform": "macos", "arch": "x86"}):
        assert http.post(DEVICE_LOGIN, json=login_data(**invalid)).status_code == 422
        assert heartbeat(http, windows, **invalid).status_code == 422
    assert heartbeat(http, windows).is_success
    devices = [device_login(system, platform="macos", arch=arch) for arch in ("arm64", "x64")]
    for mac, arch in zip(devices, ("arm64", "x64"), strict=True):
        runtime = {
            "cpu_percent": 14,
            "available_mb": 4096,
            "max_concurrency": 2,
            "running": 1,
            "queued": 0,
        }
        assert heartbeat(http, mac, platform="macos", arch=arch, runtime=runtime).is_success
        assert report(http, mac, task_event(step="prepare", status="running")).is_success
    assert http.get(TASKS).json()["total"] == 2
    rows = http.get(DEVICES, params={"activity": "RUNNING"}).json()["items"]
    assert {(d["platform"], d["arch"]) for d in rows} == {("macos", "arm64"), ("macos", "x64")}

    files = package_files(keys)
    url = draft(http, files)
    preview = http.post(url + "/preview").json()
    assert preview["total"] == 1 and preview["incompatible"] == 2
    assert publish(http, url).is_success
    assert http.get(CHECK, headers=windows[1]).json()["metadata"]
    for mac in devices:
        assert http.get(CHECK, headers=mac[1]).json()["metadata"] is None
        assert http.get(PACKAGES + files["package"][0], headers=mac[1]).status_code == 404
    assert [r["device_id"] for r in http.get(url + "/devices").json()["items"]] == [windows[0]]


def test_mac_source_corrects_legacy_windows_registration_by_heartbeat_or_login(system):
    http, _, now, keys = system
    login(http)
    one, two = device_login(system), device_login(system)
    assert heartbeat(http, one).is_success
    url = draft(http, package_files(keys))
    assert publish(http, url).is_success
    assert http.get(url + "/devices").json()["total"] == 2
    now[0] += timedelta(seconds=1)
    assert heartbeat(http, one, platform="macos", arch="arm64").is_success
    two = device_login(system, device_id=two[0], platform="macos", arch="x64")
    now[0] -= timedelta(seconds=1)
    assert heartbeat(http, one).is_success  # An older heartbeat cannot undo the correction.
    rows = http.get(DEVICES).json()["items"]
    assert len(rows) == 2 and all(d["platform"] == "macos" and not d["target_version"] for d in rows)
    assert http.get(url + "/devices").json()["total"] == 0
    for mac in (one, two):
        assert http.get(CHECK, headers=mac[1]).json()["metadata"] is None
        event = {
            "device_id": mac[0],
            "release_id": url.split("/")[-1],
            "policy_revision": 1,
            "update_id": str(uuid4()),
            "sequence": 1,
            "from_version": "1.0.0",
            "target_version": "1.1.0",
            "actual_version": "1.0.0",
            "stage": "DOWNLOADING",
            "occurred_at": now[0].isoformat(),
        }
        assert http.post(EVENT, json=event, headers=mac[1]).status_code == 403
