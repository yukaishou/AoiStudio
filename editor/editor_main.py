import os
import shutil
import sys
import threading
import time
import traceback
import webbrowser
import logging
import logging.handlers
import html
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QTreeView, QListView,
    QSplitter, QMenu, QInputDialog, QFileDialog,
    QMessageBox, QWidget, QVBoxLayout, QHBoxLayout, QFileSystemModel, QLabel,
    QTabWidget, QTextEdit, QScrollArea, QPushButton, QSlider, QAbstractItemView, QStyle, QListWidgetItem, QListWidget,
    QFrame, QComboBox
)
from PySide6.QtCore import Qt, QMimeData, QPoint, QDir, QFileInfo, QUrl, QSize, QTimer, QObject, Signal
from PySide6.QtGui import QIcon, QPixmap, QAction, QBrush, QShortcut, QKeySequence, QGuiApplication, QFont
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput

from common import AoiStudioCrasher
from common import check_game_file_full
import json

from editor.editor_recent_files_widget import RecentFilesWidget
from editor import editor_dialog
from editor import editor_script
from editor import editor_project_settings
from editor import tool_id_builder
from editor import editor_character
from editor import editor_main_menu_settings
from editor import editor_doc_view
from editor import editor_python_edit
from editor import editor_package_importer
import subprocess
from editor import editor_animation
from editor import editor_scene
from editor import editor_scene_graph
from editor import editor_plugin_manager
from editor import editor_plugin_host
from editor.package import abt_gui
from editor import editor_dialog_loading
from editor import dialog_dsl_editor
import pygame
import zipfile


# ============================================================
#  日志系统
# ============================================================
class LogEmitter(QObject):
    """跨线程日志信号发射器（由 UI 线程的 LogPanel 接收）。"""
    log_signal = Signal(str, int)  # (格式化后的消息, levelno)


log_emitter = LogEmitter()


class QtLogHandler(logging.Handler):
    """把 logging 记录转成 Qt Signal 推送到 UI。"""

    def __init__(self):
        super().__init__()
        self.setFormatter(logging.Formatter(
            "%(asctime)s [%(levelname)s] %(message)s",
            datefmt="%H:%M:%S",
        ))

    def emit(self, record):
        try:
            msg = self.format(record)
            log_emitter.log_signal.emit(msg, record.levelno)
        except Exception:
            self.handleError(record)


def setup_logger():
    """配置全局日志：文件（轮转）+ Qt UI 双通道。"""
    log_dir = "caches/logs"
    try:
        os.makedirs(log_dir, exist_ok=True)
    except Exception:
        pass

    log_file = os.path.join(log_dir, "editor.log")

    logger = logging.getLogger("AoiStudio")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False  # 不向 root logger 冒泡，避免重复输出

    if logger.handlers:  # 已经配置过
        return logger

    # 文件日志（轮转）
    try:
        fh = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
        ))
        logger.addHandler(fh)
    except Exception:
        traceback.print_exc()

    # UI 日志
    qh = QtLogHandler()
    qh.setLevel(logging.DEBUG)
    logger.addHandler(qh)

    return logger


logger = setup_logger()


# -------------------------- 主题QSS样式 --------------------------
LIGHT_THEME_QSS = """
QMainWindow, QWidget{
    background-color: #f0f0f0;
    color:#191919;
}
QMenuBar{
    background-color:#e8e8e8;
}
QMenuBar::item{
    padding:4px 12px;
}
QMenuBar::item:selected{
    background-color:#d0d0d0;
}
QMenu{
    background-color:#ffffff;
    border:1px solid #aaaaaa;
}
QMenu::item:selected{
    background-color:#b8d4f0;
}
QTabWidget::pane{
    border:1px solid #aaaaaa;
}
QTabBar::tab{
    background:#e0e0e0;
    padding:6px 12px;
    border:1px solid #aaaaaa;
    border-bottom:none;
}
QTabBar::tab:selected{
    background:#f0f0f0;
}
QTreeView,QListView,QTextEdit{
    background:#ffffff;
    border:1px solid #aaaaaa;
}
QTreeView::viewport {
    background:#ffffff;
}
QListView::viewport {
    background:#ffffff;
}
QTreeView::item, QListView::item{
    background:#ffffff;
}
QTreeView::item:selected, QListView::item:selected{
    background:#b8d4f0;
    color:#000000;
}
QPushButton{
    padding:5px 12px;
    border:1px solid #999999;
    border-radius:2px;
    background:#f7f7f7;
}
QPushButton:hover{
    background:#e4e4e4;
}
QSlider::groove:horizontal{
    height:6px;
    background:#cccccc;
    border-radius:3px;
}
QSlider::handle:horizontal{
    width:14px;
    margin:-4px 0;
    background:#777777;
    border-radius:7px;
}
#PathBarLabel{
    background-color:#e8e8e8;
    border-bottom:1px solid #aaaaaa;
}
"""

DARK_THEME_QSS = """
QMainWindow, QWidget{
    background-color: #2c2c2c;
    color:#dddddd;
}
QMenuBar{
    background-color:#383838;
}
QMenuBar::item{
    padding:4px 12px;
}
QMenuBar::item:selected{
    background-color:#4e4e4e;
}
QMenu{
    background-color:#383838;
    border:1px solid #555555;
}
QMenu::item:selected{
    background-color:#2d5b8c;
}
QTabWidget::pane{
    border:1px solid #444444;
}
QTabBar::tab{
    background:#383838;
    padding:6px 12px;
    border:1px solid #444444;
    border-bottom:none;
}
QTabBar::tab:selected{
    background:#2c2c2c;
}
QTreeView,QListView,QTextEdit{
    background:#343434;
    border:1px solid #444444;
    color:#dddddd;
}
QTreeView::viewport {
    background:#343434;
}
QListView::viewport {
    background:#343434;
}
QTreeView::item, QListView::item{
    background:#343434;
    color:#dddddd;
}
QTreeView::item:selected, QListView::item:selected{
    background:#2d5b8c;
}
QPushButton{
    padding:5px 12px;
    border:1px solid #555555;
    border-radius:2px;
    background:#444444;
    color:#dddddd;
}
QPushButton:hover{
    background:#525252;
}
QSlider::groove:horizontal{
    height:6px;
    background:#505050;
    border-radius:3px;
}
QSlider::handle:horizontal{
    width:14px;
    margin:-4px 0;
    background:#aaaaaa;
    border-radius:7px;
}
QScrollArea{
    border:none;
}
#PathBarLabel{
    background-color:#3c3c3c;
    border-bottom:1px solid #444444;
}
"""


def ms_to_time(ms):
    sec = ms // 1000
    m = sec // 60
    s = sec % 60
    return f"{m:02d}:{s:02d}"


