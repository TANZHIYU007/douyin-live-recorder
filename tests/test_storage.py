"""便携存储用临时目录模拟程序目录和用户目录，不访问真实用户配置。"""

import json
import shutil
from pathlib import Path

import pytest

from dylive import paths, runtime, storage
from dylive.processing import PostProcessQueue, queue_path


def test_新安装版启动并把文件集中到无空格的目录(monkeypatch, tmp_path):
    exe = tmp_path / "移动 硬盘" / "StreamRec-Lite.exe"
    user = tmp_path / "local" / "StreamRec"
    with monkeypatch.context() as mp:
        mp.setattr(paths, "location", None)
        mp.setattr(paths, "WINDOWS", True)
        mp.setattr(paths, "user_data_dir", lambda: user)
        mp.setattr(paths.sys, "frozen", True, raising=False)
        mp.setattr(paths.sys, "executable", str(exe))
        paths.configure_storage()
        root = exe.parent / "StreamRec_Data"
        assert paths.app_data_dir() == paths.portable_root() == root
        assert paths.recordings_dir() == root / "Recordings"
        assert paths.recordings_dir().is_dir()
        assert runtime.runtime_dir() == root / "runtime"
        assert queue_path().parent == root
        assert not user.exists()
        mp.setattr(paths.sys, "frozen", False)
        paths.configure_storage()
        assert paths.app_data_dir() == user and paths.location is None


@pytest.mark.parametrize("existing", ["config.json", "processing-queue.json", "chrome-data"])
def test_现有用户数据继续沿用且不创建空白配置(tmp_path, existing):
    user = tmp_path / "user"
    user.mkdir()
    (user / existing).touch()
    loc = storage.Storage.open(tmp_path, user)
    assert loc.active == storage.USER and not loc.local.exists()


def test_只读目录回退且不能误切换(tmp_path, monkeypatch):
    def reject(path):
        raise PermissionError(path)

    monkeypatch.setattr(storage, "_probe", reject)
    loc = storage.Storage.open(tmp_path, tmp_path / "user")
    assert loc.warning and loc.selected == loc.active == storage.USER
    with pytest.raises(PermissionError):
        loc.select(storage.PORTABLE)
    assert loc.selected == storage.USER and not loc.local.exists()


def test_退出前可以撤销且中断后不误切换(tmp_path):
    user = tmp_path / "user"
    loc = storage.Storage.open(tmp_path, user)
    loc.select(storage.USER)
    assert loc.active == storage.PORTABLE
    assert storage.Storage.open(tmp_path, user).active == storage.PORTABLE
    loc.select(storage.PORTABLE)
    loc.finish(lambda: pytest.fail("已撤销，不应复制设置"))
    assert not (user / "config.json").exists()
    assert storage.Storage.open(tmp_path, user).active == storage.PORTABLE


def test_目标配置已存在时保留两边的数据(tmp_path):
    user = tmp_path / "user"
    loc = storage.Storage.open(tmp_path, user)
    storage.save_config(loc.local / "config.json", {"rooms": ["100"]})
    loc.select(storage.USER)
    storage.save_config(user / "config.json", {"rooms": ["200"]})
    with pytest.raises(FileExistsError):
        storage.save_config(user / "config.json", {}, only_new=True)
    loc.finish(lambda: pytest.fail("目标已有设置"))
    loc = storage.Storage.open(tmp_path, user)
    assert loc.active == storage.USER
    loc.select(storage.PORTABLE)
    loc.finish(lambda: pytest.fail("目标已有设置"))
    assert storage.Storage.open(tmp_path, user).active == storage.PORTABLE
    for root, rid in ((loc.local, "100"), (user, "200")):
        assert json.loads((root / "config.json").read_text(encoding="utf-8"))["rooms"] == [rid]


def test_非法相对路径不会跳出数据目录(tmp_path):
    for path in ("@data/../target", "@data//absolute", "@data/a/../../target"):
        with pytest.raises(ValueError):
            storage.absolute_path(path, tmp_path)


@pytest.fixture
def app_settings(tmp_path, monkeypatch):
    pytest.importorskip("PySide6")
    from dylive.ui.settings import AppSettings

    monkeypatch.setattr(runtime, "is_frozen", lambda: True)
    monkeypatch.setattr(paths, "videos_dir", lambda: tmp_path / "Videos")
    monkeypatch.setattr(paths, "location", storage.Storage.open(tmp_path, tmp_path / "user"))
    return AppSettings


