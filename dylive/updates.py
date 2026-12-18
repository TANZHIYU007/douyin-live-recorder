"""GitHub 正式版查询与流式下载。网络请求只由后台工作线程发起。"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import requests

from . import __version__, paths, runtime

REPO = "TANZHIYU007/douyin-live-recorder"
RELEASES = f"https://github.com/{REPO}/releases"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
HEADERS = {"User-Agent": f"StreamRec/{__version__}", "Accept": "application/vnd.github+json"}
EDITIONS = {"Full": "完整版", "Lite": "轻量版", "source": "源码版", "other": "应用版"}
MAX_PACKAGE = 2 * 1024**3
CHUNK = 256 * 1024


class UpdateError(Exception):
    """可直接显示在设置卡片上的错误。"""


class Cancelled(UpdateError):
    pass


def edition() -> str:
    if not runtime.is_frozen():
        return "source"
    if not paths.WINDOWS:
        return "other"
    return "Full" if runtime.read_footer() else "Lite"


def version_key(tag: str) -> tuple[int, ...]:
    if not isinstance(tag, str) or not re.fullmatch(r"v?[0-9]{1,6}(?:\.[0-9]{1,6}){1,2}", tag):
        raise UpdateError("无法识别发布版本，请前往 GitHub 查看")
    parts = tuple(map(int, tag.removeprefix("v").split(".")))
    return parts + (0,) * (3 - len(parts))


@dataclass(frozen=True)
class Package:
    url: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Release:
    tag: str
    date: str
    notes: str
    page: str
    package: Package | None = None


def parse_release(data: dict, variant: str) -> Release:
    if (not isinstance(data, dict) or data.get("draft") is not False
            or data.get("prerelease") is not False):
        raise UpdateError("暂未获取到正式版，请稍后再试")
    tag = data.get("tag_name")
    version_key(tag)
    date = str(data.get("published_at") or "")[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        date = ""
    # 页面和附件均由固定仓库、版本、已知文件名构造。说明文字只用于纯文本展示。
    page = f"{RELEASES}/tag/{tag}"
    package = None
    assets = data.get("assets")
    if variant in ("Full", "Lite") and isinstance(assets, list):
        name = f"StreamRec-{variant}.exe"
        url = f"{RELEASES}/download/{tag}/{name}"
        for item in assets:
            if not isinstance(item, dict) or item.get("name") != name:
                continue
            size = item.get("size")
            sha = re.fullmatch(r"sha256:([a-f0-9]{64})", str(item.get("digest")))
            if (sha and type(size) is int and 0 < size <= MAX_PACKAGE
                    and item.get("state") == "uploaded" and item.get("browser_download_url") == url):
                package = Package(url, size, sha[1])
            break
    return Release(tag, date, str(data.get("body") or "")[:16384], page, package)


def check_github(variant: str) -> Release:
    try:
        with requests.get(LATEST, headers=HEADERS, timeout=(4, 8), allow_redirects=False) as res:
            if res.status_code in (403, 429):
                raise UpdateError("GitHub 暂时限制了请求，请稍后再试")
            if res.status_code != 200:
                raise UpdateError(f"GitHub 返回 {res.status_code}，请稍后再试")
            return parse_release(res.json(), variant)
    except (requests.RequestException, ValueError) as exc:
        raise UpdateError("无法获取版本信息，请检查网络后重试") from exc


def _open_download(url: str) -> requests.Response:
    for _ in range(5):
        parts = urlsplit(url)
        if parts.scheme != "https" or parts.netloc not in (
            "github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com",
            "github-releases.githubusercontent.com",
        ):
            raise UpdateError("下载地址异常，已停止更新")
        res = requests.get(url, headers={"User-Agent": HEADERS["User-Agent"]},
                           stream=True, timeout=(6, 15), allow_redirects=False)
        if res.status_code == 200:
            return res
        res.close()
        if not res.is_redirect:
            break
        url = res.headers["Location"]
    raise UpdateError("GitHub 下载暂不可用，请稍后重试")


def download(package: Package, target: Path, cancel: threading.Event,
             progress: Callable[[int, float], None]) -> Path:
    """与原程序同卷，校验完成前始终用不可执行的临时文件名。"""
    folder = None
    try:
        if cancel.is_set():
            raise Cancelled("已取消下载")
        footer = runtime.read_footer(target)
        helper_size = footer[0] if footer else target.stat().st_size
        if shutil.disk_usage(target.parent).free < package.size + helper_size + 64 * 1024**2:
            raise UpdateError("程序所在磁盘空间不足，请清理后重试")
        folder = Path(tempfile.mkdtemp(prefix=".streamrec-update-", dir=target.parent))
        partial = folder / "download.part"
        digest = hashlib.sha256()
        total = last_bytes = 0
        last = time.monotonic()
        with _open_download(package.url) as res, partial.open("xb") as out:
            for block in res.iter_content(CHUNK):
                if cancel.is_set():
                    raise Cancelled("已取消下载")
                total += len(block)
                if total > package.size:
                    raise UpdateError("下载大小异常，已停止更新")
                out.write(block)
                digest.update(block)
                now = time.monotonic()
                if now - last >= .25 or total == package.size:
                    progress(total, (total - last_bytes) / max(.01, now - last))
                    last, last_bytes = now, total
            out.flush()
            os.fsync(out.fileno())
        if cancel.is_set():
            raise Cancelled("已取消下载")
        if total != package.size or digest.hexdigest() != package.sha256:
            raise UpdateError("安装包校验失败，请重新下载")
        staged = folder / "package.bin"
        partial.rename(staged)
        folder = None
        return staged
    except requests.RequestException as exc:
        raise UpdateError("下载中断，请检查网络后重试") from exc
    except PermissionError as exc:
        raise UpdateError("程序目录不可写，请前往 GitHub 手动下载") from exc
    except OSError as exc:
        raise UpdateError("无法保存安装包，请检查磁盘空间和目录权限") from exc
    finally:
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)