# ============================================================
#  LogPanel —— 日志显示面板
# ============================================================
class LogPanel(QWidget):
    """底部/标签式日志查看器。

    - 支持按最低级别过滤（DEBUG/INFO/WARNING/ERROR）
    - 自动滚动开/关
    - 按 level 着色（WARNING 黄 / ERROR 红），其余跟随主题
    - 最多保留 MAX_BLOCKS 行，避免长时间运行占满内存
    """

    MAX_BLOCKS = 5000

    LEVEL_NAMES = {
        "DEBUG": logging.DEBUG,
        "INFO": logging.INFO,
        "WARNING": logging.WARNING,
        "ERROR": logging.ERROR,
    }

    LEVEL_COLORS = {
        logging.DEBUG: "#888888",
        logging.INFO: None,        # 用主题默认色
        logging.WARNING: "#e0a800",
        logging.ERROR: "#d9534f",
        logging.CRITICAL: "#8b0000",
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self._autoscroll = True
        self._min_level = logging.INFO

        # ---- 工具栏 ----
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(4, 4, 4, 0)

        toolbar.addWidget(QLabel("最低级别："))
        self.level_combo = QComboBox()
        self.level_combo.addItems(list(self.LEVEL_NAMES.keys()))
        self.level_combo.setCurrentText("INFO")
        self.level_combo.currentTextChanged.connect(self._on_level_changed)
        toolbar.addWidget(self.level_combo)

        self.autoscroll_btn = QPushButton("自动滚动：开")
        self.autoscroll_btn.setCheckable(True)
        self.autoscroll_btn.setChecked(True)
        self.autoscroll_btn.toggled.connect(self._on_autoscroll_toggled)
        toolbar.addWidget(self.autoscroll_btn)

        toolbar.addStretch()

        self.btn_clear = QPushButton("清空")
        self.btn_clear.clicked.connect(self._on_clear)
        toolbar.addWidget(self.btn_clear)

        # ---- 文本区 ----
        self.text_edit = QTextEdit()
        self.text_edit.setReadOnly(True)
        self.text_edit.setLineWrapMode(QTextEdit.NoWrap)
        self.text_edit.document().setMaximumBlockCount(self.MAX_BLOCKS)

        font = QFont("Consolas")
        font.setStyleHint(QFont.Monospace)
        font.setPointSize(9)
        self.text_edit.setFont(font)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addLayout(toolbar)
        layout.addWidget(self.text_edit)

        # ---- 信号连接（AutoConnection：跨线程自动 Queued） ----
        log_emitter.log_signal.connect(self._on_log)

    def _on_log(self, msg: str, levelno: int):
        try:
            if levelno < self._min_level:
                return
            self._append_line(msg, levelno)
        except Exception:
            # 绝不让日志渲染异常打断主流程
            traceback.print_exc()

    def _append_line(self, msg: str, levelno: int):
        color = self.LEVEL_COLORS.get(levelno)
        escaped = html.escape(msg).replace("\n", "<br>")
        if color:
            escaped = f'<span style="color:{color};">{escaped}</span>'
        self.text_edit.append(escaped)

        if self._autoscroll:
            sb = self.text_edit.verticalScrollBar()
            sb.setValue(sb.maximum())

    def _on_level_changed(self, name: str):
        self._min_level = self.LEVEL_NAMES.get(name, logging.INFO)

    def _on_autoscroll_toggled(self, checked: bool):
        self._autoscroll = checked
        self.autoscroll_btn.setText(f"自动滚动：{'开' if checked else '关'}")

    def _on_clear(self):
        self.text_edit.clear()


# ============================================================
#  IconFileSystemModel —— 按扩展名 / 内容为文件提供图标
# ============================================================
class IconFileSystemModel(QFileSystemModel):
    """在 QFileSystemModel 基础上，按扩展名为文件提供自定义图标。

    图标资源约定：res/icon/asset/ast_<kind>.{png,ico,svg}
    - .json 需要打开文件检测是否含 "dialogs" 键，决定用 dialogue 还是 text 图标；
      检测结果按路径缓存，文件 > 5MB 跳过检测直接用 text 图标。
    - 自定义图标在加载时会强制栅格化到 icon_render_size × icon_render_size，
      保证与系统图标观感一致，且不受原始 PNG/ICO 尺寸影响。
    """

    MAX_JSON_READ = 5 * 1024 * 1024

    EXT_ICON_MAP = {
        ".py": "python", ".pyw": "python",
        ".png": "image", ".jpg": "image", ".jpeg": "image",
        ".gif": "image", ".bmp": "image", ".webp": "image",
        ".mp3": "sound", ".wav": "sound", ".flac": "sound",
        ".ogg": "sound", ".m4a": "sound", ".wma": "sound", ".aac": "sound",
        ".anim": "animation",
        ".cfg": "script",
        ".aoi": "plugin",
        ".aoipackage": "package",
        ".ttf": "font", ".otf": "font",
        ".sty": "dialogue",
        ".txt": "text", ".md": "text", ".yml": "text", ".yaml": "text",
        ".ini": "text", ".csv": "text", ".xml": "text", ".html": "text",
        ".css": "text", ".toml": "text", ".log": "text",
        ".bat": "text", ".sh": "text",
    }

    def __init__(self, icon_dir="res/icon/asset", icon_render_size=64, parent=None):
        super().__init__(parent)
        self._icon_render_size = max(16, int(icon_render_size))
        self._icons = self._load_icons(icon_dir)
        self._json_kind_cache = {}
        logger.debug(
            f"IconFileSystemModel 初始化，图标目录={icon_dir}，"
            f"成功加载 {len(self._icons)} 个图标"
        )

    @staticmethod
    def _load_one(icon_dir, base):
        for name in (f"{base}.png", f"{base}.ico", f"{base}.svg", base):
            p = os.path.join(icon_dir, name)
            if os.path.isfile(p):
                ic = QIcon(p)
                if not ic.isNull():
                    return ic
        return None

    def _load_icons(self, icon_dir):
        kinds = ("python", "image", "sound", "animation", "script",
                 "plugin", "text", "package", "font", "dialogue")
        target = QSize(self._icon_render_size, self._icon_render_size)
        icons = {}
        for k in kinds:
            ic = self._load_one(icon_dir, f"ast_{k}")
            if ic is None:
                logger.debug(f"未找到图标 ast_{k}")
                continue
            pm = ic.pixmap(target)
            if not pm.isNull():
                icons[k] = QIcon(pm)
        return icons

    def _json_icon_kind(self, path):
        cached = self._json_kind_cache.get(path)
        if cached is not None:
            return cached
        kind = "text"
        try:
            if os.path.getsize(path) <= self.MAX_JSON_READ:
                with open(path, "r", encoding="utf-8", errors="ignore") as f:
                    data = json.load(f)
                if isinstance(data, dict) and "dialogs" in data:
                    kind = "dialogue"
        except Exception:
            pass
        self._json_kind_cache[path] = kind
        return kind

    def invalidate_icon_cache(self, path):
        self._json_kind_cache.pop(path, None)

    def _icon_kind_for(self, path):
        if not path:
            return None
        ext = os.path.splitext(path)[1].lower()
        if ext == ".json":
            return self._json_icon_kind(path)
        return self.EXT_ICON_MAP.get(ext)

    def data(self, index, role=Qt.DisplayRole):
        if role == Qt.DecorationRole and index.isValid() and not self.isDir(index):
            path = self.filePath(index)
            kind = self._icon_kind_for(path)
            if kind and kind in self._icons:
                return self._icons[kind]
        return super().data(index, role)


class PreviewPage(QWidget):
    def __init__(self, file_path, parent=None):
        super().__init__(parent)

        if not isinstance(file_path, (str, os.PathLike)) or not file_path:
            raise ValueError(f"PreviewPage 收到非法路径: {repr(file_path)}")

        self.file_path = file_path
        self.player = None
        logger.debug(f"创建预览页：{file_path}")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setAlignment(Qt.AlignCenter)

        ext = os.path.splitext(file_path)[1].lower()
        img_exts = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".webp"}
        text_exts = {".txt", ".json", ".md", ".ini", ".csv", ".py", ".xml", ".html", ".css", ".cfg"}
        audio_exts = {".mp3", ".wav", ".flac", ".ogg", ".m4a", ".wma"}

        if ext in img_exts:
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            img_label = QLabel()
            img_label.setAlignment(Qt.AlignCenter)
            pix = QPixmap(file_path)
            if pix.isNull():
                img_label.setText("图片加载失败")
                logger.warning(f"图片加载失败：{file_path}")
            else:
                img_label.setPixmap(pix)
            scroll.setWidget(img_label)
            layout.addWidget(scroll)

        elif ext in text_exts:
            text_edit = QTextEdit()
            text_edit.setReadOnly(True)
            try:
                with open(file_path, "r", encoding="utf-8") as f:
                    text_edit.setText(f.read())
            except Exception as e:
                text_edit.setText("无法读取文件（编码错误）")
                logger.warning(f"文本读取失败：{file_path} - {e}")
            layout.addWidget(text_edit)

        elif ext in audio_exts:
            self.player = QMediaPlayer()
            self.player.setSource(QUrl.fromLocalFile(file_path))
            self.audio_output = QAudioOutput()
            self.player.setAudioOutput(self.audio_output)
            self.audio_output.setVolume(0.8)

            audio_label = QLabel(f"🎵 {os.path.basename(file_path)}")
            audio_label.setAlignment(Qt.AlignCenter)
            font = audio_label.font()
            font.setPointSize(11)
            audio_label.setFont(font)

            self.slider = QSlider(Qt.Horizontal)
            self.slider.setRange(0, 0)
            self.time_label = QLabel("00:00 / 00:00")
            self.time_label.setAlignment(Qt.AlignCenter)
            self.play_btn = QPushButton("播放")

            sub_layout = QHBoxLayout()
            sub_layout.addWidget(self.play_btn)
            sub_layout.addWidget(self.slider)
            sub_layout.addWidget(self.time_label)

            layout.addWidget(audio_label)
            layout.addSpacing(8)
            layout.addLayout(sub_layout)

            self.play_btn.clicked.connect(self.toggle_play)
            self.player.durationChanged.connect(self.on_duration_changed)
            self.player.positionChanged.connect(self.on_position_changed)
            self.slider.sliderMoved.connect(self.on_slider_user_move)

        else:
            tip = QLabel(f"暂不支持预览：{os.path.basename(file_path)}\n后缀：{ext}")
            tip.setAlignment(Qt.AlignCenter)
            layout.addWidget(tip)

    def toggle_play(self):
        if not self.player:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            self.play_btn.setText("播放")
            logger.debug(f"音频暂停：{self.file_path}")
        else:
            win = self.window()
            if hasattr(win, "pause_all_audio"):
                win.pause_all_audio(exclude=self)
            self.player.play()
            self.play_btn.setText("暂停")
            logger.debug(f"音频播放：{self.file_path}")

    def on_duration_changed(self, dur):
        self.slider.setRange(0, dur)
        total = ms_to_time(dur)
        cur = ms_to_time(self.player.position())
        self.time_label.setText(f"{cur} / {total}")

    def on_position_changed(self, pos):
        self.slider.blockSignals(True)
        self.slider.setValue(pos)
        self.slider.blockSignals(False)
        total = ms_to_time(self.player.duration())
        cur = ms_to_time(pos)
        self.time_label.setText(f"{cur} / {total}")

    def on_slider_user_move(self, pos):
        self.player.setPosition(pos)

    def stop_audio(self):
        if self.player:
            self.player.stop()
            self.play_btn.setText("播放")

    def closeEvent(self, event):
        self.stop_audio()
        event.accept()