def test_旧版切便携复制最新设置并保留自定义路径和旧录像(tmp_path, app_settings):
    user = tmp_path / "user"
    old = paths.previous_recordings_dir()
    old.mkdir(parents=True)
    video = old / "old.mp4"
    video.touch()
    custom = str(tmp_path / "自定义 空格")
    storage.save_config(user / "config.json", {
        "rooms": ["100"], "out_dir": str(old),
        "room_profiles": {"100": {"out_dir": custom}, "200": {"out_dir": str(old)}}})
    paths.location = storage.Storage.open(tmp_path, user)
    settings = app_settings.load()
    assert settings.storage_mode == storage.USER and settings.out_dir == str(old)
    settings.storage_mode = storage.PORTABLE
    assert settings.save() and paths.app_data_dir() == user
    settings.rooms.append("200")
    assert settings.save()
    settings.finish_storage_change()
    paths.location = storage.Storage.open(tmp_path, user)
    fresh = app_settings.load()
    assert fresh.rooms == ["100", "200"] and fresh.storage_mode == storage.PORTABLE
    assert fresh.out_dir == str(paths.portable_root() / "Recordings")
    assert fresh.effective_for("200").out_dir == fresh.out_dir
    assert fresh.effective_for("100").out_dir == custom
    assert old in fresh.recording_roots() and video.exists()
    assert not list(paths.recordings_dir().iterdir())


def test_移动整个便携目录后房间和处理队列仍能找到录像(tmp_path, app_settings):
    prefix = paths.recordings_dir() / "主播 1" / "场次_01"
    prefix.parent.mkdir()
    danmaku, video = prefix.with_suffix(".jsonl"), prefix.with_suffix(".mp4")
    danmaku.touch()
    video.touch()
    external = str(tmp_path / "外置 磁盘")
    settings = app_settings(rooms=["100"], room_profiles={
        "100": {"out_dir": str(prefix.parent)}, "200": {"out_dir": external}})
    assert settings.save()
    queue = PostProcessQueue(autostart=False)
    queue.enqueue_subtitles(prefix, danmaku, [video])
    root = paths.portable_root()
    for file in (root / "config.json", queue_path()):
        assert "@data/Recordings" in file.read_text(encoding="utf-8")
    moved = tmp_path / "新位置 D"
    shutil.copytree(root, moved / root.name)
    paths.location = storage.Storage.open(moved, tmp_path / "user")
    fresh = app_settings.load()
    new_prefix = moved / prefix.relative_to(tmp_path)
    assert fresh.rooms == ["100"] and Path(fresh.out_dir) == paths.recordings_dir()
    assert fresh.effective_for("100").out_dir == str(new_prefix.parent)
    assert fresh.effective_for("200").out_dir == external
    task = PostProcessQueue(autostart=False).latest_for(new_prefix)
    assert Path(task.jsonl) == new_prefix.with_suffix(".jsonl")
    assert task.videos == [str(new_prefix.with_suffix(".mp4"))]


def test_设置切换与撤销直到正常退出才切换目录(qapp, app_settings):
    from dylive.ui.window import MainWindow

    loc = paths.location
    assert app_settings(tray=False, ask_on_close=False, auto_check_updates=False).save()
    win = MainWindow()
    try:
        win.settings_btn.click()
        form = win.settings_form
        combo = form.storage_mode
        assert combo.currentData() == storage.PORTABLE
        combo.setCurrentIndex(combo.findData(storage.USER))
        assert paths.app_data_dir() == loc.local and loc.selected == storage.USER
        assert "正常退出" in form.storage_note.text()
        win.settings_undo.click()
        assert loc.selected == combo.currentData() == storage.PORTABLE
        assert not form.storage_note.text()
        combo.setCurrentIndex(combo.findData(storage.USER))
        form.cb_preview.setChecked(False)
        assert not (loc.user / "config.json").exists()
    finally:
        win._quitting = True
        win.close()
    paths.location = storage.Storage.open(loc.local.parent, loc.user)
    saved = app_settings.load()
    assert saved.storage_mode == storage.USER and not saved.preview
    assert Path(saved.out_dir).name == "StreamRec_Recordings"
    assert loc.local / "Recordings" in saved.recording_roots()
