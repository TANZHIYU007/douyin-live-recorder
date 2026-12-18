"""更新源、文件校验、安装事务。所有文件均限于测试目录。"""

import hashlib
import os
import struct
import threading
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from dylive import runtime, update_install as installer, updates


def release():
    def asset(edition):
        name = f"StreamRec-{edition}.exe"
        return {"name": name, "size": 3, "state": "uploaded",
                "digest": "sha256:" + hashlib.sha256(b"new").hexdigest(),
                "browser_download_url": f"{updates.RELEASES}/download/v1.10.0/{name}"}

    return {"tag_name": "v1.10.0", "published_at": "2026-12-01T12:00:00Z", "draft": False,
            "prerelease": False, "body": "- 项目更新", "html_url": "file:///wrong",
            "assets": [asset("Full"), asset("Lite")]}


def test_github_version_and_variant(monkeypatch):
    assert updates.version_key("v1.10.0") > updates.version_key("1.9.9")
    assert updates.version_key("v1.2") == updates.version_key("1.2.0")

    def get(url, **kwargs):
        assert url == updates.LATEST and kwargs["timeout"]
        assert not kwargs["allow_redirects"] and "Authorization" not in kwargs["headers"]
        return nullcontext(SimpleNamespace(status_code=200, json=release))

    monkeypatch.setattr(requests, "get", get)
    for variant in ("Full", "Lite", "source", "other"):
        r = updates.check_github(variant)
        assert r.date == "2026-12-01" and r.page == updates.RELEASES + "/tag/v1.10.0"
        if variant in ("source", "other"):
            assert r.package is None
        else:
            assert r.package.url.endswith(f"StreamRec-{variant}.exe")
    monkeypatch.setattr(runtime, "is_frozen", lambda: True)
    monkeypatch.setattr(updates.paths, "WINDOWS", True)
    monkeypatch.setattr(runtime, "read_footer", lambda: (123, 45, "hash"))
    assert updates.edition() == "Full"
    monkeypatch.setattr(runtime, "read_footer", lambda: None)
    assert updates.edition() == "Lite"


@pytest.mark.parametrize("changes", [{"tag_name": "v1.5.0-beta"}, {"tag_name": "../1.0"},
                                     {"draft": True}, {"prerelease": True}, {"tag_name": None}])
def test_reject_unstable_or_invalid_release(changes):
    with pytest.raises(updates.UpdateError):
        updates.parse_release(release() | changes, "Lite")


@pytest.mark.parametrize("changes", [{"size": 0}, {"size": True}, {"state": "starter"},
                                     {"digest": ""}, {"browser_download_url": "file:///app.exe"},
                                     {"name": "StreamRec-Other.exe"}])
def test_no_download_if_wrong_or_unverified_asset(changes):
    data = release()
    data["assets"][1].update(changes)
    assert updates.parse_release(data, "Lite").package is None


def test_rate_limit_and_redirect(monkeypatch):
    monkeypatch.setattr(requests, "get", lambda *a, **kw:
                        nullcontext(SimpleNamespace(status_code=429)))
    with pytest.raises(updates.UpdateError, match="限制"):
        updates.check_github("Full")
    redirect = SimpleNamespace(is_redirect=True, status_code=302, close=lambda: None,
                               headers={"Location": "https://github.com.example.net/p.exe"})
    monkeypatch.setattr(requests, "get", lambda *a, **kw: redirect)
    with pytest.raises(updates.UpdateError, match="地址"):
        updates._open_download(updates.RELEASES)


def stage(tmp_path, monkeypatch, chunks=(b"n", b"ew"), cancel=None):
    target = tmp_path / "直播 录制.exe"
    target.write_bytes(b"old")
    monkeypatch.setattr(updates, "_open_download", lambda url:
                        nullcontext(SimpleNamespace(iter_content=lambda _: iter(chunks))))
    p = updates.parse_release(release(), "Lite").package
    amounts = []
    path = updates.download(p, target, cancel or threading.Event(),
                            lambda n, speed: amounts.append(n))
    assert amounts[-1] == p.size
    assert path.read_bytes() == b"new" and target.read_bytes() == b"old"
    return target, path, p.sha256