# ============================================================
#  WelcomePage
# ============================================================
class WelcomePage(QWidget):
    RECENT_FILE = "config/recent_projects.json"
    MAX_RECENT = 10

    def __init__(self, main_win, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self.recent_projects: list[dict] = []
        self._build_ui()
        self._load_recent()
        self._refresh_recent_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(40, 30, 40, 20)
        root.setSpacing(18)

        header = QHBoxLayout()
        header.setSpacing(16)

        logo = QLabel()
        logo.setFixedSize(72, 72)
        logo.setScaledContents(True)
        pix = QPixmap("res/AoiStudio.png")
        if not pix.isNull():
            logo.setPixmap(pix)
        header.addWidget(logo)

        title_box = QVBoxLayout()
        title_box.setSpacing(4)

        lbl_title = QLabel("AoiStudio Editor")
        f = lbl_title.font()
        f.setPointSize(22)
        f.setBold(True)
        lbl_title.setFont(f)
        title_box.addWidget(lbl_title)

        ver_text = self._get_version_text()
        if ver_text:
            lbl_ver = QLabel(ver_text)
            title_box.addWidget(lbl_ver)

        title_box.addStretch()
        header.addLayout(title_box)
        header.addStretch()
        root.addLayout(header)

        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Sunken)
        root.addWidget(line)

        body = QHBoxLayout()
        body.setSpacing(32)

        start_box = QVBoxLayout()
        start_box.setSpacing(10)

        lbl_start = QLabel("开始")
        f = lbl_start.font()
        f.setPointSize(13)
        f.setBold(True)
        lbl_start.setFont(f)
        start_box.addWidget(lbl_start)

        self.btn_new = QPushButton("  新建项目")
        self.btn_new.setMinimumSize(220, 46)
        self.btn_new.setCursor(Qt.PointingHandCursor)
        self.btn_new.setIcon(self.style().standardIcon(QStyle.SP_FileDialogNewFolder))
        self.btn_new.clicked.connect(self._on_new_project)

        self.btn_open = QPushButton("  打开项目")
        self.btn_open.setMinimumSize(220, 46)
        self.btn_open.setCursor(Qt.PointingHandCursor)
        self.btn_open.setIcon(self.style().standardIcon(QStyle.SP_DirOpenIcon))
        self.btn_open.clicked.connect(self._on_open_project)

        start_box.addWidget(self.btn_new)
        start_box.addWidget(self.btn_open)
        start_box.addStretch()

        recent_box = QVBoxLayout()
        recent_box.setSpacing(6)

        lbl_recent = QLabel("最近打开")
        f = lbl_recent.font()
        f.setPointSize(13)
        f.setBold(True)
        lbl_recent.setFont(f)
        recent_box.addWidget(lbl_recent)

        self.recent_list = QListWidget()
        self.recent_list.setIconSize(QSize(32, 32))
        self.recent_list.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.recent_list.itemDoubleClicked.connect(self._on_recent_double_click)
        recent_box.addWidget(self.recent_list, 1)

        self.btn_clear_recent = QPushButton("清空最近记录")
        self.btn_clear_recent.clicked.connect(self._on_clear_recent)
        recent_box.addWidget(self.btn_clear_recent, 0, Qt.AlignRight)

        body.addLayout(start_box, 0)
        body.addLayout(recent_box, 1)
        root.addLayout(body, 1)

        footer = QHBoxLayout()
        self.lbl_footer = QLabel("提示：也可以直接把项目文件夹拖到编辑器窗口，或通过菜单 项目 → 打开项目")
        footer.addWidget(self.lbl_footer)
        footer.addStretch()
        root.addLayout(footer)

    def _get_version_text(self) -> str:
        cfg = getattr(self.main_win, "editor_config", {}) or {}
        ver = cfg.get("version", {}) or {}
        plat = cfg.get("platform", {}) or {}
        parts = []
        if plat.get("name"):
            parts.append(plat["name"])
        if ver.get("editor_ui"):
            parts.append(f"Editor {ver['editor_ui']}")
        if ver.get("player"):
            parts.append(f"Player {ver['player']}")
        return "  ·  ".join(parts)

    def _load_recent(self):
        try:
            if os.path.exists(self.RECENT_FILE):
                with open(self.RECENT_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, list):
                    self.recent_projects = [
                        p for p in data if isinstance(p, dict) and p.get("path")
                    ]
        except Exception:
            logger.error("读取最近项目失败", exc_info=True)
            self.recent_projects = []

    def _save_recent(self):
        try:
            d = os.path.dirname(self.RECENT_FILE)
            if d:
                os.makedirs(d, exist_ok=True)
            with open(self.RECENT_FILE, "w", encoding="utf-8") as f:
                json.dump(self.recent_projects, f, ensure_ascii=False, indent=2)
        except Exception:
            logger.error("保存最近项目失败", exc_info=True)

    def record_recent(self, path: str):
        if not path:
            return
        abs_path = os.path.abspath(path)
        self.recent_projects = [
            p for p in self.recent_projects
            if os.path.abspath(p.get("path", "")) != abs_path
        ]
        self.recent_projects.insert(0, {
            "path": abs_path,
            "name": os.path.basename(abs_path.rstrip("\\/")) or abs_path,
            "time": time.strftime("%Y-%m-%d %H:%M"),
        })
        self.recent_projects = self.recent_projects[:self.MAX_RECENT]
        self._save_recent()
        self._refresh_recent_ui()
        logger.info(f"记录最近项目：{abs_path}")

    def _remove_recent(self, path: str):
        abs_path = os.path.abspath(path)
        self.recent_projects = [
            p for p in self.recent_projects
            if os.path.abspath(p.get("path", "")) != abs_path
        ]
        self._save_recent()
        self._refresh_recent_ui()

    def _refresh_recent_ui(self):
        self.recent_list.clear()
        if not self.recent_projects:
            item = QListWidgetItem("（暂无最近打开的项目）")
            item.setFlags(Qt.NoItemFlags)
            item.setForeground(QBrush(Qt.gray))
            self.recent_list.addItem(item)
            return

        dir_icon = self.style().standardIcon(QStyle.SP_DirIcon)
        for p in self.recent_projects:
            path = p.get("path", "")
            name = p.get("name") or os.path.basename(path)
            tm = p.get("time", "")
            exists = os.path.isdir(path)

            item = QListWidgetItem(f"{name}\n{path}")
            item.setData(Qt.UserRole, path)
            item.setIcon(dir_icon)
            item.setSizeHint(QSize(0, 56))
            if exists:
                item.setToolTip(f"{path}\n最近打开：{tm}")
            else:
                item.setForeground(QBrush(Qt.gray))
                item.setToolTip(f"{path}\n（路径不存在）")
            self.recent_list.addItem(item)

    def _on_new_project(self):
        old_path = getattr(self.main_win, "project_path", "")
        self.main_win.create_new_project()
        new_path = getattr(self.main_win, "project_path", "")
        if new_path and new_path != old_path and os.path.isdir(new_path):
            self.record_recent(new_path)
            self._close_self_after_open()

    def _on_open_project(self):
        folder = QFileDialog.getExistingDirectory(self, "选择项目目录")
        if not folder:
            logger.debug("用户取消了打开项目对话框")
            return
        self._open_project(folder)

    def _open_project(self, path: str):
        path = os.path.abspath(path)
        logger.info(f"欢迎页打开项目：{path}")
        self.record_recent(path)
        self.main_win.open_file_manager_tab(path)
        self._close_self_after_open()

    def _on_recent_double_click(self, item: QListWidgetItem):
        path = item.data(Qt.UserRole)
        if not path:
            return
        if not os.path.isdir(path):
            logger.warning(f"最近项目路径不存在：{path}")
            ret = QMessageBox.question(
                self, "路径不存在",
                f"项目文件夹已不存在：\n{path}\n\n是否从最近记录中移除？",
                QMessageBox.Yes | QMessageBox.No,
            )
            if ret == QMessageBox.Yes:
                self._remove_recent(path)
            return
        self._open_project(path)

    def _on_clear_recent(self):
        if not self.recent_projects:
            return
        ret = QMessageBox.question(
            self, "清空最近记录",
            "确定清空所有最近打开记录？（不会删除任何项目文件）",
            QMessageBox.Yes | QMessageBox.No,
        )
        if ret == QMessageBox.Yes:
            self.recent_projects = []
            self._save_recent()
            self._refresh_recent_ui()
            logger.info("清空最近项目记录")

    def _close_self_after_open(self):
        tw = getattr(self.main_win, "tab_widget", None)
        if tw is None:
            return
        idx = tw.indexOf(self)
        if idx >= 0 and tw.count() > 1:
            tw.removeTab(idx)


