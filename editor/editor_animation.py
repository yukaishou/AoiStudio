"""
AoiStudio 动画编辑器
支持 tile_animation（瓦片）/ split_animation（分片）两种类型
"""

import os
import json
import traceback

from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QSplitter, QPushButton, QLabel, QLineEdit,
    QSpinBox, QDoubleSpinBox, QCheckBox,
    QFileDialog, QMessageBox, QGroupBox, QFormLayout,
    QListWidget, QListWidgetItem, QAbstractItemView,
    QScrollArea, QComboBox, QInputDialog
)
from PySide6.QtCore import Qt, QTimer, Signal, QSize
from PySide6.QtGui import QPixmap, QPainter, QPen, QBrush, QColor, QIcon


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def _to_qpix(data: bytes) -> QPixmap:
    """把 PIL-free 的字节流（用 QImage 加载）转 QPixmap。"""
    from PySide6.QtGui import QImage
    img = QImage.fromData(data)
    return QPixmap.fromImage(img)


def load_split_frames(project_path: str, anim_data: dict):
    """分片动画：依次读取 path/0.png, path/1.png ..."""
    base = anim_data.get("path", "")
    n = int(anim_data.get("frames", 0))
    frames = []
    for i in range(n):
        fp = os.path.join(project_path, "res", base, f"{i}.png")
        try:
            with open(fp, "rb") as f:
                frames.append(_to_qpix(f.read()))
        except Exception:
            frames.append(QPixmap())
    return frames


def load_tile_frames(project_path: str, anim_data: dict):
    """瓦片动画：大图按 raw×rate 行列切帧，每格 width×height。"""
    base = anim_data.get("path", "")
    raw = int(anim_data.get("raw", 1))
    rate = int(anim_data.get("rate", 1))
    w = int(anim_data.get("width", 32))
    h = int(anim_data.get("height", 32))
    n = int(anim_data.get("frames", raw * rate))

    fp = os.path.join(project_path, "res", base)
    try:
        with open(fp, "rb") as f:
            full = _to_qpix(f.read())
    except Exception:
        return [QPixmap() for _ in range(n)]

    frames = []
    for i in range(raw):
        for j in range(rate):
            if len(frames) >= n:
                break
            x, y = j * w, i * h
            if x + w > full.width() or y + h > full.height():
                frames.append(QPixmap())
            else:
                frames.append(full.copy(x, y, w, h))
        if len(frames) >= n:
            break
    while len(frames) < n:
        frames.append(QPixmap())
    return frames


def parse_keys(s: str):
    """将 '1,5,7' 解析为 [1, 5, 7]"""
    s = s.strip()
    if not s:
        return []
    parts = [p.strip() for p in s.replace("，", ",").split(",")]
    keys = []
    for p in parts:
        try:
            keys.append(int(float(p)))
        except ValueError:
            pass
    return keys


def format_keys(keys: list) -> str:
    return ",".join(str(k) for k in keys) if keys else ""


# ---------------------------------------------------------------------------
# 帧缩略图列表
# ---------------------------------------------------------------------------

class FrameThumbList(QListWidget):
    """横向帧缩略图，点击可定位当前帧。"""
    frame_clicked = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setViewMode(QListWidget.IconMode)
        self.setFixedWidth(260)
        self.setResizeMode(QListWidget.Adjust)
        self.setIconSize(QSize(100, 100))
        self.setSelectionMode(QAbstractItemView.SingleSelection)
        self.itemClicked.connect(self._on_item_clicked)

    def _on_item_clicked(self, item: QListWidgetItem):
        self.frame_clicked.emit(item.data(Qt.UserRole))

    def clear_all(self):
        self.clear()

    def load_frames(self, pixmaps: list):
        self.clear()
        grid_rows_per_frame = len(pixmaps)
        for i, pm in enumerate(pixmaps):
            item = QListWidgetItem()
            item.setText(f"{i:02d}")
            if not pm.isNull():
                # 预览用略缩小图，防止超小帧看不清
                preview = pm.scaled(
                    100, 100,
                    Qt.KeepAspectRatio,
                    Qt.SmoothTransformation
                )
                item.setIcon(QIcon(preview))
            item.setData(Qt.UserRole, i)
            self.addItem(item)


# ---------------------------------------------------------------------------
# 右侧属性面板
# ---------------------------------------------------------------------------