@pytest.mark.parametrize("blocks", [(b"bad",), (b"new!",), (b"ne",)])
def test_reject_and_clean_download(tmp_path, monkeypatch, blocks):
    with pytest.raises(updates.UpdateError):
        stage(tmp_path, monkeypatch, blocks)
    assert [p.read_bytes() for p in tmp_path.iterdir()] == [b"old"]


def test_cancel_and_space(tmp_path, monkeypatch):
    cancel = threading.Event()

    def chunks():
        yield b"n"
        cancel.set()
        yield b"ew"

    with pytest.raises(updates.Cancelled):
        stage(tmp_path, monkeypatch, chunks(), cancel)
    monkeypatch.setattr(updates.shutil, "disk_usage", lambda p: SimpleNamespace(free=0))
    with pytest.raises(updates.UpdateError, match="空间"):
        stage(tmp_path, monkeypatch)
    assert [p.read_bytes() for p in tmp_path.iterdir()] == [b"old"]


@pytest.mark.parametrize("result", ["ok", "failed", "launch-error", "replace-error"])
def test_install_and_rollback(tmp_path, monkeypatch, result):
    target, staged, sha = stage(tmp_path, monkeypatch)
    folder = staged.parent
    original = b"old" + b"payload" + runtime.MAGIC + struct.pack("<Q", 7) + b"0" * 32
    target.write_bytes(original)
    installer.prepare(staged, target, sha)
    assert (folder / installer.HELPER).read_bytes() == b"old"

    def restart(exe, session):
        assert exe.read_bytes() == b"new"
        assert (session / "original.exe").read_bytes() == original
        if result == "launch-error":
            raise OSError("blocked")
        return result == "ok"

    if result == "replace-error":
        rename = Path.rename

        def deny_new(src, dst):
            if src == staged:
                raise PermissionError
            return rename(src, dst)

        monkeypatch.setattr(Path, "rename", deny_new)

    monkeypatch.setattr(installer, "_restart", restart)
    assert installer._install(target, folder, sha) == (result == "ok")
    assert target.read_bytes() == (b"new" if result == "ok" else original)
    installer.cleanup(folder)
    assert not folder.exists()


def test_reverify_and_preserve_backup(tmp_path, monkeypatch):
    target, staged, sha = stage(tmp_path, monkeypatch)
    staged.write_bytes(b"bad")
    with pytest.raises(updates.UpdateError):
        installer.prepare(staged, target, sha)
    assert not installer._install(target, staged.parent, sha)
    assert target.read_bytes() == b"old"
    backup = staged.with_name("original.exe")
    backup.write_bytes(b"keep")
    installer.cleanup(staged.parent)
    assert backup.read_bytes() == b"keep"


def test_helper_constraints_and_restart_environment(tmp_path, monkeypatch):
    target, staged, sha = stage(tmp_path, monkeypatch)
    installer.prepare(staged, target, sha)
    helper = staged.with_name(installer.HELPER)
    monkeypatch.setattr(installer.paths, "WINDOWS", True)
    monkeypatch.setattr(runtime, "is_frozen", lambda: True)
    monkeypatch.setattr(installer.sys, "executable", str(target))
    starts = []
    monkeypatch.setattr(installer.subprocess, "Popen", lambda args, **kw: starts.append((args, kw)))
    installer.handoff(staged, sha)
    assert starts[0][0] == [str(helper), "--apply-update", target.name, sha, str(os.getpid())]
    assert starts[0][1]["env"]["PYINSTALLER_RESET_ENVIRONMENT"] == "1"
    monkeypatch.setattr(installer.sys, "executable", str(helper))
    monkeypatch.setattr(installer, "_wait_for_exit", lambda pid: None)
    assert installer.run_helper(["../escape.exe", sha, "123"]) == 2
    monkeypatch.setattr(installer, "_restart", lambda *args: False)
    assert installer.run_helper([target.name, sha, "123"]) == 1
    assert starts[-1][0] == [str(target)]
    assert starts[-1][1]["env"][installer.FAILED] == "1"
    monkeypatch.setattr(installer.sys, "executable", str(target))
    monkeypatch.setenv(installer.SESSION, staged.parent.name)
    monkeypatch.setenv(installer.FAILED, "1")
    assert installer.acknowledge_start() == (staged.parent, True)
    assert installer.FAILED not in os.environ and (staged.parent / "started").exists()