class FileManagerPage(QWidget):
    def __init__(self, root_path, parent_window):
        super().__init__()
        self.root_path = root_path
        self.main_win = parent_window
        self.clip_path = None
        self.is_cut = False
        self.main_win.project_path = root_path
        logger.info(f"打开文件管理器：{root_path}")

        self.fs_model = IconFileSystemModel(icon_render_size=64)
        self.fs_model.setRootPath(root_path)
        self.fs_model.setFilter(QDir.AllEntries | QDir.NoDotAndDotDot)
        self.fs_model.dataChanged.connect(self._on_fs_data_changed)

        self.tree_view = QTreeView()
        self.tree_view.setModel(self.fs_model)
        self.tree_view.setRootIndex(self.fs_model.index(root_path))
        self.tree_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree_view.customContextMenuRequested.connect(self.tree_right_menu)
        self.tree_view.setHeaderHidden(True)
        self.tree_view.setColumnWidth(0, 19000)
        self.tree_view.setIconSize(QSize(24, 24))

        self.list_view = QListView()
        self.list_view.setModel(self.fs_model)
        self.list_view.setRootIndex(self.fs_model.index(root_path))
        self.list_view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_view.customContextMenuRequested.connect(self.list_right_menu)

        self.list_view.setViewMode(QListView.IconMode)
        self.list_view.setFlow(QListView.LeftToRight)
        self.list_view.setWrapping(True)
        self.list_view.setResizeMode(QListView.Adjust)
        self.list_view.setMovement(QListView.Static)
        self.list_view.setUniformItemSizes(True)
        self.list_view.setGridSize(QSize(110, 110))
        self.list_view.setIconSize(QSize(48, 48))
        self.list_view.setSpacing(8)
        self.list_view.setWordWrap(True)
        self.list_view.setTextElideMode(Qt.ElideMiddle)
        self.list_view.setSelectionMode(QListView.ExtendedSelection)
        self.list_view.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.list_view.setEnabled(True)

        self.list_view.doubleClicked.connect(self.on_list_double_clicked)

        self.tree_view.setAcceptDrops(True)
        self.tree_view.setDragEnabled(True)
        self.tree_view.setDragDropMode(QAbstractItemView.InternalMove)
        self.tree_view.setDropIndicatorShown(True)

        self.list_view.setAcceptDrops(True)
        self.list_view.setDragEnabled(True)
        self.list_view.setDragDropMode(QAbstractItemView.InternalMove)
        self.list_view.setDropIndicatorShown(True)

        self.tree_view.dragEnterEvent = self._view_dragEnterEvent
        self.tree_view.dropEvent = self._view_dropEvent
        self.list_view.dragEnterEvent = self._view_dragEnterEvent
        self.list_view.dropEvent = self._view_dropEvent

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self.tree_view)
        splitter.addWidget(self.list_view)
        splitter.setStretchFactor(1, 2)

        self.recent_widget = RecentFilesWidget(self.root_path, self)
        self.recent_widget.file_double_clicked.connect(self.open_file_by_type)

        main_splitter = QSplitter(Qt.Horizontal)
        main_splitter.addWidget(splitter)
        main_splitter.addWidget(self.recent_widget)
        main_splitter.setStretchFactor(0, 3)
        main_splitter.setStretchFactor(1, 1)
        main_splitter.setSizes([800, 250])

        self.path_label = QLabel(root_path)
        self.path_label.setObjectName("PathBarLabel")
        self.path_label.setFixedHeight(30)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.addWidget(self.path_label)
        main_layout.addWidget(main_splitter)

        self.tree_view.setAttribute(Qt.WA_StyledBackground, True)
        self.tree_view.viewport().setAttribute(Qt.WA_StyledBackground, True)
        self.list_view.setAttribute(Qt.WA_StyledBackground, True)
        self.list_view.viewport().setAttribute(Qt.WA_StyledBackground, True)

        self.tree_view.selectionModel().selectionChanged.connect(self.on_tree_select)
        self.list_view.selectionModel().selectionChanged.connect(self.on_list_select)

        QShortcut(QKeySequence.Copy, self, activated=self._copy_selected)
        QShortcut(QKeySequence.Cut, self, activated=self._cut_selected)
        QShortcut(QKeySequence.Paste, self, activated=self._paste_selected)
        QShortcut(QKeySequence.Delete, self, activated=self._delete_selected)
        QShortcut(QKeySequence(Qt.Key_F2), self, activated=self._rename_selected)
        QShortcut(QKeySequence.SelectAll, self, activated=self._select_all)

    def _on_fs_data_changed(self, top_left, bottom_right, roles=None):
        for row in range(top_left.row(), bottom_right.row() + 1):
            for col in range(top_left.column(), bottom_right.column() + 1):
                idx = top_left.sibling(row, col)
                if not idx.isValid():
                    continue
                p = self.fs_model.filePath(idx)
                if p:
                    self.fs_model.invalidate_icon_cache(p)

    # ==================== 通用工具 & 快捷键辅助 ====================
    def get_selected_path(self, view):
        idx = view.currentIndex()
        if not idx.isValid():
            return None
        return self.fs_model.filePath(idx)

    def _get_current_view(self):
        if self.tree_view.hasFocus():
            return self.tree_view
        return self.list_view

    def _select_all(self):
        self._get_current_view().selectAll()

    def _copy_selected(self):
        path = self.get_selected_path(self._get_current_view())
        if path:
            self.copy_file(path)

    def _cut_selected(self):
        path = self.get_selected_path(self._get_current_view())
        if path:
            self.cut_file(path)

    def _paste_selected(self):
        view = self._get_current_view()
        index = view.currentIndex()
        current_dir = self.fs_model.filePath(index) if index.isValid() else self.root_path
        if not os.path.isdir(current_dir):
            current_dir = os.path.dirname(current_dir)
        self.paste_file(current_dir)

    def _delete_selected(self):
        path = self.get_selected_path(self._get_current_view())
        if path:
            self.delete_file(path)

    def _rename_selected(self):
        path = self.get_selected_path(self._get_current_view())
        if path:
            self.rename_file(path)

    # ==================== 选中 / 双击 ====================
    def on_tree_select(self):
        path = self.get_selected_path(self.tree_view)
        if path and os.path.isdir(path):
            self.list_view.setRootIndex(self.fs_model.index(path))
            self.path_label.setText(path)

    def on_list_select(self):
        path = self.get_selected_path(self.list_view)
        if path:
            if os.path.isdir(path):
                self.path_label.setText(path)

    def on_list_double_clicked(self, index):
        path = self.fs_model.filePath(index)
        if not path:
            return
        if os.path.isdir(path):
            self.list_view.setRootIndex(index)
            self.tree_view.setCurrentIndex(index)
            self.tree_view.scrollTo(index)
            self.path_label.setText(path)
            logger.debug(f"进入目录：{path}")
        elif os.path.isfile(path):
            self.open_file_by_type(path)

    def open_file_by_type(self, path):
        if hasattr(self, "recent_widget"):
            self.recent_widget.record_file(path)

        logger.info(f"打开文件：{path}")

        try:
            if path.endswith(".py"):
                self.main_win.python_editor_tab(path, self.main_win)
            elif path.endswith(".cfg"):
                self.main_win.script_editor_tab(path)
            elif path.endswith(".sty"):
                self.main_win.vn_dsl_editor_tab(path)
            elif path.endswith(".anim"):
                self.main_win.open_animation_editor(path)
            elif path.endswith(".scene.json"):
                self.main_win.open_scene_editor(path)
            elif path.endswith(".json"):
                if "scene" in os.path.basename(path).lower():
                    self.main_win.open_scene_editor(path)
                else:
                    self.main_win.dialogue_editor_tab(path, self.main_win)
            else:
                self.main_win.open_preview_tab(path)
        except Exception:
            logger.error(f"打开文件失败：{path}", exc_info=True)

    # ==================== 右键菜单 ====================
    def tree_right_menu(self, pos: QPoint):
        index = self.tree_view.indexAt(pos)
        self._build_menu(pos, index, self.tree_view)

    def list_right_menu(self, pos: QPoint):
        index = self.list_view.indexAt(pos)
        self._build_menu(pos, index, self.list_view)

    def _build_menu(self, pos: QPoint, index, view):
        menu = QMenu()

        current_dir = self.fs_model.filePath(index) if index.isValid() else self.root_path
        if not os.path.isdir(current_dir):
            current_dir = os.path.dirname(current_dir)

        act_new_folder = QAction("新建文件夹", self)
        act_new_folder.triggered.connect(lambda _, d=current_dir: self.new_folder(d))
        menu.addAction(act_new_folder)

        act_new_dialog = QAction("新建对话剧本", self)
        act_new_dialog.triggered.connect(lambda _, d=current_dir: self.create_dialog_file(d))
        menu.addAction(act_new_dialog)

        act_new_dsl = QAction("新建剧本DSL", self)
        act_new_dsl.triggered.connect(lambda _, d=current_dir: self._new_sty_file(d))
        menu.addAction(act_new_dsl)

        act_new_script = QAction("新建脚本", self)
        act_new_script.triggered.connect(lambda _, d=current_dir: self.create_cfg_file(d))
        menu.addAction(act_new_script)

        act_new_python_script = QAction("新建Python脚本", self)
        act_new_python_script.triggered.connect(lambda _, d=current_dir: self.create_new_python_script(d))
        menu.addAction(act_new_python_script)

        act_new_anim = QAction("新建动画", self)
        act_new_anim.triggered.connect(lambda _, d=current_dir: self._new_anim_file(d))
        menu.addAction(act_new_anim)

        act_new_scene = QAction("新建GameObject场景", self)
        act_new_scene.triggered.connect(lambda _, d=current_dir: self._new_scene_file(d))
        menu.addAction(act_new_scene)

        if index.isValid():
            sel_path = self.fs_model.filePath(index)

            menu.addSeparator()

            act_copy = QAction("复制 (Ctrl+C)", self)
            act_copy.triggered.connect(lambda _, p=sel_path: self.copy_file(p))
            menu.addAction(act_copy)

            act_cut = QAction("剪切 (Ctrl+X)", self)
            act_cut.triggered.connect(lambda _, p=sel_path: self.cut_file(p))
            menu.addAction(act_cut)

            menu.addSeparator()

            act_rename = QAction("重命名 (F2)", self)
            act_rename.triggered.connect(lambda _, p=sel_path: self.rename_file(p))
            menu.addAction(act_rename)

            act_del = QAction("删除 (Delete)", self)
            act_del.triggered.connect(lambda _, p=sel_path: self.delete_file(p))
            menu.addAction(act_del)

            if os.path.isfile(sel_path):
                menu.addSeparator()
                act_preview = QAction("文件预览", self)
                act_preview.triggered.connect(lambda _, p=sel_path: self.main_win.open_preview_tab(p))
                menu.addAction(act_preview)

                if sel_path.endswith(".cfg"):
                    act_edit_script = QAction("脚本编辑", self)
                    act_edit_script.triggered.connect(lambda _, p=sel_path: self.main_win.script_editor_tab(p))
                    menu.addAction(act_edit_script)
                if sel_path.endswith(".sty"):
                    act_edit_dsl = QAction("剧本DSL编辑", self)
                    act_edit_dsl.triggered.connect(
                        lambda _, p=sel_path: self.main_win.vn_dsl_editor_tab(p))
                    menu.addAction(act_edit_dsl)

                if sel_path.endswith(".json"):
                    try:
                        with open(sel_path, "r", encoding="utf-8") as f:
                            dd = json.load(f)
                        if "dialogs" in dd:
                            act_edit_dialog = QAction("对话剧本编辑", self)
                            act_edit_dialog.triggered.connect(
                                lambda _, p=sel_path: self.main_win.dialogue_editor_tab(p, self.main_win))
                            menu.addAction(act_edit_dialog)

                            act_scene_graph = QAction("剧本总览图 (以此为根)", self)
                            act_scene_graph.triggered.connect(
                                lambda _, p=sel_path: self.main_win.open_scene_graph(root_path=p))
                            menu.addAction(act_scene_graph)
                        if "game_objects" in dd or sel_path.endswith(".scene.json"):
                            act_edit_scene = QAction("GameObject 场景编辑", self)
                            act_edit_scene.triggered.connect(lambda _, p=sel_path: self.main_win.open_scene_editor(p))
                            menu.addAction(act_edit_scene)
                    except Exception:
                        pass

                if sel_path.endswith(".py"):
                    act_edit_script = QAction("Python编辑", self)
                    act_edit_script.triggered.connect(
                        lambda _, p=sel_path: self.main_win.python_editor_tab(p, self.main_win))
                    menu.addAction(act_edit_script)

                if sel_path.endswith(".anim"):
                    act_edit_anim = QAction("动画编辑", self)
                    act_edit_anim.triggered.connect(lambda _, p=sel_path: self.main_win.open_animation_editor(p))
                    menu.addAction(act_edit_anim)

            elif os.path.isdir(sel_path):
                act_pack = QAction("打包为 aoipackage", self)
                act_pack.triggered.connect(lambda _, p=sel_path: self._pack_folder_as_aoipackage(p))
                menu.addAction(act_pack)

        if self.clip_path:
            menu.addSeparator()
            act_paste = QAction("粘贴 (Ctrl+V)", self)
            act_paste.triggered.connect(lambda _, d=current_dir: self.paste_file(d))
            menu.addAction(act_paste)

        menu.exec(view.viewport().mapToGlobal(pos))

    # ==================== 拖拽处理 ====================
    def _view_dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            if event.source() == self.tree_view:
                QTreeView.dragEnterEvent(self.tree_view, event)
            elif event.source() == self.list_view:
                QListView.dragEnterEvent(self.list_view, event)
            else:
                event.ignore()

    def _view_dropEvent(self, event):
        view = event.source()

        if event.mimeData().hasUrls() and not view:
            pos = event.pos()
            index = self.list_view.indexAt(pos) if self.list_view.hasFocus() else self.tree_view.indexAt(pos)
            target_dir = self.fs_model.filePath(index) if index.isValid() else self.root_path
            if not os.path.isdir(target_dir):
                target_dir = os.path.dirname(target_dir)

            file_paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]

            if file_paths:
                logger.info(f"拖入 {len(file_paths)} 个文件到 {target_dir}")
                try:
                    for f in file_paths:
                        dst = os.path.join(target_dir, os.path.basename(f))
                        if os.path.exists(dst):
                            name, ext = os.path.splitext(os.path.basename(f))
                            counter = 1
                            while os.path.exists(dst):
                                dst = os.path.join(target_dir, f"{name}_{counter}{ext}")
                                counter += 1

                        if os.path.isdir(f):
                            shutil.copytree(f, dst)
                        else:
                            shutil.copy2(f, dst)
                        logger.debug(f"  {f} -> {dst}")
                    event.acceptProposedAction()
                except Exception as e:
                    logger.error(f"拖入失败：{e}", exc_info=True)
                    QMessageBox.warning(self, "拖入失败", str(e))
            return

        if event.source() == self.tree_view:
            QTreeView.dropEvent(self.tree_view, event)
        elif event.source() == self.list_view:
            QListView.dropEvent(self.list_view, event)

    # ==================== 文件操作 ====================
    def new_folder(self, parent_dir):
        name, ok = QInputDialog.getText(self, "新建文件夹", "文件夹名称：")
        if ok and name.strip():
            new_path = os.path.join(parent_dir, name.strip())
            try:
                os.mkdir(new_path)
                logger.info(f"新建文件夹：{new_path}")
            except Exception as e:
                logger.error(f"新建文件夹失败：{new_path}", exc_info=True)
                QMessageBox.warning(self, "错误", f"创建失败：{str(e)}")

    def rename_file(self, old_path):
        base_dir = os.path.dirname(old_path)
        old_name = os.path.basename(old_path)
        new_name, ok = QInputDialog.getText(self, "重命名", "新名称：", text=old_name)
        if ok and new_name.strip() and new_name != old_name:
            new_path = os.path.join(base_dir, new_name.strip())
            try:
                os.rename(old_path, new_path)
                logger.info(f"重命名：{old_path} -> {new_path}")
                self.main_win.update_preview_tab_path(old_path, new_path)
            except Exception as e:
                logger.error(f"重命名失败：{old_path}", exc_info=True)
                QMessageBox.warning(self, "错误", f"重命名失败：{str(e)}")

    def copy_file(self, path):
        self.clip_path = path
        self.is_cut = False
        logger.info(f"复制到剪贴板：{path}")

    def cut_file(self, path):
        self.clip_path = path
        self.is_cut = True
        logger.info(f"剪切到剪贴板：{path}")

    def paste_file(self, target_dir):
        if not self.clip_path or not os.path.exists(self.clip_path):
            logger.warning("粘贴失败：剪贴板为空或源文件不存在")
            QMessageBox.information(self, "提示", "剪贴板为空或源文件不存在")
            return

        try:
            src_name = os.path.basename(self.clip_path)
            dst_path = os.path.join(target_dir, src_name)
            counter = 1
            while os.path.exists(dst_path):
                name, ext = os.path.splitext(src_name)
                dst_path = os.path.join(target_dir, f"{name}_{counter}{ext}")
                counter += 1

            action = "移动" if self.is_cut else "复制"
            if os.path.isdir(self.clip_path):
                if self.is_cut:
                    shutil.move(self.clip_path, dst_path)
                else:
                    shutil.copytree(self.clip_path, dst_path)
            else:
                if self.is_cut:
                    shutil.move(self.clip_path, dst_path)
                else:
                    shutil.copy2(self.clip_path, dst_path)

            logger.info(f"{action}：{self.clip_path} -> {dst_path}")

            if self.is_cut:
                self.main_win.close_tab_by_path(self.clip_path)
                self.clip_path = None
                self.is_cut = False

            QMessageBox.information(self, "成功", "粘贴完成")
        except Exception as e:
            logger.error(f"粘贴失败：{e}", exc_info=True)
            QMessageBox.warning(self, "错误", f"粘贴失败：{str(e)}")

    def delete_file(self, path):
        ret = QMessageBox.question(
            self, "确认删除", f"确定删除 {os.path.basename(path)}？",
            QMessageBox.Yes | QMessageBox.No
        )
        if ret == QMessageBox.Yes:
            try:
                self.main_win.close_tab_by_path(path)
                if os.path.isdir(path):
                    shutil.rmtree(path)
                else:
                    os.remove(path)
                logger.info(f"删除：{path}")
            except Exception as e:
                logger.error(f"删除失败：{path}", exc_info=True)
                QMessageBox.warning(self, "错误", f"删除失败：{str(e)}")

    def import_file(self, target_dir):
        files, _ = QFileDialog.getOpenFileNames(self, "选择要导入的文件")
        if not files:
            return
        try:
            for f in files:
                dst = os.path.join(target_dir, os.path.basename(f))
                if os.path.exists(dst):
                    name, ext = os.path.splitext(os.path.basename(f))
                    dst = os.path.join(target_dir, f"{name}_copy{ext}")
                shutil.copy2(f, dst)
            logger.info(f"导入 {len(files)} 个文件到 {target_dir}")
            QMessageBox.information(self, "导入完成", f"共导入{len(files)}个文件")
        except Exception as e:
            logger.error(f"导入失败：{e}", exc_info=True)
            QMessageBox.warning(self, "导入失败", str(e))

    def export_file(self, src_path):
        save_path, _ = QFileDialog.getSaveFileName(self, "导出文件", os.path.basename(src_path))
        if not save_path:
            return
        try:
            shutil.copy2(src_path, save_path)
            logger.info(f"导出：{src_path} -> {save_path}")
            QMessageBox.information(self, "导出成功", f"已保存至：{save_path}")
        except Exception as e:
            logger.error(f"导出失败：{e}", exc_info=True)
            QMessageBox.warning(self, "导出失败", str(e))

    def create_dialog_file(self, path):
        dialog_file_name, ok = QInputDialog.getText(self, "创建剧本", "输入剧本文件名：")
        if ok and dialog_file_name.strip():
            dialog_id, ok = QInputDialog.getText(self, "剧本ID", "输入剧本ID：")
            if ok and dialog_id.strip():
                dialog_file_path = os.path.join(path, f"{dialog_file_name.strip()}.json")
                if os.path.exists(dialog_file_path):
                    logger.warning(f"创建剧本失败：文件已存在 {dialog_file_path}")
                    QMessageBox.warning(self, "错误", "文件已存在")
                    return
                dialog_file = {
                    "id": dialog_id.strip(),
                    "dialogs": []
                }
                with open(dialog_file_path, "w", encoding="utf-8") as f:
                    json.dump(dialog_file, f, ensure_ascii=False, indent=4)
                logger.info(f"新建对话剧本：{dialog_file_path}")

    def create_cfg_file(self, path):
        script_name, ok = QInputDialog.getText(self, "新建脚本", "脚本文件名（不需要后缀）：")
        if ok and script_name.strip():
            script_path = os.path.join(path, f"{script_name.strip()}.cfg")
            if os.path.exists(script_path):
                logger.warning(f"新建脚本失败：文件已存在 {script_path}")
                QMessageBox.warning(self, "错误", "文件已存在")
                return
            open(script_path, "w", encoding="utf-8").close()
            logger.info(f"新建脚本：{script_path}")

    def create_new_python_script(self, path):
        script_name, ok = QInputDialog.getText(self, "新建Python脚本", "脚本文件名（不需要后缀）：")
        if ok and script_name.strip():
            script_path = os.path.join(path, f"{script_name.strip()}.py")
            if os.path.exists(script_path):
                logger.warning(f"新建 Python 脚本失败：文件已存在 {script_path}")
                QMessageBox.warning(self, "错误", "文件已存在")
                return
            shutil.copyfile(os.path.abspath("res/python_script_template.txt"), script_path)
            logger.info(f"新建 Python 脚本：{script_path}")

    def _new_anim_file(self, target_dir):
        name, ok = QInputDialog.getText(self, "新建动画", "动画文件名称（不需要后缀）：")
        if ok and name.strip():
            anim_path = os.path.join(target_dir, f"{name.strip()}.anim")
            if os.path.exists(anim_path):
                logger.warning(f"新建动画失败：文件已存在 {anim_path}")
                QMessageBox.warning(self, "错误", "文件已存在")
                return
            default_data = {
                "speed": 1.0,
                "frame_duration": 0.1,
                "path": "",
                "frames": 1,
                "keys": [],
                "loop": True,
                "auto_play": True
            }
            with open(anim_path, "w", encoding="utf-8") as f:
                json.dump(default_data, f, ensure_ascii=False, indent=4)
            logger.info(f"新建动画：{anim_path}")
            if hasattr(self, "recent_widget"):
                self.recent_widget.record_file(anim_path)
            self.main_win.open_animation_editor(anim_path)

    def _new_sty_file(self, target_dir):
        name, ok = QInputDialog.getText(self, "新建 VN DSL", "文件名（不需要后缀）：")
        if not (ok and name.strip()):
            return
        path = os.path.join(target_dir, f"{name.strip()}.sty")
        if os.path.exists(path):
            logger.warning(f"新建 VN DSL 失败：文件已存在 {path}")
            QMessageBox.warning(self, "错误", "文件已存在")
            return
        with open(path, "w", encoding="utf-8") as f:
            f.write('say:\n    name: ""\n    text: ""\n')
        logger.info(f"新建 VN DSL：{path}")
        if hasattr(self, "recent_widget"):
            self.recent_widget.record_file(path)
        self.main_win.vn_dsl_editor_tab(path)

    def _new_scene_file(self, target_dir):
        name, ok = QInputDialog.getText(self, "新建GameObject场景", "场景文件名（不需要后缀）：")
        if not (ok and name.strip()):
            return
        scene_path = os.path.join(target_dir, f"{name.strip()}.scene.json")
        if os.path.exists(scene_path):
            logger.warning(f"新建场景失败：文件已存在 {scene_path}")
            QMessageBox.warning(self, "错误", "文件已存在")
            return
        default_data = {"game_objects": []}
        try:
            with open(scene_path, "w", encoding="utf-8") as f:
                json.dump(default_data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            logger.error(f"新建场景失败：{scene_path}", exc_info=True)
            QMessageBox.warning(self, "错误", f"创建失败：{str(e)}")
            return
        logger.info(f"新建场景：{scene_path}")
        if hasattr(self, "recent_widget"):
            self.recent_widget.record_file(scene_path)
        self.main_win.open_scene_editor(scene_path)

    def _pack_folder_as_aoipackage(self, folder_path):
        import struct

        logger.info(f"开始打包：{folder_path}")
        MAGIC = b"AOIP"
        VERSION = 1

        all_files = []
        for dirpath, dirnames, filenames in os.walk(folder_path):
            for fn in filenames:
                if fn.endswith(".aoipackage"):
                    continue
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, folder_path).replace("\\", "/")
                all_files.append((full, rel))

        if not all_files:
            logger.warning(f"打包失败：{folder_path} 内没有可打包的文件")
            QMessageBox.information(self, "提示", "该文件夹内没有可打包的文件")
            return

        folder_name = os.path.basename(os.path.normpath(folder_path))
        default_name = f"{folder_name}_bundle"
        out_dir = os.path.dirname(folder_path)
        save_path = QFileDialog.getSaveFileName(
            self, "保存 aoipackage", os.path.join(out_dir, default_name),
            "AoiStudio资源包 (*.aoipackage)"
        )[0]
        if not save_path:
            logger.debug("用户取消了打包")
            return

        MAX_PER_FILE = 100 * 1024 * 1024

        bundle_index = 0
        current_entries = []
        current_data = b""

        def flush():
            nonlocal bundle_index, current_entries, current_data
            if not current_entries:
                return
            out_name = save_path if bundle_index == 0 else (
                    os.path.splitext(save_path)[0] + f"_{bundle_index}" + os.path.splitext(save_path)[1]
            )
            with open(out_name, "wb") as f:
                f.write(MAGIC)
                f.write(struct.pack("<H", VERSION))
                f.write(struct.pack("<I", len(current_entries)))
                for e in current_entries:
                    nb = e["name"].encode("utf-8")
                    f.write(struct.pack("<H", len(nb)))
                    f.write(nb)
                    f.write(struct.pack("<Q", e["offset"]))
                    f.write(struct.pack("<Q", e["size"]))
                f.write(current_data)
            logger.debug(f"写出分包：{out_name}（{len(current_entries)} 个文件）")
            bundle_index += 1
            current_entries.clear()
            current_data = b""

        for full_path, rel_name in all_files:
            with open(full_path, "rb") as fp:
                data = fp.read()
            nb = rel_name.encode("utf-8")
            entry_size = 2 + len(nb) + 16
            est = (10
                   + sum(2 + len(e["name"].encode("utf-8")) + 16 for e in current_entries)
                   + entry_size + len(current_data) + len(data))
            if est > MAX_PER_FILE and current_entries:
                flush()
            offset = len(current_data)
            current_entries.append({"name": rel_name, "offset": offset, "size": len(data)})
            current_data += data

        try:
            flush()
            logger.info(f"打包完成：{save_path}（共 {len(all_files)} 个文件）")
            QMessageBox.information(
                self, "打包完成",
                f"已打包 {len(all_files)} 个文件，输出：\n{save_path}"
            )
        except Exception as e:
            logger.error(f"打包写出失败：{save_path}", exc_info=True)
            QMessageBox.warning(self, "打包失败", str(e))


