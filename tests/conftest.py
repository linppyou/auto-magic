import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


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
