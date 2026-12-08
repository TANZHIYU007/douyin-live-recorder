"""配置落盘与设置对话框。

配置里存着监测列表 —— 一个守候型工具最不能丢的就是它。
"""

import json
import os
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6", reason="没装 PySide6，跳过界面相关用例")

from dylive.recorder import Options                        # noqa: E402
from dylive.ui.settings import AppSettings                 # noqa: E402


@pytest.fixture
def conf(tmp_path, monkeypatch):
    """把配置路径挪到临时目录，别动用户真实的 config.json。"""
    path = tmp_path / "config.json"
    monkeypatch.setattr("dylive.ui.settings.config_path", lambda: path)
    return path


def test_存了再读回来是同一份(conf):
    s = AppSettings()
    s.rooms = ["123456789", "987654321"]
    s.subtitle_delay = 4.5
    s.quality = "FULL_HD1"
    s.preview = False
    s.danmaku_preview = True
    s.save()

    back = AppSettings.load()
    assert back.rooms == ["123456789", "987654321"]
    assert back.subtitle_delay == 4.5
    assert back.quality == "FULL_HD1"
    assert not back.preview and back.danmaku_preview


def test_没有配置文件时用默认值(conf):
    s = AppSettings.load()
    assert s.rooms == []
    assert s.subtitle_delay == 0.0
    assert s.out_dir                     # __post_init__ 会填一个默认输出目录


def test_旧版本残留的字段被忽略(conf):
    conf.write_text(json.dumps({"rooms": ["1"], "早就删掉的选项": True, "preview": False}),
                    encoding="utf-8")
    loaded = AppSettings.load()
    assert loaded.rooms == ["1"]
    assert not loaded.preview and loaded.danmaku_preview


def test_旧的默认目录仍能查阅且新录像使用新路径(conf, monkeypatch):
    from dylive import paths, runtime

    monkeypatch.setattr(paths, "videos_dir", lambda: conf.parent)
    monkeypatch.setattr(runtime, "is_frozen", lambda: True)
    old = paths.legacy_recordings_dir()
    old.mkdir()
    (old / "previous.mp4").write_bytes(b"old recording")
    assert runtime.default_output_dir() == paths.recordings_dir()

    conf.write_text(json.dumps({
        "out_dir": str(old),
        "minimize_to_tray": True,
        "room_profiles": {"123": {"out_dir": str(old)}, "456": {"out_dir": str(conf.parent / "custom")}},
    }), encoding="utf-8")
    settings = AppSettings.load()
    assert settings.out_dir == str(paths.recordings_dir())
    assert settings.effective_for("123").out_dir == settings.out_dir
    assert settings.effective_for("456").out_dir == str(conf.parent / "custom")
    assert old.resolve() in settings.recording_roots() and (old / "previous.mp4").is_file()
    assert settings.ask_on_close and settings.close_action == "minimize"


def test_配置坏掉时不崩但会退回默认值(conf):
    """这正是配置需要原子写入的理由：写到一半断电，房间列表就全没了。"""
    conf.write_text("{这不是 json", encoding="utf-8")
    s = AppSettings.load()
    assert s.rooms == []


@pytest.mark.parametrize("content", ["null", "[]", '"不是对象"'])
def test_合法_json_但不是配置对象时退回默认值(conf, content):
    conf.write_text(content, encoding="utf-8")
    assert AppSettings.load().rooms == []


def test_错误类型字段被忽略而有效字段保留(conf):
    conf.write_text(json.dumps({
        "rooms": "不应该是字符串",
        "segment_minutes": "会让 Qt 崩溃",
        "subtitle_duration": 8,
        "quality": "HD1",
    }), encoding="utf-8")

    settings = AppSettings.load()
    assert settings.rooms == []
    assert settings.segment_minutes == 0
    assert settings.subtitle_duration == 8.0
    assert settings.quality == "HD1"


def test_保存中断不会破坏原配置(conf, monkeypatch):
    original = AppSettings(rooms=["123"])
    original.save()
    before = conf.read_bytes()

    monkeypatch.setattr(os, "replace",
                        lambda *_: (_ for _ in ()).throw(OSError("模拟断电")))
    AppSettings(rooms=["456"]).save()

    assert conf.read_bytes() == before
    assert not list(conf.parent.glob("config.json.*.tmp"))