class AnimationPropertiesPanel(QWidget):
    """动画属性编辑面板，tile / split 字段动态显隐。"""

    property_changed = Signal(dict)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.anim_type = "tile"  # "tile" or "split"
        self.project_path = ""
        self._loading = False
        self.init_ui()

    def init_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)

        # 动画类型
        type_group = QGroupBox("动画类型")
        type_layout = QFormLayout()
        self.type_combo = QComboBox()
        self.type_combo.addItems(["tile_animation（瓦片）", "split_animation（分片）"])
        self.type_combo.currentIndexChanged.connect(self._on_type_changed)
        type_layout.addRow("类型:", self.type_combo)
        type_group.setLayout(type_layout)
        layout.addWidget(type_group)

        # 资源路径
        path_group = QGroupBox("资源路径")
        path_layout = QFormLayout()
        self.path_edit = QLineEdit()
        self.path_edit.setPlaceholderText("相对 res/ 的路径，如 scene_objects/sunflower")
        self.btn_browse = QPushButton("浏览")
        self.btn_browse.clicked.connect(self._browse_path)
        path_row = QHBoxLayout()
        path_row.addWidget(self.path_edit)
        path_row.addWidget(self.btn_browse)
        path_layout.addRow("路径:", path_row)
        self.path_edit.textChanged.connect(self._on_any_change)
        path_group.setLayout(path_layout)
        layout.addWidget(path_group)

        # tile 专有
        self.tile_group = QGroupBox("瓦片切分参数")
        tile_layout = QFormLayout()
        self.raw_spin = QSpinBox(); self.raw_spin.setRange(1, 99)
        self.rate_spin = QSpinBox(); self.rate_spin.setRange(1, 99)
        self.width_spin = QSpinBox(); self.width_spin.setRange(1, 9999)
        self.height_spin = QSpinBox(); self.height_spin.setRange(1, 9999)
        self.frames_spin_tile = QSpinBox(); self.frames_spin_tile.setRange(0, 9999); self.frames_spin_tile.setSuffix(" 帧")
        self.raw_spin.valueChanged.connect(self._on_any_change)
        self.rate_spin.valueChanged.connect(self._on_any_change)
        self.width_spin.valueChanged.connect(self._on_any_change)
        self.height_spin.valueChanged.connect(self._on_any_change)
        self.frames_spin_tile.valueChanged.connect(self._on_any_change)
        tile_layout.addRow("行数 (raw):", self.raw_spin)
        tile_layout.addRow("列数 (rate):", self.rate_spin)
        tile_layout.addRow("帧宽 (px):", self.width_spin)
        tile_layout.addRow("帧高 (px):", self.height_spin)
        tile_layout.addRow("总帧数:", self.frames_spin_tile)
        self.tile_group.setLayout(tile_layout)
        layout.addWidget(self.tile_group)

        # split 专有
        self.split_group = QGroupBox("分片参数")
        split_layout = QFormLayout()
        self.frames_spin_split = QSpinBox(); self.frames_spin_split.setRange(0, 9999); self.frames_spin_split.setSuffix(" 帧")
        self.frames_spin_split.valueChanged.connect(self._on_any_change)
        split_layout.addRow("总帧数:", self.frames_spin_split)
        self.split_group.setLayout(split_layout)
        layout.addWidget(self.split_group)

        # 播放参数
        play_group = QGroupBox("播放参数")
        play_layout = QFormLayout()
        self.speed_spin = QDoubleSpinBox(); self.speed_spin.setRange(0.01, 100); self.speed_spin.setValue(1.0); self.speed_spin.setDecimals(3)
        self.speed_spin.setSuffix("x")
        self.frame_duration_spin = QDoubleSpinBox(); self.frame_duration_spin.setRange(0.001, 10); self.frame_duration_spin.setValue(0.1); self.frame_duration_spin.setDecimals(3)
        self.frame_duration_spin.setSuffix(" s")
        self.loop_check = QCheckBox("循环播放")
        self.autoplay_check = QCheckBox("自动播放")
        self.speed_spin.valueChanged.connect(self._on_any_change)
        self.frame_duration_spin.valueChanged.connect(self._on_any_change)
        self.loop_check.stateChanged.connect(self._on_any_change)
        self.autoplay_check.stateChanged.connect(self._on_any_change)
        play_layout.addRow("速度倍率:", self.speed_spin)
        play_layout.addRow("帧时长:", self.frame_duration_spin)
        play_layout.addRow("", self.loop_check)
        play_layout.addRow("", self.autoplay_check)
        play_group.setLayout(play_layout)
        layout.addWidget(play_group)

        # keys
        keys_group = QGroupBox("帧键 (keys)")
        keys_layout = QFormLayout()
        self.keys_edit = QLineEdit()
        self.keys_edit.setPlaceholderText("逗号分隔，如 0,3,7（可留空）")
        self.keys_edit.textChanged.connect(self._on_any_change)
        keys_layout.addRow("keys:", self.keys_edit)
        keys_group.setLayout(keys_layout)
        layout.addWidget(keys_group)

        layout.addStretch()

        self._update_visibility()

    def _on_type_changed(self):
        self._update_visibility()
        self._on_any_change()

    def _update_visibility(self):
        is_tile = self.type_combo.currentText().startswith("tile")
        self.anim_type = "tile" if is_tile else "split"
        self.tile_group.setVisible(is_tile)
        self.split_group.setVisible(not is_tile)

    def set_type(self, anim_type: str):
        """anim_type: 'tile' or 'split'"""
        idx = 0 if anim_type == "tile" else 1
        self.type_combo.blockSignals(True)
        self.type_combo.setCurrentIndex(idx)
        self.type_combo.blockSignals(False)
        self._update_visibility()

    def set_project_path(self, p: str):
        self.project_path = p

    def _browse_path(self):
        # 浏览到 res/ 目录
        root = os.path.join(self.project_path, "res") if self.project_path else self.project_path
        self.anim_type == "tile"
        if self.type_combo.currentText().startswith("tile"):
            fp = QFileDialog.getOpenFileName(
                self, "选择贴图（相对 res/）", root,
                "图片 (*.png *.jpg *.jpeg *.bmp)"
            )[0]
            if fp:
                rel = os.path.relpath(fp, os.path.join(self.project_path, "res")).replace("\\", "/")
                self.path_edit.blockSignals(True)
                self.path_edit.setText(rel)
                self.path_edit.blockSignals(False)
                self._on_any_change()
        else:
            dp = QFileDialog.getExistingDirectory(self, "选择帧目录（相对 res/）", root)
            if dp:
                rel = os.path.relpath(dp, os.path.join(self.project_path, "res")).replace("\\", "/")
                self.path_edit.blockSignals(True)
                self.path_edit.setText(rel)
                self.path_edit.blockSignals(False)
                self._on_any_change()

    def load_data(self, data: dict, project_path: str):
        """从 .anim JSON dict 填充面板。"""
        self._loading = True
        self.project_path = project_path
        try:
            is_tile = "raw" in data
            self.set_type("tile" if is_tile else "split")

            self.path_edit.blockSignals(True)
            self.path_edit.setText(data.get("path", ""))
            self.path_edit.blockSignals(False)

            self.raw_spin.blockSignals(True)
            self.rate_spin.blockSignals(True)
            self.width_spin.blockSignals(True)
            self.height_spin.blockSignals(True)
            self.frames_spin_tile.blockSignals(True)
            self.frames_spin_split.blockSignals(True)
            self.speed_spin.blockSignals(True)
            self.frame_duration_spin.blockSignals(True)
            self.loop_check.blockSignals(True)
            self.autoplay_check.blockSignals(True)
            self.keys_edit.blockSignals(True)

            self.raw_spin.setValue(int(data.get("raw", 1)))
            self.rate_spin.setValue(int(data.get("rate", 1)))
            self.width_spin.setValue(int(data.get("width", 32)))
            self.height_spin.setValue(int(data.get("height", 32)))
            n = int(data.get("frames", 0))
            self.frames_spin_tile.setValue(n)
            self.frames_spin_split.setValue(n)
            self.speed_spin.setValue(float(data.get("speed", 1.0)))
            # frame_duration 或 duration（兼容）
            fd = data.get("frame_duration")
            if fd is None:
                raw_dur = data.get("duration")
                if raw_dur is not None and n > 0:
                    fd = float(raw_dur) / n
                else:
                    fd = 0.1
            self.frame_duration_spin.setValue(float(fd))
            self.loop_check.setChecked(bool(data.get("loop", False)))
            self.autoplay_check.setChecked(bool(data.get("auto_play", False)))
            self.keys_edit.setText(format_keys(data.get("keys", [])))
        finally:
            self.raw_spin.blockSignals(False)
            self.rate_spin.blockSignals(False)
            self.width_spin.blockSignals(False)
            self.height_spin.blockSignals(False)
            self.frames_spin_tile.blockSignals(False)
            self.frames_spin_split.blockSignals(False)
            self.speed_spin.blockSignals(False)
            self.frame_duration_spin.blockSignals(False)
            self.loop_check.blockSignals(False)
            self.autoplay_check.blockSignals(False)
            self.keys_edit.blockSignals(False)
            self._loading = False

    def _on_any_change(self):
        if self._loading:
            return
        self.property_changed.emit(self.get_data())

    def get_data(self) -> dict:
        d = {
            "speed": self.speed_spin.value(),
            "frame_duration": self.frame_duration_spin.value(),
            "path": self.path_edit.text().strip().replace("\\", "/"),
            "loop": self.loop_check.isChecked(),
            "auto_play": self.autoplay_check.isChecked(),
            "keys": parse_keys(self.keys_edit.text()),
        }
        if self.anim_type == "tile":
            d["raw"] = self.raw_spin.value()
            d["rate"] = self.rate_spin.value()
            d["width"] = self.width_spin.value()
            d["height"] = self.height_spin.value()
            d["frames"] = self.frames_spin_tile.value()
        else:
            d["frames"] = self.frames_spin_split.value()
        return d


