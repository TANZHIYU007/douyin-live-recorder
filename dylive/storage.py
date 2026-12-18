"""Windows 单文件版的数据位置。一次运行中只使用一个根目录。"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

PORTABLE = "portable"
USER = "user"
FOLDER = "StreamRec_Data"
RECORDINGS = "Recordings"
MARKER = "storage_mode"
PREFIX = "@data/"


def _probe(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    # os.access 在 Windows 上无法准确判断 ACL 和只读介质。
    with tempfile.NamedTemporaryFile(dir=root, prefix=".streamrec-"):
        pass


def _prepare_portable(root: Path) -> None:
    _probe(root)
    _probe(root / RECORDINGS)


def _write(path: Path, text: str, *, only_new: bool = False) -> None:
    """同目录临时文件。首次导入遇到另一份配置时不可覆盖它。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete=False,
                                     dir=path.parent, prefix=path.name + ".", suffix=".tmp") as fh:
        tmp = Path(fh.name)
        try:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        except OSError:
            fh.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        if only_new:
            if os.name == "nt":
                tmp.rename(path)  # Windows 上目标已存在时抛 FileExistsError
            else:
                os.link(tmp, path)
        else:
            os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def save_config(path: Path, payload: dict, *, only_new: bool = False) -> None:
    _write(path, json.dumps(payload, ensure_ascii=False, indent=2), only_new=only_new)


@dataclass
class Storage:
    local: Path
    user: Path
    active: str
    selected: str
    warning: str = ""

    @classmethod
    def open(cls, program: Path, user: Path) -> "Storage":
        local = program / FOLDER
        marker = local / MARKER
        existing = any((user / name).exists()
                       for name in ("config.json", "processing-queue.json", "chrome-data"))
        mode = USER if existing and not (local / "config.json").exists() else PORTABLE
        try:
            if marker.is_file():
                # 未正常退出时继续使用上次完整的配置，不导入尚未确认的数据。
                stored = marker.read_text(encoding="ascii").strip().partition(">")[0]
                if stored in (USER, PORTABLE):
                    mode = stored
            if mode == PORTABLE:
                _prepare_portable(local)
        except (OSError, UnicodeError):
            return cls(local, user, USER, USER, "程序目录不可写或无法读取，已使用用户目录")
        return cls(local, user, mode, mode)

    def root(self, mode: str) -> Path:
        return self.local if mode == PORTABLE else self.user

    def select(self, mode: str) -> None:
        if mode not in (PORTABLE, USER):
            raise ValueError("未知存储位置")
        if mode == self.selected:
            return
        if mode != self.active:
            if mode == PORTABLE:
                _prepare_portable(self.local)
            else:
                _probe(self.user)
        # 位置选择按 EXE 所在目录保存，多份程序不会相互改变启动方式。
        marker = mode if mode == self.active else f"{self.active}>{mode}"
        _write(self.local / MARKER, marker)
        self.selected = mode

    def finish(self, initial_config: Callable[[], dict]) -> None:
        """正常退出后交接。只给全新的位置写配置，不移动录像、登录信息或队列。"""
        if self.active == self.selected:
            return
        config = self.root(self.selected) / "config.json"
        if not config.exists():
            try:
                save_config(config, initial_config(), only_new=True)
            except FileExistsError:
                pass
        _write(self.local / MARKER, self.selected)


def portable_path(value: str, root: Path | None) -> str:
    """仅把数据目录内的绝对路径转为相对标记。自定义的外部路径保持不变。"""
    if root is not None:
        path = Path(value)
        if path.is_relative_to(root):
            relative = path.relative_to(root)
            if ".." not in relative.parts:
                return PREFIX + relative.as_posix()
    return value


def absolute_path(value: str, root: Path | None) -> str:
    if not isinstance(value, str):
        raise ValueError("无效路径")
    if root is not None and value.startswith(PREFIX):
        relative = Path(value[len(PREFIX):])
        if relative.anchor or ".." in relative.parts:
            raise ValueError("便携路径超出数据目录")
        return str(root / relative)
    return value
