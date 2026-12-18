"""Windows 单文件更新。辅助进程使用当前程序的主程序部分，独立于被替换的 exe。"""

from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from . import paths, runtime
from .updates import CHUNK, UpdateError

HELPER = "StreamRec-Updater.exe"
SESSION = "STREAMREC_UPDATE_SESSION"
FAILED = "STREAMREC_UPDATE_FAILED"


def _folder(path: Path) -> bool:
    return bool(re.fullmatch(r"\.streamrec-update-[a-z0-9_]{8,32}", path.name)
                and path.resolve() == path and not path.is_symlink())


def cleanup(folder: Path) -> None:
    """仅删除本次更新创建的文件。异常时保留未恢复的备份。"""
    if not _folder(folder) or (folder / "original.exe").exists():
        return
    for name in ("package.bin", "started", HELPER):
        try:
            (folder / name).unlink(missing_ok=True)
        except OSError:
            pass
    try:
        folder.rmdir()
    except OSError:
        pass


def _main_size(exe: Path) -> int:
    footer = runtime.read_footer(exe)
    return footer[0] if footer else exe.stat().st_size


def _hash(exe: Path, length: int | None = None) -> str:
    digest = hashlib.sha256()
    with exe.open("rb") as fh:
        while length is None or length > 0:
            block = fh.read(CHUNK if length is None else min(CHUNK, length))
            if not block:
                break
            digest.update(block)
            if length is not None:
                length -= len(block)
    return digest.hexdigest()


def prepare(staged: Path, target: Path, expected: str) -> None:
    """在后台准备辅助进程，仍在运行的主程序此时完全不动。"""
    if not _folder(staged.parent) or staged.parent.parent != target.parent:
        raise UpdateError("更新目录无效，请重新下载")
    if _hash(staged) != expected:
        raise UpdateError("安装包已改变，请重新下载")
    helper = staged.with_name(HELPER)
    helper.unlink(missing_ok=True)
    remaining = _main_size(target)
    with target.open("rb") as src, helper.open("xb") as dst:
        while remaining:
            block = src.read(min(remaining, CHUNK))
            if not block:
                raise UpdateError("无法读取当前程序，请重新下载")
            dst.write(block)
            remaining -= len(block)


def _launch(exe: Path, *args: str, **variables: str) -> subprocess.Popen:
    env = os.environ.copy()
    env.update(variables)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return subprocess.Popen([str(exe), *args], env=env, cwd=exe.parent, **paths.NO_WINDOW)


def handoff(staged: Path, expected: str) -> None:
    """只有主窗口确认可以安全退出后才调用。"""
    target = Path(sys.executable).resolve()
    if not (paths.WINDOWS and runtime.is_frozen() and _folder(staged.parent)
            and staged.parent.parent == target.parent and staged.name == "package.bin"):
        raise UpdateError("当前程序不支持直接更新")
    _launch(staged.with_name(HELPER), "--apply-update", target.name, expected, str(os.getpid()))


def _wait_for_exit(pid: int) -> None:
    """仅等待旧 GUI 进程结束，不请求结束进程的权限。"""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        if ctypes.get_last_error() == 87:  # ERROR_INVALID_PARAMETER，进程已退出
            return
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if kernel.WaitForSingleObject(handle, 120_000) != 0:
            raise TimeoutError("原程序仍在运行，未替换文件")
    finally:
        kernel.CloseHandle(handle)


def _move_when_unlocked(source: Path, dest: Path) -> None:
    # 单文件引导进程会在 GUI 退出后继续短暂持有原程序。不强制结束任何进程。
    deadline = time.monotonic() + 45
    while True:
        try:
            source.rename(dest)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.25)


def _restart(target: Path, folder: Path) -> bool:
    process = _launch(target, **{SESSION: folder.name})
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if (folder / "started").exists():
            return True
        if process.poll() is not None:
            return (folder / "started").exists()
        time.sleep(.25)
    # 正在启动的程序可能在解压完整版运行环境，绝不强杀，保留原文件备份。
    raise TimeoutError("等待新程序启动超时")


def _install(target: Path, folder: Path, expected: str) -> bool:
    staged, backup = folder / "package.bin", folder / "original.exe"
    if backup.exists() or staged.is_symlink() or (folder / "started").exists():
        raise UpdateError("更新目录状态异常")
    _move_when_unlocked(target, backup)
    try:
        staged.rename(target)
        if _hash(target) != expected:
            raise UpdateError("安装包校验失败")
        if not _restart(target, folder):
            raise UpdateError("新程序未能启动")
    except TimeoutError:
        raise
    except (OSError, UpdateError):
        if not staged.exists() and target.exists():
            _move_when_unlocked(target, staged)
        backup.rename(target)
        return False
    backup.unlink()
    return True


def run_helper(args: list[str]) -> int:
    """辅助进程只能更新同目录上一级、与自己主程序字节完全相同的 StreamRec。"""
    helper = Path(sys.executable).resolve()
    folder = helper.parent
    if (not paths.WINDOWS or not runtime.is_frozen() or helper.name != HELPER
            or not _folder(folder) or len(args) != 3):
        return 2
    name, expected, pid = args
    if (not re.fullmatch(r"[^/\\:]+\.exe", name, re.IGNORECASE)
            or not re.fullmatch("[a-f0-9]{64}", expected)
            or not re.fullmatch("[1-9][0-9]{0,9}", pid) or int(pid) > 0xFFFFFFFF):
        return 2
    _wait_for_exit(int(pid))
    target = folder.parent / name
    if target.resolve() != target or not target.is_file():
        return 2
    size = _main_size(target)
    if size != helper.stat().st_size or _hash(target, size) != _hash(helper):
        return 2
    try:
        if _install(target, folder, expected):
            return 0
    except (OSError, UpdateError):
        backup = folder / "original.exe"
        if backup.exists():
            raise UpdateError(f"更新未完成，原程序备份保留在 {backup}") from None
    _launch(target, **{SESSION: folder.name, FAILED: "1"})
    return 1


def acknowledge_start() -> tuple[Path | None, bool]:
    """新窗口已真正创建。通知辅助进程可以删除备份。"""
    session = os.environ.pop(SESSION, "")
    failed = os.environ.pop(FAILED, "") == "1"
    if not session or not runtime.is_frozen() or Path(session).name != session:
        return None, False
    folder = Path(sys.executable).resolve().parent / session
    if not _folder(folder) or not (folder / HELPER).is_file():
        return None, False
    (folder / "started").touch()
    return folder, failed
