"""离线驱动与实际桌面相同的信号、设置卡片和安全退出路径。"""

import threading
import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import Qt

from dylive import __version__, paths, updates, update_install
from dylive.ui.settings import AppSettings, RoomProfileDialog
from dylive.ui.window import MainWindow


@pytest.fixture
def window(tmp_path, monkeypatch, qapp):
    monkeypatch.setattr(paths, "app_data_dir", lambda: tmp_path)
    AppSettings(tray=False, out_dir=str(tmp_path)).save()
    w = MainWindow()
    w.resize(1100, 740)
    w.show()
    w.updates.variant = "Lite"
    w.updates.provider = lambda _: newer()
    w.settings_btn.click()
    qapp.processEvents()
    w.settings_form.update_link.click()
    qapp.processEvents()
    yield w
    w._quitting = True
    w.close()


def newer():
    return updates.Release("v90.0.0", "2026-01-01", "- **改进** <b>主题</b>\n- 第二条",
                           updates.RELEASES, updates.Package("unused", 25, "a" * 64))


def wait(app, condition):
    deadline = time.monotonic() + 3
    while not condition() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    app.processEvents()
    assert condition()


def test_check_and_skip_then_manual(window, qapp):
    u = window.updates
    form = window.settings_form
    card = form.update_card
    card.check.click()
    assert not card.check.isEnabled()
    wait(qapp, lambda: u.phase == "idle")
    assert window.update_dot.isVisible() and card.details.isVisible()
    assert card.notes[0].textFormat() == Qt.PlainText
    assert "**" not in card.notes[0].text() and "<b>" in card.notes[0].text()
    bar = form.section_scroll.verticalScrollBar()
    assert bar.value() == bar.maximum()
    assert not window.settings_undo.isEnabled()
    assert AppSettings.load().available_update == newer().tag
    card.secondary.click()
    assert not u.available and not window.update_dot.isVisible()
    assert AppSettings.load().skipped_update == newer().tag
    u.check(manual=False)
    wait(qapp, lambda: u.phase == "idle")
    assert not card.details.isVisible()
    card.check.click()
    wait(qapp, lambda: u.phase == "idle")
    assert card.details.isVisible()
    assert not hasattr(RoomProfileDialog(window.settings, "123", "主播").form, "update_card")


def test_auto_check_schedule_preferences_and_error(window, qapp):
    u, form = window.updates, window.settings_form
    u.schedule()
    assert u._auto.isActive() and u._auto.interval() == 10000
    u.settings.last_update_check = int(time.time())
    u.auto_check()
    assert u._auto.interval() > 23 * 3600_000 and u.phase == "idle"
    form.cb_auto_update.setChecked(False)
    assert not AppSettings.load().auto_check_updates and not u._auto.isActive()
    u.settings.last_update_check = 0
    u.auto_check()
    assert u.phase == "idle"

    def unavailable(_):
        raise updates.UpdateError("网络不可用")

    u.provider = unavailable
    u.check()
    wait(qapp, lambda: u.phase == "idle")
    assert "网络" in form.update_card.status.text() and not u._auto.isActive()
    u.settings.auto_check_updates = True
    u.auto_check()
    wait(qapp, lambda: u.phase == "idle")
    assert not u.message and u._auto.isActive() and not window.update_dot.isVisible()


@pytest.mark.parametrize("version", [__version__, "0.1.0"])
def test_do_not_downgrade(window, qapp, version):
    u = window.updates
    u.settings.available_update = newer().tag
    u.provider = lambda _: updates.Release("v" + version, "", "", updates.RELEASES)
    u.check()
    wait(qapp, lambda: u.phase == "idle")
    assert not u.available and not window.update_dot.isVisible()
    assert u.release is None and not AppSettings.load().available_update


def test_cancel_progress_survives_settings_undo(window, qapp, monkeypatch):
    u = window.updates
    u._checked(newer())
    calls = []

    def download(package, target, cancel, progress):
        calls.append(threading.get_ident())
        progress(5, 100)
        cancel.wait(3)
        raise updates.Cancelled()

    monkeypatch.setattr(updates, "download", download)
    u.download()
    u.download()
    u.check()
    wait(qapp, lambda: u.amount == 5)
    assert len(calls) == 1 and calls[0] != threading.get_ident()
    window.settings_form.cb_preview.toggle()
    window.settings_undo.click()
    card = window.settings_form.update_card
    assert card.bar.value() == 20 and not card.check.isEnabled()
    card.secondary.click()
    wait(qapp, lambda: u.phase == "idle")
    assert not u.staged and "取消" in card.status.text()
    assert card.primary.isEnabled()


def test_wait_for_rooms_queue_and_guard_again_before_handoff(window, monkeypatch, qapp, tmp_path):
    u = window.updates
    u._checked(newer())
    stages = []
    staged = tmp_path / "dummy"
    busy = {"rooms": 1, "queue": True}
    monkeypatch.setattr(type(window.manager), "active_count", property(lambda _: busy["rooms"]))
    monkeypatch.setattr(window.post_queue, "wait_until_idle", lambda timeout: not busy["queue"])
    monkeypatch.setattr(updates, "download", lambda *args: staged)
    monkeypatch.setattr(update_install, "handoff", lambda *args: stages.append("handoff"))

    def prepare(*args):
        stages.append("prepare")
        busy["queue"] = True

    monkeypatch.setattr(update_install, "prepare", prepare)
    u.download()
    wait(qapp, lambda: u.phase == "ready")
    u.install()
    assert u.phase == "waiting" and not stages
    u.cancel()
    assert u.phase == "ready"
    u.install()
    busy["rooms"] = 0
    u._when_idle()
    assert not stages and u.phase == "waiting"
    busy["queue"] = False
    u._when_idle()
    wait(qapp, lambda: u.phase == "ready")
    assert stages == ["prepare"] and window.isVisible()
    busy["queue"] = False
    window.settings_form.cb_preview.toggle()
    assert not AppSettings.load().preview
    with monkeypatch.context() as failed:
        failed.setattr(window.settings, "save", lambda: False)
        window._install_update()
    assert "保存" in u.message and stages == ["prepare"]
    assert u.handoff() and stages == ["prepare", "handoff"]