# ---------------------------------------------------------------------------
# 预览控件（绘制棋盘格 + 当前帧）
# ---------------------------------------------------------------------------

class FramePreviewWidget(QWidget):
    """显示当前帧，背景棋盘格表示透明，支持自适应缩放。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(140, 140)
        self._pix: QPixmap | None = None
        self._frame_idx = -1
        self._total = 0

    def set_frame(self, pm: QPixmap, idx: int, total: int):
        self._pix = pm
        self._frame_idx = idx
        self._total = total
        self.update()

    def paintEvent(self, e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(220, 220, 220))
        # 棋盘格
        square = 16
        for y in range(0, self.height(), square):
            for x in range(0, self.width(), square):
                if (x // square + y // square) % 2 == 0:
                    p.fillRect(x, y, square, square, QColor(200, 200, 200))
                else:
                    p.fillRect(x, y, square, square, QColor(230, 230, 230))
        # 当前帧
        if self._pix and not self._pix.isNull():
            scaled = self._pix.scaled(
                self.width() - 24, self.height() - 24,
                Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
            x = (self.width() - scaled.width()) // 2
            y = (self.height() - scaled.height()) // 2
            p.drawPixmap(x, y, scaled)
        p.end()


# ---------------------------------------------------------------------------
# 主窗口
# ---------------------------------------------------------------------------

class AnimationEditorWindow(QMainWindow):
    """动画编辑器主窗口。"""

    def __init__(self, parent=None, anim_path: str = None):
        super().__init__(parent)
        self.setWindowTitle("AoiStudio 动画编辑器")
        self.resize(1100, 720)

        self.project_path: str = ""
        self.anim_file_path: str | None = None
        self.anim_data: dict = {}
        self._frames_cache: list = []
        self._current_idx: int = 0
        self._playing: bool = False
        self._play_timer = QTimer()
        self._play_timer.timeout.connect(self._tick)

        self._build_ui()

        if anim_path and os.path.isfile(anim_path):
            # 从文件管理器右键打开时，自动推断 project_path 为父目录链
            self._load_file_auto_project(anim_path)

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(0, 0, 0, 0)

        # 工具栏
        toolbar = QHBoxLayout()
        btn_new = QPushButton("新建")
        btn_new.clicked.connect(self._new_anim)
        btn_open = QPushButton("打开")
        btn_open.clicked.connect(self._open_anim)
        btn_save = QPushButton("保存")
        btn_save.clicked.connect(self._save_anim)
        btn_save_as = QPushButton("另存为")
        btn_save_as.clicked.connect(self._save_anim_as)
        toolbar.addWidget(btn_new)
        toolbar.addWidget(btn_open)
        toolbar.addWidget(btn_save)
        toolbar.addWidget(btn_save_as)
        toolbar.addStretch()
        self.path_label = QLabel("")
        self.path_label.setStyleSheet("color: #888; padding: 2px 8px;")
        toolbar.addWidget(self.path_label)
        root_layout.addLayout(toolbar)

        # 主分割
        splitter = QSplitter(Qt.Horizontal)

        # 左侧：预览 + 帧列表
        left_widget = QWidget()
        left_h = QHBoxLayout(left_widget)
        left_h.setContentsMargins(4, 4, 4, 4)

        self.preview_widget = FramePreviewWidget()
        left_h.addWidget(self.preview_widget, 1)

        self.frame_list = FrameThumbList()
        self.frame_list.frame_clicked.connect(self._on_frame_thumb_clicked)
        left_h.addWidget(self.frame_list)
        splitter.addWidget(left_widget)

        # 右侧：属性面板
        self.props_panel = AnimationPropertiesPanel()
        self.props_panel.property_changed.connect(self._on_prop_changed)
        splitter.addWidget(self.props_panel)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 1)
        root_layout.addWidget(splitter, 1)

        # 底部播放控制条
        ctrl_bar = QHBoxLayout()
        self.btn_play = QPushButton("▶ 播放")
        self.btn_play.clicked.connect(self._toggle_play)
        self.btn_stop = QPushButton("■ 停止")
        self.btn_stop.clicked.connect(self._stop_play)
        self.frame_label = QLabel("帧: 0 / 0")
        self.frame_label.setAlignment(Qt.AlignCenter)
        self.frame_label.setMinimumWidth(120)
        ctrl_bar.addWidget(self.btn_play)
        ctrl_bar.addWidget(self.btn_stop)
        ctrl_bar.addWidget(self.frame_label)
        ctrl_bar.addStretch()
        root_layout.addLayout(ctrl_bar)

    # ------------------------------------------------------------------
    # 文件操作
    # ------------------------------------------------------------------

    def _new_anim(self):
        anim_type, ok = QInputDialog.getItem(
            self, "新建动画", "选择动画类型：",
            ["tile_animation（瓦片）", "split_animation（分片）"],
            0, False
        )
        if not ok:
            return
        is_tile = anim_type.startswith("tile")
        name, ok2 = QInputDialog.getText(self, "新建动画", "动画名称（保存时的文件名）：")
        if ok2 and name.strip():
            self.anim_file_path = None
            self.props_panel.set_type("tile" if is_tile else "split")
            # 重置默认值
            self.props_panel.load_data({}, self.project_path)
            self.props_panel.set_type("tile" if is_tile else "split")
            self._refresh_frames()

    def _open_anim(self):
        if not self.project_path:
            QMessageBox.warning(self, "提示", "请先在编辑器中打开项目，或从文件管理器右键打开 .anim 文件。")
            return
        fp = QFileDialog.getOpenFileName(
            self, "打开动画文件",
            os.path.join(self.project_path, "res"),
            "动画文件 (*.anim)"
        )[0]
        if fp:
            self._load_file(fp)

    def _load_file_auto_project(self, anim_path: str):
        """从文件管理器右键打开时，自动推断 project_path。"""
        # anim_path 应该是 .../project/res/xxx.anim
        # 向上找含 "res" 的目录
        d = os.path.dirname(os.path.abspath(anim_path))
        parts = os.path.normpath(d).split(os.sep)
        # 找最后一个 "res" 段
        for i in range(len(parts) - 1, -1, -1):
            if parts[i] == "res":
                self.project_path = os.sep.join(parts[:i])
                break
        else:
            # fallback：直接以 anim 文件所在目录的上级为 project
            self.project_path = os.path.dirname(d)
        self._load_file(anim_path)

    def _load_file(self, fp: str):
        try:
            with open(fp, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            QMessageBox.warning(self, "打开失败", f"读取失败：{e}")
            return
        self.anim_file_path = fp
        self.anim_data = dict(data)
        self.props_panel.set_project_path(self.project_path)
        self.props_panel.load_data(data, self.project_path)
        self.path_label.setText(os.path.basename(fp))
        self._refresh_frames()
        self._play_timer.stop()
        self._playing = False
        self.btn_play.setText("▶ 播放")
        self._show_frame(0)

    def _save_anim(self):
        if not self.anim_file_path:
            self._save_anim_as()
            return
        self._do_save(self.anim_file_path)

    def _save_anim_as(self):
        if not self.project_path:
            QMessageBox.warning(self, "提示", "请先在编辑器中打开项目。")
            return
        fp = QFileDialog.getSaveFileName(
            self, "保存动画文件",
            os.path.join(self.project_path, "res"),
            "动画文件 (*.anim)"
        )[0]
        if fp:
            if not fp.endswith(".anim"):
                fp += ".anim"
            self.anim_file_path = fp
            self._do_save(fp)

    def _do_save(self, fp: str):
        try:
            data = self.props_panel.get_data()
            with open(fp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=4)
            QMessageBox.information(self, "成功", f"已保存：{os.path.basename(fp)}")
            self.path_label.setText(os.path.basename(fp))
        except Exception as e:
            traceback.print_exc()
            QMessageBox.warning(self, "保存失败", str(e))

    # ------------------------------------------------------------------
    # 帧加载 & 刷新
    # ------------------------------------------------------------------

    def _refresh_frames(self):
        """根据当前属性重新加载帧图片，更新预览和帧列表。"""
        self._play_timer.stop()
        self._playing = False
        self.btn_play.setText("▶ 播放")
        self._frames_cache = []
        try:
            d = self.props_panel.get_data()
            if self.project_path:
                if self.props_panel.anim_type == "tile":
                    self._frames_cache = load_tile_frames(self.project_path, d)
                else:
                    self._frames_cache = load_split_frames(self.project_path, d)
        except Exception as e:
            print("load frames error:", e)
        idx = min(self._current_idx, max(len(self._frames_cache) - 1, 0))
        self._current_idx = max(0, idx)
        self._show_frame(self._current_idx)
        self._update_frame_list()

    def _update_frame_list(self):
        self.frame_list.load_frames(self._frames_cache)

    def _show_frame(self, idx: int):
        if not self._frames_cache or idx < 0 or idx >= len(self._frames_cache):
            self.preview_widget.set_frame(QPixmap(), idx, len(self._frames_cache))
        else:
            self.preview_widget.set_frame(self._frames_cache[idx], idx, len(self._frames_cache))
        self.frame_label.setText(f"帧: {idx} / {max(len(self._frames_cache) - 1, 0)}"
                                 if self._frames_cache else "帧: 0 / 0")

    # ------------------------------------------------------------------
    # 播放控制
    # ------------------------------------------------------------------

    def _on_prop_changed(self, d: dict):
        # 路径或帧数变化时才重新加载帧
        self._refresh_frames()

    def _toggle_play(self):
        if self._playing:
            self._stop_play()
        else:
            if not self._frames_cache:
                QMessageBox.information(self, "提示", "没有可播放的帧，请先配置并加载帧图片。")
                return
            self._playing = True
            self.btn_play.setText("⏸ 暂停")
            interval_ms = max(
                int(self.props_panel.frame_duration_spin.value() * 1000),
                16  # 最高 60fps
            )
            self._play_timer.start(interval_ms)

    def _stop_play(self):
        self._playing = False
        self._play_timer.stop()
        self.btn_play.setText("▶ 播放")
        self._current_idx = 0
        self._show_frame(0)

    def _tick(self):
        if not self._frames_cache:
            self._stop_play()
            return
        n = len(self._frames_cache)
        self._current_idx += 1
        if self._current_idx >= n:
            if self.props_panel.loop_check.isChecked():
                self._current_idx = 0
            else:
                self._current_idx = n - 1
                self._stop_play()
        self._show_frame(self._current_idx)
        # 同步帧列表选中
        if self._current_idx < n:
            item = self.frame_list.item(self._current_idx)
            if item:
                self.frame_list.setCurrentItem(item)

    def _on_frame_thumb_clicked(self, idx: int):
        # 点击缩略图暂停播放并跳转到该帧
        self._stop_play()
        self._current_idx = idx
        self._show_frame(idx)


# ---------------------------------------------------------------------------
# 独立运行入口（测试用）
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    # 测试：用项目内的示例 .anim
    test_path = os.path.join(os.path.dirname(__file__), "..", "engine_src", "res", "animation", "testing_spilt_animation.anim")
    if os.path.isfile(test_path):
        win = AnimationEditorWindow(anim_path=os.path.abspath(test_path))
    else:
        win = AnimationEditorWindow()
    win.show()
    sys.exit(app.exec())