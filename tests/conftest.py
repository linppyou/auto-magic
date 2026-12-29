import os
from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


def mock_environment_pages(window, monkeypatch, refresh, *, groups=()):
    """Expose the fixture's rows through the same paging boundary as HubStudio."""
    from client.hubstudio import EnvironmentPage

    def directory(
        page=1, *, field="name", query="", group=None, manual=False, cancel=None, reconcile=True
    ):
        rows = list(
            refresh(reload=True, manual=manual, cancel=cancel, reconcile=reconcile, display_only=True)
        )
        if group is not None:
            rows = [row for row in rows if row.details.group == group]
        if query:
            value = {
                "name": lambda row: row.name,
                "id": lambda row: row.code,
                "serial": lambda row: row.details.serial,
                "remark": lambda row: row.details.remark,
                "ip": lambda row: row.details.ip,
            }[field]
            if field in ("id", "serial"):
                rows = [row for row in rows if value(row) == query]
            else:
                rows = [row for row in rows if query.casefold() in value(row).casefold()]
        start = (page - 1) * 20
        return EnvironmentPage(rows[start : start + 20], len(rows), page)

    def statuses(page, *, cancel=None, reconcile=True):
        rows = refresh(reload=False, manual=False, cancel=cancel, reconcile=reconcile, display_only=True)
        states = {row.code: row for row in rows}
        refreshed = [
            states[row.code]
            if row.code in states
            else replace(row, state="未知", reason="未返回状态", action="")
            for row in page.rows
        ]
        return EnvironmentPage(refreshed, page.total, page.page, page.team)

    monkeypatch.setattr(window.hub, "environment_page", directory)
    monkeypatch.setattr(window.hub, "refresh_environment_page", statuses)
    monkeypatch.setattr(window.hub.api, "list_groups", lambda: list(groups))


@pytest.fixture
def database(tmp_path):
    postgres = os.environ.get("AM_TEST_POSTGRES")
    if not postgres:
        yield f"sqlite:///{tmp_path / 'server.db'}"
        return
    # Never touch an existing schema, even when a development database is supplied.
    schema = "am_test_" + uuid4().hex
    engine = create_engine(postgres)
    with engine.begin() as connection:
        connection.execute(text(f'CREATE SCHEMA "{schema}"'))
    try:
        url = make_url(postgres).update_query_dict({"options": f"-csearch_path={schema}"})
        yield url.render_as_string(hide_password=False)
    finally:
        with engine.begin() as connection:
            connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()
