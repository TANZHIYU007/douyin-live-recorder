"""主窗口中的录像库、处理队列与弹幕搜索。"""

from __future__ import annotations

import threading
import time
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHeaderView,
                               QHBoxLayout, QLabel, QLineEdit, QMessageBox,
                               QPushButton, QTabWidget, QTableWidget,
                               QTableWidgetItem, QVBoxLayout, QWidget)

from .. import paths, subtitle
from ..library import RecordingSession, recording_prefix, scan_library
from ..processing import (COMPLETED, FAILED, PENDING, RUNNING, PostProcessQueue,
                          ProcessingTask)
from ..profiles import clean_recording
from ..replay import read_metadata, saved_offsets, search_sessions
from ..utils import clock
from ..utils import human_size
from .theme import HEADER_HEIGHT, TABLE_ROW_HEIGHT


class _Bridge(QObject):
    scanned = Signal(object)
    searched = Signal(int, object, str)


class RecordingLibraryPage(QWidget):
    def __init__(self, settings, queue: PostProcessQueue, parent=None):
        super().__init__(parent)
        self.settings = settings
        self.queue = queue
        self.sessions: dict[str, RecordingSession] = {}
        self._scanning = False
        self._rescan_requested = False
        self._closed = False
        self._search_generation = 0
        self._search_cancel = threading.Event()
        self._search_hits = []
        self._compact_tables = False
        self._finished_tasks = self._finished_versions(queue.snapshot())
        self._bridge = _Bridge()
        self._bridge.scanned.connect(self._on_scanned)
        self._bridge.searched.connect(self._on_searched)

        self._build()
        self._connect()

        self.timer = QTimer(self, interval=800)
        self.timer.timeout.connect(self._refresh_queue)

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 18, 20, 18)
        outer.setSpacing(15)

        self.toolbar = QWidget()
        top = QHBoxLayout(self.toolbar)
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(10)
        top.addStretch(1)
        self.open_root_btn = QPushButton("打开目录")
        self.open_root_btn.setObjectName("ghost")
        self.open_root_btn.setToolTip("打开默认录制目录。")
        self.refresh_btn = QPushButton("刷新")
        self.refresh_btn.setObjectName("ghost")
        self.refresh_btn.setMinimumWidth(92)
        self.open_root_btn.setFixedHeight(HEADER_HEIGHT)
        self.refresh_btn.setFixedHeight(HEADER_HEIGHT)
        top.addWidget(self.open_root_btn)
        top.addWidget(self.refresh_btn)

        self.tabs = QTabWidget()
        for page, name in (
            (self._build_library_tab(), "录像"),
            (self._build_queue_tab(), "处理队列"),
            (self._build_search_tab(), "弹幕搜索"),
        ):
            self.tabs.addTab(page, name)
        outer.addWidget(self.tabs, 1)

    def _build_library_tab(self) -> QWidget:
        page = QFrame()
        page.setObjectName("card")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(12)

        tools = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索主播、标题或文件名")
        self.search.setClearButtonEnabled(True)
        self.count = QLabel("正在扫描…")
        self.count.setObjectName("hint")
        tools.addWidget(self.search, 1)
        tools.addWidget(self.count)
        lay.addLayout(tools)

        self.library_table = QTableWidget(0, 6)
        self.library_table.setHorizontalHeaderLabels(
            ["录制时间", "主播", "标题", "文件", "总大小", "处理状态"])
        self._prepare_table(self.library_table)
        header = self.library_table.horizontalHeader()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Interactive)
        self._streamer_width = max(168, self.library_table.fontMetrics().horizontalAdvance("宽" * 10) + 24)
        header.resizeSection(1, self._streamer_width)
        header.setSectionResizeMode(2, QHeaderView.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(5, QHeaderView.ResizeToContents)
        lay.addWidget(self.library_table, 1)

        self.session_summary = QLabel()
        self.session_summary.setObjectName("hint")
        self.session_summary.setWordWrap(True)
        self.session_summary.hide()
        lay.addWidget(self.session_summary)

        actions = QHBoxLayout()
        self.play_btn = QPushButton("外部播放")
        self.replay_btn = QPushButton("同步回放")
        self.replay_btn.setToolTip("把这场录制的画面和弹幕同步播放。")
        self.open_session_btn = QPushButton("所在目录")
        self.queue_btn = QPushButton("封装字幕")
        self.queue_btn.setToolTip("将这场录像加入弹幕字幕处理队列。")
        self.replay_btn.setObjectName("primary")
        actions.addWidget(self.open_session_btn)
        actions.addWidget(self.play_btn)
        actions.addStretch(1)
        actions.addWidget(self.queue_btn)
        actions.addWidget(self.replay_btn)
        lay.addLayout(actions)
        return page

    def _build_search_tab(self) -> QWidget:
        page = QFrame()
        page.setObjectName("card")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(12)
        tools = QHBoxLayout()
        self.danmaku_query = QLineEdit()
        self.danmaku_query.setPlaceholderText("在所有录像中搜索弹幕内容或用户名")
        self.danmaku_query.setClearButtonEnabled(True)
        self.danmaku_search_btn = QPushButton("搜索")
        self.danmaku_search_btn.setObjectName("primary")
        self.danmaku_cancel_btn = QPushButton("取消搜索")
        self.danmaku_cancel_btn.setEnabled(False)
        tools.addWidget(self.danmaku_query, 1)
        tools.addWidget(self.danmaku_search_btn)
        tools.addWidget(self.danmaku_cancel_btn)
        layout.addLayout(tools)
        self.danmaku_hint = QLabel()
        self.danmaku_hint.hide()
        self.danmaku_hint.setWordWrap(True)
        self.danmaku_hint.setObjectName("hint")
        layout.addWidget(self.danmaku_hint)
        self.danmaku_results = QTableWidget(0, 5)
        self.danmaku_results.setHorizontalHeaderLabels(["主播", "场次", "场内时间", "用户", "内容"])
        self._prepare_table(self.danmaku_results)
        header = self.danmaku_results.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Interactive)
        for col, width in enumerate((102, 140, 82, 106)):
            header.resizeSection(col, width)
        header.setSectionResizeMode(4, QHeaderView.Stretch)
        layout.addWidget(self.danmaku_results, 1)
        self.danmaku_search_btn.clicked.connect(self._search_danmaku)
        self.danmaku_query.returnPressed.connect(self._search_danmaku)
        self.danmaku_cancel_btn.clicked.connect(self._cancel_search)
        self.danmaku_results.itemDoubleClicked.connect(self._replay_hit)
        return page

    def _set_search_status(self, text: str) -> None:
        self.danmaku_hint.setText(text)
        self.danmaku_hint.setVisible(bool(text))

    def _search_danmaku(self) -> None:
        if self._scanning:
            self._set_search_status("请等录像目录扫描完成后再搜索。")
            return
        query = self.danmaku_query.text().strip()
        if not query:
            self._set_search_status("请输入弹幕内容或用户名。")
            return
        self._search_cancel.set()
        self._search_cancel = threading.Event()
        self._search_generation += 1
        self._search_hits = []
        self.danmaku_results.setRowCount(0)
        self._set_search_status("正在搜索…")
        self.danmaku_cancel_btn.setEnabled(True)
        reporter, cancel = self._bridge, self._search_cancel
        generation, sessions = self._search_generation, list(self.sessions.values())

        def work():
            hits, note = search_sessions(sessions, query, cancel)
            if not cancel.is_set():
                reporter.searched.emit(generation, hits, note)

        threading.Thread(target=work, name="danmaku-search", daemon=True).start()

    def _cancel_search(self) -> None:
        self._search_cancel.set()
        self._search_generation += 1
        self.danmaku_cancel_btn.setEnabled(False)
        self._set_search_status("已取消搜索")

    def _on_searched(self, generation, hits, note) -> None:
        if self._closed or generation != self._search_generation:
            return
        self.danmaku_cancel_btn.setEnabled(False)
        self._search_hits = hits
        self.danmaku_results.setRowCount(len(hits))
        for row, (session, event) in enumerate(hits):
            for col, value in enumerate((session.streamer, session.prefix.name,
                                         clock(event.offset), event.user, event.content)):
                item = QTableWidgetItem(value)
                item.setToolTip(value)
                self.danmaku_results.setItem(row, col, item)
        self._set_search_status(note)

    def _replay_hit(self, item) -> None:
        if 0 <= item.row() < len(self._search_hits):
            session, event = self._search_hits[item.row()]
            self._show_replay(session, event.offset)

    def _replay(self) -> None:
        session = self._selected_session()
        if session:
            self._show_replay(session)

    def _show_replay(self, session, offset=None) -> None:
        from .replay import ReplayDialog
        ReplayDialog(session, self.queue.latest_for(session.prefix), self,
                     seek_offset=offset).exec()

    def _build_queue_tab(self) -> QWidget:
        page = QFrame()
        page.setObjectName("card")
        lay = QVBoxLayout(page)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(12)

        self.queue_table = QTableWidget(0, 5)
        self.queue_table.setHorizontalHeaderLabels(
            ["加入时间", "录像", "状态", "进度", "尝试次数"])
        self._prepare_table(self.queue_table)
        header = self.queue_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeToContents)
        lay.addWidget(self.queue_table, 1)

        actions = QHBoxLayout()
        self.retry_btn = QPushButton("重试失败任务")
        self.clear_btn = QPushButton("清除已完成记录")
        actions.addWidget(self.retry_btn)
        actions.addWidget(self.clear_btn)
        actions.addStretch(1)
        lay.addLayout(actions)
        return page

    @staticmethod
    def _prepare_table(table: QTableWidget) -> None:
        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectRows)
        table.setSelectionMode(QAbstractItemView.SingleSelection)
        table.setAlternatingRowColors(True)
        table.setWordWrap(True)
        table.setTextElideMode(Qt.ElideNone)
        rows = table.verticalHeader()
        rows.hide()
        rows.setMinimumSectionSize(TABLE_ROW_HEIGHT)
        rows.setSectionResizeMode(QHeaderView.ResizeToContents)
        table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        table.setShowGrid(False)

    def _connect(self) -> None:
        self.refresh_btn.clicked.connect(self.refresh)
        self.open_root_btn.clicked.connect(self._open_root)
        self.search.textChanged.connect(self._render_sessions)
        self.library_table.itemSelectionChanged.connect(self._sync_buttons)
        self.library_table.itemDoubleClicked.connect(lambda _item: self._replay())
        self.play_btn.clicked.connect(self._play)
        self.replay_btn.clicked.connect(self._replay)
        self.open_session_btn.clicked.connect(self._open_session)
        self.queue_btn.clicked.connect(self._enqueue)
        self.retry_btn.clicked.connect(self._retry)
        self.clear_btn.clicked.connect(self._clear_finished)

    def refresh(self) -> None:
        if self._closed:
            return
        if self._scanning:
            self._rescan_requested = True
            return
        self._scanning = True
        self.refresh_btn.setEnabled(False)
        self.refresh_btn.setText("扫描中…")
        roots = self.settings.recording_roots()
        self.danmaku_search_btn.setEnabled(False)
        bridge = self._bridge

        def scan():
            sessions = {s.key: s for root in roots for s in scan_library(root)}
            bridge.scanned.emit(sorted(sessions.values(), key=lambda s: s.recorded_at, reverse=True))

        threading.Thread(target=scan, name="library-scan", daemon=True).start()

    def _on_scanned(self, sessions: list[RecordingSession]) -> None:
        self._scanning = False
        if self._closed:
            return
        self.sessions = {session.key: session for session in sessions}
        self.refresh_btn.setEnabled(True)
        self.refresh_btn.setText("刷新")
        self.danmaku_search_btn.setEnabled(True)
        self._render_sessions()
        # 扫描过程中完成的任务可能不在这份快照里，需要再扫一次。
        if self._rescan_requested:
            self._rescan_requested = False
            self.refresh()
        self._refresh_queue()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._closed:
            self.timer.start()
            self.refresh()

    def hideEvent(self, event) -> None:
        self.timer.stop()
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        compact = event.size().width() < 760
        if compact == self._compact_tables:
            return
        self._compact_tables = compact
        header = self.library_table.horizontalHeader()
        if compact:
            self._streamer_width = header.sectionSize(1)
        for column in (3, 4, 5):
            self.library_table.setColumnHidden(column, compact)
        header.setSectionResizeMode(0, QHeaderView.Fixed if compact else QHeaderView.ResizeToContents)
        if compact:
            metrics = self.library_table.fontMetrics()
            header.resizeSection(0, metrics.horizontalAdvance("2000-12-31") + 24)
            header.resizeSection(1, metrics.horizontalAdvance("宽" * 8) + 24)
        else:
            header.resizeSection(1, self._streamer_width)
        search_header = self.danmaku_results.horizontalHeader()
        widths = (88, 122, 82, 88) if compact else (102, 140, 82, 106)
        for column, width in enumerate(widths):
            search_header.resizeSection(column, width)
        self._sync_buttons()

    def closeEvent(self, event) -> None:
        self.shutdown()
        super().closeEvent(event)

    def shutdown(self) -> None:
        self._closed = True
        self._search_cancel.set()
        self.timer.stop()

    def _render_sessions(self) -> None:
        selected_row = self.library_table.currentRow()
        selected_item = self.library_table.item(selected_row, 0) if selected_row >= 0 else None
        selected_key = selected_item.data(Qt.UserRole) if selected_item else None
        query = self.search.text().strip().casefold()
        rows = [session for session in self.sessions.values()
                if not query or query in ("%s %s %s" % (
                    session.streamer, session.title, session.prefix.name)).casefold()]
        self.library_table.setRowCount(len(rows))
        for row, session in enumerate(rows):
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(session.recorded_at))
            file_text = self._file_summary(session)
            values = [when, session.streamer, session.title, file_text,
                      human_size(session.total_bytes), self._session_status(session)]
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setData(Qt.UserRole, session.key)
                item.setToolTip(session.prefix.name if col in (0, 2) else value)
                self.library_table.setItem(row, col, item)
        self.count.setText("%d 场录像" % len(rows))
        if rows:
            self.library_table.selectRow(next((i for i, session in enumerate(rows)
                                               if session.key == selected_key), 0))
        self._sync_buttons()

    @staticmethod
    def _file_summary(session: RecordingSession) -> str:
        video = f"{len(session.videos)} 视频"
        return f"{video} · 弹幕" if session.jsonl else video

    def _session_status(self, session: RecordingSession) -> str:
        task = self.queue.latest_for(session.prefix)
        if task:
            return {
                PENDING: "等待处理",
                RUNNING: "处理中",
                COMPLETED: "处理完成",
                FAILED: "处理失败",
            }.get(task.status, task.status)
        if not session.videos:
            return "没有视频"
        if not session.jsonl:
            return "没有弹幕记录"
        return "可处理"

    def _selected_session(self) -> RecordingSession | None:
        row = self.library_table.currentRow()
        item = self.library_table.item(row, 0) if row >= 0 else None
        return self.sessions.get(item.data(Qt.UserRole)) if item else None

    def _sync_buttons(self) -> None:
        session = self._selected_session()
        self.play_btn.setEnabled(bool(session and session.videos))
        self.replay_btn.setEnabled(bool(session and (session.videos or session.jsonl)))
        self.open_session_btn.setEnabled(session is not None)
        self.queue_btn.setEnabled(bool(session and session.jsonl and session.videos))
        show_summary = self._compact_tables and session is not None
        if show_summary:
            self.session_summary.setText("  ·  ".join((self._file_summary(session),
                                                       human_size(session.total_bytes),
                                                       self._session_status(session))))
        self.session_summary.setVisible(show_summary)

    def _open_root(self) -> None:
        root = Path(self.settings.out_dir)
        root.mkdir(parents=True, exist_ok=True)
        paths.open_in_file_manager(root)

    def _open_session(self) -> None:
        session = self._selected_session()
        if session:
            paths.open_in_file_manager(session.folder)

    def _play(self) -> None:
        session = self._selected_session()
        if not session or not session.videos:
            return
        # 文件可能刚被后台替换，下一轮扫描尚未送达；播放前按当前目录重新找。
        videos = subtitle.find_videos(session.prefix) + list(session.videos)
        current = next((path for path in videos
                        if recording_prefix(path) == session.prefix and path.is_file()), None)
        if current is None:
            self.refresh()
            QMessageBox.information(self, "StreamRec", "录像文件已移动或删除，正在刷新录像库。")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(current.resolve())))

    def _enqueue(self) -> None:
        session = self._selected_session()
        if not session or session.jsonl is None:
            return
        videos = [p for p in subtitle.find_videos(session.prefix)
                  if recording_prefix(p) == session.prefix]
        metadata = read_metadata(session.prefix)
        settings = replace(self.settings, **clean_recording(metadata.get("recording")))
        try:
            task = self.queue.enqueue_subtitles(
                session.prefix,
                session.jsonl,
                videos,
                saved_offsets(session.prefix, videos, self.queue.latest_for(session.prefix)),
                style=subtitle.Style.from_options(settings),
                replace=settings.subtitle_replace,
            )
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "StreamRec", str(exc))
            return
        self.tabs.setCurrentIndex(1)
        self._refresh_queue(select_id=task.id)

    def _refresh_queue(self, select_id: str = "") -> None:
        if self._closed:
            return
        tasks = list(reversed(self.queue.snapshot()))
        finished = self._finished_versions(tasks)
        files_changed = any(self._finished_tasks.get(key) != value
                            for key, value in finished.items())
        self._finished_tasks = finished
        if files_changed:
            self.refresh()
        selected = select_id or self._selected_task_id()
        self.queue_table.setRowCount(len(tasks))
        for row, task in enumerate(tasks):
            values = self._task_values(task)
            for col, value in enumerate(values):
                item = QTableWidgetItem(value)
                if col == 0:
                    item.setData(Qt.UserRole, task.id)
                if task.error:
                    item.setToolTip(task.error)
                self.queue_table.setItem(row, col, item)
            if task.id == selected:
                self.queue_table.selectRow(row)

        # 队列状态变了，录像库最后一列也跟着变，不用用户手动刷新。
        for row in range(self.library_table.rowCount()):
            item = self.library_table.item(row, 0)
            session = self.sessions.get(item.data(Qt.UserRole)) if item else None
            if session:
                self.library_table.item(row, 5).setText(self._session_status(session))

    @staticmethod
    def _finished_versions(tasks: list[ProcessingTask]) -> dict[str, tuple]:
        return {task.id: (task.status, task.attempts, task.updated_at)
                for task in tasks if task.status in {COMPLETED, FAILED}}

    @staticmethod
    def _task_values(task: ProcessingTask) -> list[str]:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(task.created_at))
        name = Path(task.session_prefix).name
        state = {PENDING: "等待", RUNNING: "处理中", COMPLETED: "完成",
                 FAILED: "失败"}.get(task.status, task.status)
        progress = task.error if task.status == FAILED else task.message
        return [when, name, state, progress, str(task.attempts)]

    def _selected_task_id(self) -> str:
        row = self.queue_table.currentRow()
        item = self.queue_table.item(row, 0) if row >= 0 else None
        return str(item.data(Qt.UserRole)) if item else ""

    def _retry(self) -> None:
        task_id = self._selected_task_id()
        if not task_id or not self.queue.retry(task_id):
            QMessageBox.information(self, "StreamRec", "请选择一个处理失败的任务。")
            return
        self._refresh_queue(select_id=task_id)

    def _clear_finished(self) -> None:
        removed = self.queue.clear_finished()
        self._refresh_queue()
        if not removed:
            QMessageBox.information(self, "StreamRec", "目前没有可以清除的已完成记录。")
