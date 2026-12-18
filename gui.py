#!/usr/bin/env python
"""StreamRec —— 图形界面入口。

    python gui.py

打包成 exe 后是 --windowed 模式，没有控制台。启动阶段真出了异常的话，
不做处理就是双击没反应 —— 所以这里兜一层，把 traceback 写进日志文件
并弹个框告诉用户去哪看。
"""

import sys
import traceback
from datetime import datetime
from pathlib import Path

from dylive import APP_NAME


def _crash_log() -> Path:
    from dylive.paths import app_data_dir    # 只依赖标准库，早期导入也安全
    return app_data_dir() / "crash.log"


def _on_uncaught(exc_type, exc, tb, show_dialog: bool = True) -> None:
    if issubclass(exc_type, KeyboardInterrupt):
        return
    text = "".join(traceback.format_exception(exc_type, exc, tb))
    path = _crash_log()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write("\n===== %s =====\n%s" % (datetime.now().isoformat(" ", "seconds"), text))
    except OSError:
        path = None

    sys.stderr.write(text) if sys.stderr else None
    if not show_dialog:
        return
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        # 得留个引用：QApplication 被回收掉的话弹不出对话框
        _app = QApplication.instance() or QApplication([])
        QMessageBox.critical(
            None, f"{APP_NAME} 出错了",
            "%s\n\n详细信息已写入：\n%s" % (str(exc) or exc_type.__name__, path or "（写入失败）"))
    except Exception:       # noqa: BLE001 - 连报错都失败就只能算了
        pass


def _run_selftest() -> int:
    """--selftest：不开主界面，只跑一遍环境检查并把结果显示出来。"""
    from PySide6.QtWidgets import QApplication, QMessageBox

    from dylive.selftest import run as check
    from dylive.paths import set_app_identity
    from dylive.ui.first_run import ensure_runtime
    from dylive.ui.icons import app_icon
    from dylive.ui.theme import stylesheet

    set_app_identity()
    app = QApplication(sys.argv[:1])
    app.setApplicationName(APP_NAME)
    app.setWindowIcon(app_icon())
    app.setStyleSheet(stylesheet())
    # 先把内置运行时准备好，否则自检测的是「还没解压」这个废话
    error = ensure_runtime()
    if error:
        QMessageBox.critical(None, f"{APP_NAME} 环境自检", "运行环境准备失败：\n%s" % error)
        return 1
    ok, text = check()

    box = QMessageBox()
    box.setWindowTitle(f"{APP_NAME} 环境自检")
    box.setIcon(QMessageBox.Information if ok else QMessageBox.Warning)
    box.setText("全部通过，可以正常录制" if ok else "检查出问题了")
    box.setDetailedText(text)
    box.exec()
    return 0 if ok else 1


def _run_selftest_headless(*, offline: bool = False) -> int:
    """无界面自检，供发布流水线验证打包成品。"""
    from dylive import runtime
    from dylive.selftest import run as check

    try:
        runtime.extract()
        runtime.apply_env()
        ok, text = check(include_network=False) if offline else check()
    except Exception:                   # 和正常启动一样，把完整堆栈留在 crash.log
        # 这是给构建/自动诊断用的无界面模式，失败时也不能弹框卡住进程。
        _on_uncaught(*sys.exc_info(), show_dialog=False)
        return 1
    if sys.stdout:
        print(text)
    return 0 if ok else 1


def main() -> int:
    sys.excepthook = _on_uncaught
    try:
        if sys.argv[1:2] == ["--apply-update"]:
            from dylive.update_install import run_helper
            return run_helper(sys.argv[2:])
        from dylive import paths
        paths.configure_storage()
        if "--selftest-headless" in sys.argv:
            return _run_selftest_headless(offline="--offline" in sys.argv)
        if "--selftest" in sys.argv:
            return _run_selftest()
        # --smoke-test-gui 刻意继续走正常启动路径，由 window.main 在界面真正
        # 创建并处理过事件后自动退出。这样能抓到 Qt DLL/平台插件等成品问题。
        from dylive.ui.window import main as run
        return run()
    except Exception:                   # 打包版别再弹 PyInstaller 的英文裸异常框
        _on_uncaught(*sys.exc_info())
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