def test_延迟补偿默认不开():
    """默认 0 —— 不同网络环境下的拉流延迟不一样，不能替用户拍板。"""
    assert AppSettings().subtitle_delay == 0.0
    assert Options(target="1").subtitle_delay == 0.0


def test_设置表单能建起来且带上延迟补偿(qapp):
    from dylive.ui.settings import SettingsForm

    s = AppSettings()
    s.subtitle_delay = 3.5
    dialog = SettingsForm(s)

    assert dialog.sub_delay.value() == 3.5
    dialog.sub_delay.setValue(6.0)
    dialog.apply_to(s)
    assert s.subtitle_delay == 6.0


def test_主题设置统一放在设置页面(qapp):
    from dylive.ui.settings import SettingsForm

    settings = AppSettings(theme="light")
    dialog = SettingsForm(settings)
    dialog.theme_mode.setCurrentIndex(1)
    dialog.apply_to(settings)

    assert settings.theme == "dark"
    dialog.theme_mode.setCurrentIndex(dialog.theme_mode.findData("system"))
    dialog.apply_to(settings)
    assert settings.theme == "system"
    assert dialog.environment_check.text() == "立即检查"


def test_环境检查结果会回写设置页面(qapp, monkeypatch):
    from dylive.ui import settings as settings_mod

    shown = []
    monkeypatch.setattr(settings_mod.QMessageBox, "information",
                        lambda *args: shown.append(args[-1]))
    dialog = settings_mod.SettingsForm(AppSettings())
    dialog.show()
    dialog._environment_checked(True, "四项全部通过")

    assert "正常" in dialog.environment_status.text()
    assert dialog.environment_check.text() == "重新检查"
    assert shown == ["四项全部通过"]
    dialog.close()


def test_关掉自动封装时延迟补偿一起变灰(qapp):
    from dylive.ui.settings import SettingsForm

    s = AppSettings()
    s.embed_subtitle = False
    dialog = SettingsForm(s)
    assert dialog.sub_delay.isEnabled() is False

    dialog.cb_embed.setChecked(True)
    assert dialog.sub_delay.isEnabled() is True


def test_事件类型一个都不勾时回落到默认(qapp):
    """一条都不记录等于白录，界面上不该允许出现这种状态。"""
    from dylive.ui.settings import SettingsForm

    s = AppSettings()
    dialog = SettingsForm(s)
    for box in dialog.kind_boxes.values():
        box.setChecked(False)
    dialog.apply_to(s)
    assert s.kinds                       # 非空


@pytest.mark.parametrize("flip", [False, True])
def test_dialog_roundtrip_preserves_every_setting(qapp, flip):
    from dylive.ui.settings import SettingsForm

    values = asdict(AppSettings())
    values.update(out_dir="custom-output", quality="HD1", container="ts",
                  segment_minutes=12, kinds=["chat", "gift"], preview_width=960,
                  preview_fps=10, subtitle_style="scroll", subtitle_size=32,
                  subtitle_duration=8.0, subtitle_reserve=0.2, subtitle_delay=-1.5,
                  rooms=["123", "456"], theme="dark")
    if flip:
        values = {k: not v if isinstance(v, bool) else v for k, v in values.items()}
    source = AppSettings(**values)
    target = AppSettings(rooms=list(source.rooms))
    dialog = SettingsForm(source)
    dialog.apply_to(target)
    assert asdict(target) == values
    dialog.close()


def test_gui_options_keep_units_and_hidden_defaults(qapp):
    from dylive.ui.window import MainWindow

    settings = AppSettings(out_dir="custom", segment_minutes=12, headful=True,
                           kinds=["gift"], embed_subtitle=False)
    opts = MainWindow._make_options(SimpleNamespace(settings=settings), "456")
    assert opts == Options(target="456", out_dir=Path("custom"), segment_seconds=720,
                           headless=False, kinds=("gift",), show_console=False, watch=True)
