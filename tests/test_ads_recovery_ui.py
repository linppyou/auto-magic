"""Exercise the original Ads task recovery action without opening a browser."""

import pytest
from test_ads_ui_phase1 import CATALOG, row
from test_ads_ui_phase1 import view as view

from client.ui.ads import AdsView, Source


def test_recovery_targets_only_the_selected_eligible_record(
    view: AdsView, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = {**row("original", "prepare", "unknown"), "mode": "create", "can_recover_intro": True}
    other = {**row("other", "prepare", "unknown"), "mode": "create"}
    calls = []
    view.window.hub = object()

    def recover(root, task_id, progress, stop, *, hub):
        assert root == view.root and hub is view.window.hub
        assert callable(progress) and not stop()
        calls.append(task_id)

    monkeypatch.setattr("client.ui.ads.ads.recover_intro", recover, raising=False)
    monkeypatch.setattr("client.ui.ads.ads.resume", lambda *a, **kw: pytest.fail("ordinary resume"))
    monkeypatch.setattr(view, "_launch", lambda name, run: run())
    view.source.setCurrentIndex(Source.HISTORY)
    view.completed("ads-data", (CATALOG, [original, other], [], "", []), "")
    assert view.recover.isHidden() and not view.recover.isEnabled()

    view.table.selectRow(0)
    assert view.recover.text() == "恢复原任务"
    assert not view.recover.isHidden() and view.recover.isEnabled()
    assert view.proceed.isHidden() and not view.proceed.isEnabled()
    assert "恢复原任务" in view.detail.text()
    assert not calls

    view.window._active.add("ads-run")
    view._selection()
    view.recover.click()
    assert not view.recover.isEnabled() and not calls
    view.window._active.clear()
    view._selection()
    view.recover.click()
    assert calls == ["original"]

    view.table.selectRow(1)
    assert view.recover.isHidden() and not view.recover.isEnabled()
    assert not view.proceed.isHidden() and view.proceed.isEnabled()
    view.recover.click()
    assert calls == ["original"]