class MainEditorWindow(QMainWindow):
    def __init__(self):
        super().__init__()

        logger.info("=" * 60)
        logger.info("AoiStudio Editor 启动")

        self.output_path = ""
        with open("config/editor.json", "r", encoding="utf-8") as f:
            self.editor_config = json.load(f)

        if "theme" not in self.editor_config:
            self.editor_config["theme"] = "light"

        self.setWindowIcon(QIcon("res/AoiStudio.png"))
        self.resize(1024, 640)

        os.makedirs("caches", exist_ok=True)

        _CACHE_DEFAULTS = {
            "player_path.txt": os.path.abspath("bin/AoiStudio_Player.exe"),
            "build_tool_path.txt": os.path.abspath("bin/AoiStudioBuildTool.exe"),
            "debug_player_path.txt": os.path.abspath("bin/AoiStudio_Player_debug.exe"),
            "debugger_path.txt": os.path.abspath("bin/AoiStudio_Debugger.exe"),
        }
        for _name, _default in _CACHE_DEFAULTS.items():
            _p = os.path.join("caches", _name)
            if not os.path.exists(_p):
                try:
                    with open(_p, "w", encoding="utf-8") as f:
                        f.write(_default)
                    logger.info(f"初始化缓存文件：{_p}")
                except Exception:
                    logger.error(f"初始化缓存文件失败：{_p}", exc_info=True)

        debug_player_path = open("caches/debug_player_path.txt", encoding="utf-8").read().strip()
        if not os.path.exists(debug_player_path):
            self.setWindowTitle(
                f"AoiStudio Editor {self.editor_config['platform']['name']} {self.editor_config['version']['editor_ui']} - Not installed"
            )
            logger.warning(f"播放器未安装：{debug_player_path}")
        else:
            self.setWindowTitle(
                f"AoiStudio Editor {self.editor_config['platform']['name']} {self.editor_config['version']['editor_ui']} - {self.editor_config['version']['player']}"
            )
            logger.info(
                f"播放器版本 {self.editor_config['version']['player']}，"
                f"编辑器 UI 版本 {self.editor_config['version']['editor_ui']}"
            )

        self.project_path = ""
        self.tab_widget = QTabWidget()
        self.tab_widget.setTabsClosable(True)
        self.tab_widget.tabCloseRequested.connect(self.on_tab_close)
        self.setCentralWidget(self.tab_widget)
        self.is_opening_project = False
        self.plugin_host = None

        menubar = self.menuBar()

        file_menu = menubar.addMenu("文件")
        file_menu.addAction("退出", self.close)
        file_menu.addAction("构建剧本索引", self.build_id_file)
        file_menu.addAction("编辑角色", self.edit_character)

        try:
            from editor import editor_ui_editor
            ui_editor_act = QAction("UI 编辑器", self)
            ui_editor_act.triggered.connect(self.open_ui_editor)
            file_menu.addAction(ui_editor_act)
        except ImportError:
            logger.debug("UI 编辑器模块不存在，跳过菜单入口")

        anim_editor_act = QAction("动画编辑器", self)
        anim_editor_act.triggered.connect(self.open_animation_editor)
        file_menu.addAction(anim_editor_act)

        scene_graph_act = QAction("剧本总览图", self)
        scene_graph_act.triggered.connect(self.open_scene_graph)
        file_menu.addAction(scene_graph_act)

        scene_editor_act = QAction("场景编辑器 (GameObject)", self)
        scene_editor_act.triggered.connect(self.open_scene_editor)
        file_menu.addAction(scene_editor_act)

        view_menu = menubar.addMenu("项目")
        open_fm_act = QAction("打开项目", self)
        open_fm_act.triggered.connect(lambda: self.open_file_manager_tab())
        view_menu.addAction(open_fm_act)

        create_prj_act = QAction("创建项目", self)
        create_prj_act.triggered.connect(self.create_new_project)
        view_menu.addAction(create_prj_act)

        project_setings_act = QAction("项目设置", self)
        project_setings_act.triggered.connect(self.open_project_settings)
        view_menu.addAction(project_setings_act)

        project_main_menu_settings_act = QAction("主菜单设置", self)
        project_main_menu_settings_act.triggered.connect(self.open_project_main_menu_settings)
        view_menu.addAction(project_main_menu_settings_act)

        project_build_act = QAction("打包项目", self)
        project_build_act.triggered.connect(self.project_build)
        view_menu.addAction(project_build_act)

        preview_menu = menubar.addMenu("预览")
        preview_game = QAction("预览游戏", self)
        preview_game.triggered.connect(self.preview_game)
        preview_menu.addAction(preview_game)

        ui_plane_menu = menubar.addMenu("面板")
        self.recent_act = QAction("显示最近编辑面板", self)
        self.recent_act.setCheckable(True)
        self.recent_act.setChecked(True)
        self.recent_act.triggered.connect(self.toggle_recent_panel)
        ui_plane_menu.addAction(self.recent_act)

        self.log_act = QAction("显示日志", self)
        self.log_act.triggered.connect(self.show_log_panel)
        ui_plane_menu.addAction(self.log_act)

        aoi_studio_menu = menubar.addMenu("AoiStudio")
        aoi_studio_menu.addAction("安装扩展", self.install_aoi_file)
        aoi_studio_menu.addAction("文档", self.show_documentation)

        theme_submenu = aoi_studio_menu.addMenu("主题")
        act_theme_light = QAction("浅色主题", self)
        act_theme_light.triggered.connect(lambda: self.switch_theme("light"))
        act_theme_dark = QAction("暗色主题", self)
        act_theme_dark.triggered.connect(lambda: self.switch_theme("dark"))
        theme_submenu.addAction(act_theme_light)
        theme_submenu.addAction(act_theme_dark)

        self.plugins_menu = menubar.addMenu("插件")
        act_plugin_mgr = QAction("插件管理", self)
        act_plugin_mgr.triggered.connect(self.open_plugin_manager)
        self.plugins_menu.addAction(act_plugin_mgr)
        self.plugins_menu.addSeparator()

        self.apply_theme(self.editor_config["theme"])

        self.welcome_page = WelcomePage(self)
        self.tab_widget.addTab(self.welcome_page, "欢迎")
        self.tab_widget.setCurrentWidget(self.welcome_page)

        self.end_loading_dialog_window_timer = QTimer(self)
        self.end_loading_dialog_window_timer.timeout.connect(self.close_loading_dialog_window)

        self.log_panel = None  # 惰性创建

        logger.info("初始化完成，欢迎页已就绪")

    # ---------------- 日志面板 ----------------
    def show_log_panel(self):
        """切换到日志 tab；不存在则新建。"""
        for i in range(self.tab_widget.count()):
            if isinstance(self.tab_widget.widget(i), LogPanel):
                self.tab_widget.setCurrentIndex(i)
                return
        self.log_panel = LogPanel()
        self.tab_widget.addTab(self.log_panel, "日志")
        self.tab_widget.setCurrentWidget(self.log_panel)
        logger.debug("日志面板已打开")

    def toggle_recent_panel(self, checked):
        for i in range(self.tab_widget.count()):
            w = self.tab_widget.widget(i)
            if isinstance(w, FileManagerPage):
                if hasattr(w, "recent_widget"):
                    w.recent_widget.setVisible(checked)
                    if checked:
                        w.recent_widget.parentWidget().setSizes([700, 250])

    def 你被骗了(self):
        webbrowser.open(" https://b23.tv/Zy1KOPH")

    def loading_dialog_window(self, title, text, cancellable, intmate):
        self.dialog_window = editor_dialog_loading.LoadingDialog(self, title, text, cancellable, intmate)
        self.dialog_window.show()
        return self.dialog_window

    def close_loading_dialog_window(self):
        try:
            self.dialog_window.destroy()
        except Exception:
            pass

    def apply_theme(self, theme_name):
        app = QApplication.instance()
        if theme_name == "dark":
            app.setStyleSheet(DARK_THEME_QSS)
        else:
            app.setStyleSheet(LIGHT_THEME_QSS)

    def switch_theme(self, theme_name):
        logger.info(f"切换主题：{theme_name}")
        self.editor_config["theme"] = theme_name
        with open("config/editor.json", "w", encoding="utf-8") as f:
            json.dump(self.editor_config, f, ensure_ascii=False, indent=4)
        self.apply_theme(theme_name)
        for i in range(self.tab_widget.count()):
            w = self.tab_widget.widget(i)
            if hasattr(w, "set_theme"):
                try:
                    w.set_theme(theme_name)
                except Exception:
                    logger.error(f"应用主题到 {type(w).__name__} 失败", exc_info=True)

    def safe_decode(self, b: bytes) -> str:
        if not b:
            return ""
        try:
            return b.decode("utf-8")
        except UnicodeDecodeError:
            try:
                return b.decode("gbk")
            except UnicodeDecodeError:
                return b.decode("utf-8", errors="replace")

    def preview_game(self):
        logger.info("用户触发预览游戏")

        try:
            debug_player_path = open("caches/debug_player_path.txt", encoding="utf-8").read().strip()
        except Exception:
            logger.error("读取播放器路径缓存失败", exc_info=True)
            QMessageBox.warning(self, "错误", "读取播放器路径缓存失败")
            return

        if not os.path.exists(debug_player_path):
            logger.warning(f"预览失败：播放器不存在 {debug_player_path}")
            QMessageBox.warning(self, "播放器缺失", "请先安装游戏播放器")
            return
        if not self.is_opening_project:
            logger.warning("预览失败：未打开项目")
            QMessageBox.warning(self, "错误", "请先打开项目")
            return

        if check_game_file_full.check_game_file_full(self.project_path) != check_game_file_full.NOT_MISS:
            logger.warning("预览检测到资源缺失")
            ret = QMessageBox.question(self, "构建剧本索引", "检测到资源缺失，是否构建剧本索引？",
                                       QMessageBox.Yes | QMessageBox.No)
            if ret == QMessageBox.Yes:
                self.build_id_file()
            else:
                logger.info("用户取消构建索引")
                return

        try:
            self.debugger_path = open("caches/debugger_path.txt", encoding="utf-8").read().strip()
        except Exception:
            self.debugger_path = ""

        self._preview_game_proc = None
        threading.Thread(target=self.preview_game_debugger, daemon=True).start()
        threading.Thread(target=self.preview_game_thread, daemon=True).start()

    def preview_game_thread(self):
        player_path = open("caches/debug_player_path.txt", encoding="utf-8").read().strip()
        project_cwd = self.project_path
        logger.info(f"启动播放器进程：{player_path}（cwd={project_cwd}）")
        try:
            self._preview_game_proc = subprocess.Popen(
                [player_path],
                cwd=project_cwd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            while True:
                raw = self._preview_game_proc.stdout.readline()
                if not raw:
                    break
                text = self.safe_decode(b=raw).rstrip()
                if text:
                    logger.info(f"[Player] {text}")

            self._preview_game_proc.wait()
            logger.info(f"播放器进程退出，返回码：{self._preview_game_proc.returncode}")
        except Exception as e:
            logger.error(f"预览启动异常：{e}", exc_info=True)
        finally:
            self._preview_game_proc = None

    def preview_game_debugger(self):
        dp = self.debugger_path.strip()
        if not dp or not os.path.exists(dp):
            return
        try:
            subprocess.Popen([dp], creationflags=subprocess.CREATE_NO_WINDOW)
            logger.info(f"调试器已启动：{dp}")
        except Exception as e:
            logger.error(f"调试器启动失败：{e}", exc_info=True)

    def pause_all_audio(self, exclude=None):
        for i in range(self.tab_widget.count()):
            w = self.tab_widget.widget(i)
            if isinstance(w, PreviewPage) and w != exclude and w.player:
                w.player.pause()
                w.play_btn.setText("播放")

    def open_file_manager_tab(self, path=None):
        if path is None:
            root_dir = QFileDialog.getExistingDirectory(self, "选择项目目录")
        else:
            root_dir = path
        if not root_dir:
            logger.debug("用户取消了打开项目对话框")
            return
        logger.info(f"打开项目：{root_dir}")
        self.loading_dialog_window("正在打开项目...", "打开项目...", False, True)
        fm_page = FileManagerPage(root_dir, self)
        title = f"资源管理器 - {os.path.basename(root_dir)}"
        self.fm_page = fm_page
        self.tab_widget.addTab(fm_page, title)
        self.tab_widget.setCurrentWidget(fm_page)
        self.is_opening_project = True
        self._reload_editor_plugins()
        self.end_loading_dialog_window_timer.start(1500)

    def open_file_manager_tab_by_path(self, path):
        logger.info(f"按路径打开项目：{path}")
        fm_page = FileManagerPage(path, self)
        title = f"资源管理器 - {os.path.basename(path)}"
        self.tab_widget.addTab(fm_page, title)
        self.tab_widget.setCurrentWidget(fm_page)
        self.is_opening_project = True
        self._reload_editor_plugins()
        self.fm_page = fm_page

    def open_preview_tab(self, file_path):
        if not isinstance(file_path, (str, os.PathLike)) or not file_path:
            logger.warning(f"[open_preview_tab] 非法路径: {repr(file_path)}")
            return

        for i in range(self.tab_widget.count()):
            widget = self.tab_widget.widget(i)
            if isinstance(widget, PreviewPage) and widget.file_path == file_path:
                self.tab_widget.setCurrentIndex(i)
                return

        logger.info(f"打开预览页：{file_path}")
        preview = PreviewPage(file_path)
        tab_name = os.path.basename(file_path)
        self.tab_widget.addTab(preview, tab_name)
        self.tab_widget.setCurrentWidget(preview)

    def vn_dsl_editor_tab(self, file_path):
        if not isinstance(file_path, str) or not file_path:
            logger.warning(f"[vn_dsl_editor_tab] 非法路径: {repr(file_path)}")
            return

        logger.info(f"打开 VN DSL 编辑器：{file_path}")

        parse_fn = compile_fn = None
        parser_name = "内嵌解析器"
        try:
            from engine.core.sty_paser import parse as _p, compile_to_json as _c
            parse_fn, compile_fn = _p, _c
            parser_name = "engine.core.sty_paser"
            logger.debug("使用引擎内置 sty_paser")
        except Exception:
            logger.debug("未找到引擎内置 sty_paser，使用内嵌解析器")

        try:
            editor = dialog_dsl_editor.VNDslEditorPage(
                file_path=file_path,
                main_win=self,
                parse_fn=parse_fn,
                compile_fn=compile_fn,
                parser_name=parser_name,
            )
            editor.set_theme(self.editor_config.get("theme", "light"))
        except Exception:
            logger.error(f"打开 VN DSL 编辑器失败：{file_path}", exc_info=True)
            return

        tab_name = f"VN DSL - {os.path.basename(file_path)}"
        self.tab_widget.addTab(editor, tab_name)
        self.tab_widget.setCurrentWidget(editor)

        fm = getattr(self, "fm_page", None)
        if fm and hasattr(fm, "recent_widget"):
            fm.recent_widget.record_file(file_path)

    def update_preview_tab_path(self, old_path, new_path):
        if not isinstance(old_path, str) or not isinstance(new_path, str):
            return
        for i in range(self.tab_widget.count()):
            w = self.tab_widget.widget(i)
            if isinstance(w, PreviewPage) and w.file_path == old_path:
                w.file_path = new_path
                self.tab_widget.setTabText(i, os.path.basename(new_path))
                logger.debug(f"同步预览页路径：{old_path} -> {new_path}")

    def close_tab_by_path(self, target_path):
        if not isinstance(target_path, str) or not target_path:
            return
        to_close = []
        for i in range(self.tab_widget.count()):
            w = self.tab_widget.widget(i)
            if isinstance(w, PreviewPage) and w.file_path == target_path:
                to_close.append(i)
        for idx in reversed(to_close):
            self.tab_widget.removeTab(idx)
        if to_close:
            logger.debug(f"按路径关闭 {len(to_close)} 个预览 tab：{target_path}")

    def on_tab_close(self, index):
        widget = self.tab_widget.widget(index)

        if hasattr(widget, "can_switch_out"):
            ok = widget.can_switch_out()
            if not ok:
                return

        if isinstance(widget, PreviewPage):
            widget.stop_audio()

        if hasattr(widget, "shutdown"):
            try:
                widget.shutdown()
            except Exception:
                logger.error("tab shutdown 失败", exc_info=True)

        # 日志面板特殊处理：清掉引用
        if isinstance(widget, LogPanel):
            if getattr(self, "log_panel", None) is widget:
                self.log_panel = None
            widget.deleteLater()

        self.tab_widget.removeTab(index)

    def script_editor_tab(self, file_path):
        if not isinstance(file_path, str) or not file_path:
            logger.warning(f"[script_editor_tab] 非法路径: {repr(file_path)}")
            return
        logger.info(f"打开脚本编辑器：{file_path}")
        try:
            editor = editor_script.CFGCommandEditor(file_path=file_path)
            tab_name = f"脚本编辑 - {os.path.basename(file_path)}"
            self.tab_widget.addTab(editor, tab_name)
            self.tab_widget.setCurrentWidget(editor)
            if hasattr(self.fm_page, "recent_widget"):
                self.fm_page.recent_widget.record_file(file_path)
        except Exception:
            logger.error(f"打开脚本编辑器失败：{file_path}", exc_info=True)

    def dialogue_editor_tab(self, file_path, main_win):
        if not isinstance(file_path, str) or not file_path:
            logger.warning(f"[dialogue_editor_tab] 非法路径: {repr(file_path)}")
            return
        logger.info(f"打开对话剧本编辑器：{file_path}")
        try:
            editor = editor_dialog.DialogJsonEditor(file_path=file_path, main_win=main_win)
            tab_name = f"剧本编辑 - {os.path.basename(file_path)}"
            self.tab_widget.addTab(editor, tab_name)
            self.tab_widget.setCurrentWidget(editor)
            if hasattr(self.fm_page, "recent_widget"):
                self.fm_page.recent_widget.record_file(file_path)
        except Exception as e:
            logger.error(f"打开对话剧本编辑器失败：{file_path}", exc_info=True)
            QMessageBox.warning(self, "错误", f"打开剧本编辑器失败：{str(e)}")

    def python_editor_tab(self, file_path, main_win):
        if not isinstance(file_path, str) or not file_path:
            logger.warning(f"[python_editor_tab] 非法路径: {repr(file_path)}")
            return
        logger.info(f"打开 Python 编辑器：{file_path}")
        try:
            editor = editor_python_edit.PyScriptEditor(file_path=file_path)
            tab_name = f"Python 代码编辑 - {os.path.basename(file_path)}"
            self.tab_widget.addTab(editor, tab_name)
            self.tab_widget.setCurrentWidget(editor)
            if hasattr(self.fm_page, "recent_widget"):
                self.fm_page.recent_widget.record_file(file_path)
        except Exception as e:
            logger.error(f"打开 Python 编辑器失败：{file_path}", exc_info=True)
            QMessageBox.warning(self, "错误", f"打开 Python 编辑器失败：{str(e)}")

    def create_new_project(self):
        base_dir = QFileDialog.getExistingDirectory(self, "选择存放位置")
        if not base_dir:
            logger.debug("用户取消了新建项目")
            return

        project_name, ok = QInputDialog.getText(self, "创建新项目", "项目文件夹名称：")
        if not (ok and project_name.strip()):
            logger.debug("用户取消了新建项目（未输入项目名）")
            return

        target_prj_path = os.path.join(base_dir, project_name.strip())

        if os.path.exists(target_prj_path):
            logger.warning(f"创建项目失败：目标已存在 {target_prj_path}")
            QMessageBox.warning(self, "错误", "目标文件夹已存在！")
            return

        logger.info(f"创建新项目：{target_prj_path}")
        self.loading_dialog_window("正在创建项目...", "创建项目中...", False, True)
        try:
            shutil.copytree("res/project_example", target_prj_path)

            game_cfg_path = os.path.join(target_prj_path, "config", "Game.json")
            with open(game_cfg_path, "w", encoding="utf-8") as f:
                json.dump({
                    "name": project_name.strip(),
                    "game_size": [1200, 768],
                    "splash_screen": True,
                    "show_studio_logo": True,
                    "show_made_with_engine": True,
                    "engine_version": self.editor_config["version"]["player"]
                }, f, indent=4, ensure_ascii=False)

            self.open_file_manager_tab_by_path(target_prj_path)
            self.end_loading_dialog_window_timer.start(1500)
            logger.info(f"项目创建成功：{target_prj_path}")
        except Exception as e:
            logger.error(f"创建项目失败：{target_prj_path}", exc_info=True)
            QMessageBox.warning(self, "创建项目失败", str(e))

    def open_project_settings(self):
        if not self.is_opening_project:
            logger.warning("打开项目设置失败：未打开项目")
            QMessageBox.warning(self, "错误", "请先打开项目")
            return
        logger.info("打开项目设置")
        try:
            project_settings_win = editor_project_settings.ProjectConfigEditor(self, self.project_path)
            project_settings_win.show()
        except Exception:
            logger.error("打开项目设置失败", exc_info=True)

    def open_project_main_menu_settings(self):
        if not self.is_opening_project:
            logger.warning("打开主菜单设置失败：未打开项目")
            QMessageBox.warning(self, "错误", "请先打开项目")
            return
        logger.info("打开主菜单设置")
        try:
            json_path = os.path.join(self.project_path, "config", "main_menu.json")
            project_main_menu_settings_win = editor_main_menu_settings.ConfigPopupWindow(self)
            project_main_menu_settings_win.load_json(path=json_path)
            project_main_menu_settings_win.show()
        except Exception as e:
            logger.error("打开主菜单设置失败", exc_info=True)
            QMessageBox.warning(self, "错误", f"打开主菜单设置失败：{str(e)}")

    def project_build(self):
        logger.info("用户触发打包项目")
        self.output_path = ""
        self.is_cancel = False
        build_tool_path = open("caches/build_tool_path.txt", encoding="utf-8").read().strip()
        self.player_path = open("caches/player_path.txt", encoding="utf-8").read().strip()
        self.debug_player_path = open("caches/debug_player_path.txt", encoding="utf-8").read().strip()

        if not os.path.exists(build_tool_path):
            logger.warning(f"打包失败：ABT 不存在 {build_tool_path}")
            QMessageBox.warning(self, "ABT缺失", "请先安装AoiStudioBuildTool扩展")
            return
        if not os.path.exists(self.debug_player_path):
            logger.warning(f"打包失败：播放器不存在 {self.debug_player_path}")
            QMessageBox.warning(self, "播放器缺失", "请先安装播放器扩展")
            return
        if not self.is_opening_project:
            logger.warning("打包失败：未打开项目")
            QMessageBox.warning(self, "错误", "请先打开项目")
            return

        class Briage:
            def __init__(self, i):
                self.i = i

            def build(self, target, dev, path):
                if target == "Windows":
                    if dev:
                        self.i.player_path = self.i.debug_player_path
                    self.i.output_path = path
                conti(self.i)

            def cancel(self):
                self.i.is_cancel = True
                conti(self.i)

        b = Briage(self)
        dia_win = abt_gui.BuildSettingsWindow(b, self)
        dia_win.show()

        def conti(self):
            if self.is_cancel:
                logger.info("用户取消打包")
                return
            if not self.output_path == "":
                logger.info(f"开始打包到 {self.output_path}")
                threading.Thread(
                    target=lambda: self.project_build_thread(self.output_path, build_tool_path, self.player_path),
                    daemon=True
                ).start()
            else:
                logger.info("打包取消（output_path 为空）")

    def project_build_thread(self, output_path, abt_path, pl_path):
        cmd = [abt_path, self.project_path, output_path, pl_path]
        logger.info(f"启动打包进程：{' '.join(cmd)}")
        try:
            subprocess.Popen(cmd, creationflags=subprocess.CREATE_NEW_CONSOLE)
        except Exception as e:
            logger.error(f"启动打包进程失败：{e}", exc_info=True)

    def dragEnterEvent(self, event):
        if not self.is_opening_project:
            event.ignore()
            return
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        file_paths = []
        for url in urls:
            if url.isLocalFile():
                path = url.toLocalFile()
                file_paths.append(path)
        logger.info(f"窗口拖入 {len(file_paths)} 个文件")

        for fp in file_paths:
            if fp.endswith(".aoipackage"):
                logger.info(f"识别为 aoipackage，弹出导入对话框：{fp}")
                try:
                    ent = editor_package_importer.read_bundle_entries(fp)
                    importer = editor_package_importer.AoiPackageImportDialog(fp, ent, self.project_path)
                    importer.exec_()
                except Exception:
                    logger.error(f"导入 aoipackage 失败：{fp}", exc_info=True)
        event.acceptProposedAction()

    def edit_character(self):
        if not self.is_opening_project:
            logger.warning("打开角色编辑器失败：未打开项目")
            QMessageBox.warning(self, "错误", "请先打开项目")
            return
        logger.info("打开角色编辑器")
        try:
            char_path = os.path.join(self.project_path, "config", "characters.json")
            char_editor = editor_character.CharacterEditorWidget(self, char_path)
            char_editor.show()
        except Exception as e:
            logger.error("打开角色编辑器失败", exc_info=True)
            QMessageBox.warning(self, "错误", f"打开角色编辑器失败：{str(e)}")

    def open_ui_editor(self):
        logger.info("打开 UI 编辑器")
        try:
            from editor import editor_ui_editor
            ui_editor_win = editor_ui_editor.UIEditorWindow(self)
            ui_editor_win.show()
        except Exception as e:
            logger.error("打开 UI 编辑器失败", exc_info=True)
            QMessageBox.warning(self, "错误", f"打开 UI 编辑器失败：{str(e)}")

    def open_animation_editor(self, anim_path: str = None):
        logger.info(f"打开动画编辑器：{anim_path}")
        try:
            win = editor_animation.AnimationEditorWindow(self, anim_path=anim_path)
            if self.is_opening_project:
                win.project_path = self.project_path
                win.props_panel.set_project_path(self.project_path)
                if win.anim_file_path:
                    win._refresh_frames()
            if hasattr(self.fm_page, "recent_widget") and isinstance(anim_path, str):
                self.fm_page.recent_widget.record_file(anim_path)
            win.show()
        except Exception as e:
            logger.error("打开动画编辑器失败", exc_info=True)
            QMessageBox.warning(self, "错误", f"打开动画编辑器失败：{str(e)}")

    def open_scene_editor(self, scene_path: str = None):
        logger.info(f"打开场景编辑器：{scene_path}")
        try:
            win = editor_scene.SceneEditorWindow(self, scene_path=scene_path)
            if self.is_opening_project:
                win.set_project_path(self.project_path)
            if hasattr(self.fm_page, "recent_widget") and isinstance(scene_path, str):
                self.fm_page.recent_widget.record_file(scene_path)
            win.show()
        except Exception as e:
            logger.error("打开场景编辑器失败", exc_info=True)
            QMessageBox.warning(self, "错误", f"打开场景编辑器失败：{str(e)}")

    def build_id_file(self):
        if not self.is_opening_project:
            logger.warning("构建剧本索引失败：未打开项目")
            QMessageBox.warning(self, "错误", "请先打开项目")
            return

        logger.info("开始构建剧本索引")
        try:
            res_dir = os.path.join(self.project_path, "res")
            out_index = os.path.join(self.project_path, "config", "dialog_index.json")
            tool_id_builder.build_dialog_index(res_dir, out_index)
            logger.info(f"剧本索引构建完成：{out_index}")
        except Exception:
            logger.error("构建剧本索引失败", exc_info=True)
            return

        for i in range(self.tab_widget.count()):
            w = self.tab_widget.widget(i)
            if isinstance(w, editor_scene_graph.SceneGraphView):
                try:
                    w.reload_graph()
                except Exception:
                    logger.error("刷新总览图失败", exc_info=True)

    def open_scene_graph(self, root_path=None):
        if not self.is_opening_project:
            logger.warning("打开总览图失败：未打开项目")
            QMessageBox.warning(self, "错误", "请先打开项目")
            return
        logger.info(f"打开剧本总览图（root={root_path}）")
        try:
            for i in range(self.tab_widget.count()):
                w = self.tab_widget.widget(i)
                if isinstance(w, editor_scene_graph.SceneGraphView) and w.project_path == self.project_path:
                    if root_path is not None:
                        w.root_ref = root_path
                    w.reload_graph()
                    self.tab_widget.setCurrentIndex(i)
                    return
            view = editor_scene_graph.SceneGraphView(
                self.project_path, owner=self, root_ref=root_path)
            tab_name = "剧本总览图" + (
                f" - {os.path.basename(root_path)}" if root_path else "")
            self.tab_widget.addTab(view, tab_name)
            self.tab_widget.setCurrentWidget(view)
        except Exception as e:
            logger.error("打开剧本总览图失败", exc_info=True)
            QMessageBox.warning(self, "错误", f"打开剧本总览图失败：{str(e)}")

    def install_aoi_file(self):
        res = QFileDialog.getOpenFileName(self, "选择扩展包", "", "AoiStudio扩展包 (*.aoi)")
        aoi_file_path = res[0]
        if not aoi_file_path:
            logger.debug("用户取消了安装扩展")
            return

        logger.info(f"安装扩展：{aoi_file_path}")
        temp_dir = "temp"

        try:
            if os.path.exists(temp_dir):
                shutil.rmtree(temp_dir)
            os.makedirs(temp_dir, exist_ok=True)

            with zipfile.ZipFile(aoi_file_path, "r") as zf:
                zf.extractall(temp_dir)

            info_path = os.path.join(temp_dir, "info.json")
            file_info = json.load(open(info_path, "r", encoding="utf-8"))
            logger.info(f"扩展类型：{file_info.get('type')}，版本：{file_info.get('version')}")

            if file_info["type"] == "player":
                shutil.copyfile(
                    os.path.join(temp_dir, "player.exe"),
                    open("caches/player_path.txt", "r", encoding="utf-8").read()
                )
                shutil.copyfile(
                    os.path.join(temp_dir, "debug_player.exe"),
                    open("caches/debug_player_path.txt", "r", encoding="utf-8").read()
                )

                cfg = json.load(open("config/editor.json", "r", encoding="utf-8"))
                cfg["version"]["player"] = file_info["version"]
                with open("config/editor.json", "w", encoding="utf-8") as f:
                    json.dump(cfg, f, indent=4)

                self.editor_config = cfg
                self.setWindowTitle(
                    f"AoiStudio Editor {self.editor_config['platform']['name']} {self.editor_config['version']['editor_ui']} - {self.editor_config['version']['player']}"
                )
                logger.info(f"播放器扩展安装完成，版本：{file_info['version']}")
                QMessageBox.information(self, "成功", "播放器扩展安装完成")

            elif file_info["type"] == "abt":
                shutil.copyfile(
                    os.path.join(temp_dir, "abt.exe"),
                    open("caches/build_tool_path.txt", "r", encoding="utf-8").read()
                )

                cfg = json.load(open("config/editor.json", "r", encoding="utf-8"))
                cfg["version"]["abt"] = file_info["version"]
                with open("config/editor.json", "w", encoding="utf-8") as f:
                    json.dump(cfg, f, indent=4)

                logger.info(f"ABT 打包工具安装完成，版本：{file_info['version']}")
                QMessageBox.information(self, "成功", "ABT打包工具安装完成")

            elif file_info["type"] == "debugger":
                shutil.copyfile(
                    os.path.join(temp_dir, "debugger.exe"),
                    open("caches/debugger_path.txt", "r", encoding="utf-8").read()
                )
                logger.info("调试器安装完成")
                QMessageBox.information(self, "成功", "调试器安装完成")

            elif file_info["type"] == "plugin":
                if not self.is_opening_project:
                    logger.warning("安装插件失败：未打开项目")
                    QMessageBox.warning(self, "错误", "安装插件请先打开项目")
                    shutil.rmtree(temp_dir)
                    return

                plugin_info = json.load(open(os.path.join(temp_dir, "plugin_info.json"), "r", encoding="utf-8"))
                plugin_target_folder = os.path.join(self.project_path, "plugins")
                os.makedirs(plugin_target_folder, exist_ok=True)
                dst_plugin = os.path.join(plugin_target_folder, f"{plugin_info['name']}.aoi")
                shutil.copyfile(aoi_file_path, dst_plugin)
                logger.info(f"插件安装完成：{plugin_info['name']} -> {dst_plugin}")
                QMessageBox.information(self, "成功", "插件安装完成")

            else:
                logger.warning(f"未知扩展类型：{file_info['type']}")
                QMessageBox.warning(self, "错误", "不识别的扩展类型")

            shutil.rmtree(temp_dir)

        except Exception as e:
            logger.error(f"安装扩展失败：{aoi_file_path}", exc_info=True)
            if os.path.exists(temp_dir):
                shutil.rmtree(temp_dir)
            QMessageBox.warning(self, "安装扩展失败", str(e))

    def show_documentation(self):
        logger.info("打开文档")
        try:
            doc_win = editor_doc_view.DocViewerWindow(self)
            doc_win.show()
        except Exception:
            logger.error("打开文档失败", exc_info=True)

    def open_plugin_manager(self):
        if not self.is_opening_project:
            logger.warning("打开插件管理失败：未打开项目")
            QMessageBox.warning(self, "错误", "请先打开项目")
            return
        logger.info("打开插件管理器")
        try:
            win = editor_plugin_manager.PluginManagerWindow(self, self.project_path)
            win.show()
        except Exception as e:
            logger.error("打开插件管理失败", exc_info=True)
            QMessageBox.warning(self, "错误", f"打开插件管理失败：{str(e)}")

    def _reload_editor_plugins(self):
        if not self.is_opening_project or not self.project_path:
            return
        try:
            if self.plugin_host is None:
                self.plugin_host = editor_plugin_host.EditorPluginHost(self, self.plugins_menu)
            self.plugin_host.reload(self.project_path)
            logger.info(f"编辑器侧插件已重载：{self.project_path}")
        except Exception:
            logger.error("重载编辑器插件失败", exc_info=True)

    def closeEvent(self, event):
        logger.info("AoiStudio Editor 正在退出")
        if self.plugin_host is not None:
            try:
                self.plugin_host.shutdown()
            except Exception:
                logger.error("关闭插件宿主失败", exc_info=True)
        super().closeEvent(event)
        logger.info("=" * 60)


if __name__ == "__main__":
    try:
        app = QApplication(sys.argv)
        win = MainEditorWindow()
        loading_dialog = editor_dialog_loading.LoadingDialog(win, "启动编辑器", "正在打开AoiStudio Editor...", False,
                                                             True)
        rect = win.geometry()
        loading_dialog.adjustSize()
        screen = loading_dialog.screen() or QGuiApplication.primaryScreen()
        geo = screen.availableGeometry()

        c_x = geo.x() + (geo.width() - loading_dialog.width()) // 2
        c_y = geo.y() + (geo.height() - loading_dialog.height()) // 2
        loading_dialog.show()
        loading_dialog.move(c_x, c_y)

        a = QTimer(win)
        b = QTimer(win)
        a.timeout.connect(loading_dialog.destroy)
        b.timeout.connect(win.show)
        b.start(5500)
        a.start(5000)
        if len(sys.argv) >= 2:
            win.open_file_manager_tab(sys.argv[1])
        app.exec()
    except Exception:
        tb = traceback.format_exc()
        AoiStudioCrasher.main(tb)