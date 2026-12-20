"""
AoiStudio GameObject / Components 场景编辑器

编辑引擎运行时 g_o_manager.load_scene() 消费的 .scene.json 文件。

场景文件结构（与 engine_src/engine/g_o/g_o_manager.py、game_object_base.py 对齐）：
{
  "game_objects": [
    {
      "name": "Object",
      "active": true,
      "parent": null,
      "tags": [],
      "transform": { "position": [0, 0], "rotation": 0.0, "scale": [1, 1] },
      "components": [
        { "name": "SpriteRenderer", "active": true, "properties": { ... } }
      ]
    }
  ]
}

内置组件（COMPONENTS_MAP）：SpriteRenderer / AudioPlayer / CollisionBox / Animator / GlobalUIRoot。
自定义组件：name 为脚本相对路径（如 "scripts/xxx.py"），运行时用 ScriptBase 加载。
"""

import os
import sys
import json
import copy
import traceback

from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QFormLayout,
    QSplitter, QPushButton, QLabel, QLineEdit, QSpinBox, QDoubleSpinBox,
    QCheckBox, QComboBox, QPlainTextEdit, QListWidget, QListWidgetItem,
    QGroupBox, QFileDialog, QMessageBox, QInputDialog, QScrollArea,
    QTreeWidget, QTreeWidgetItem, QMenu,
)
from PySide6.QtCore import Qt, QRectF, QPointF, QSize, QTimer, QEvent
from PySide6.QtGui import QPixmap, QPainter, QColor, QPen, QBrush, QFont, QIcon, QAction

# 仓库根目录：用于把 editor / engine_src 作为包导入（独立运行本文件时兜底）
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)


import contextlib


@contextlib.contextmanager
def _chdir(path):
    """临时切换 cwd（引擎资源按 res/ 相对路径加载），退出时还原。"""
    prev = os.getcwd()
    switched = False
    try:
        if path and os.path.isdir(path):
            os.chdir(path)
            switched = True
        yield
    finally:
        if switched:
            try:
                os.chdir(prev)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 组件元数据：与引擎 COMPONENTS_MAP 及各组件 __init__ 读取的 properties 对齐
# ---------------------------------------------------------------------------

# 每个内置组件的可编辑字段： key -> (kind, default, ...)
#   kind: "path" 资源相对路径  "int"  "float"  "bool"  "choice" (带选项列表)
COMPONENT_SCHEMAS = {
    "SpriteRenderer": {
        "image_path": ("path", ""),
        "alpha": ("int", 255, 0, 255),
        "size_mode": ("choice", "auto", ["auto", "stretch", "fill", "contain", "cover"]),
        "image_center": ("bool", True),
    },
    "AudioPlayer": {
        "sound_path": ("path", ""),
        "volume": ("float", 0.5, 0.0, 1.0),
        "loops": ("int", 0, -1, 9999),
        "auto_play": ("bool", True),
    },
    "CollisionBox": {
        "width": ("int", 100, 1, 99999),
        "height": ("int", 100, 1, 99999),
        "draw": ("bool", False),
    },
    "Animator": {
        "animation_path": ("path", ""),
        "animation_speed": ("float", 1.0, 0.0, 100.0),
        "animation_loop": ("bool", False),
        "frame_duration": ("float", 0.1, 0.0, 100.0),
    },
    "GlobalUIRoot": {},
}

# 组件在树中的中文名（仅展示用）
COMPONENT_LABEL = {
    "SpriteRenderer": "精灵渲染 SpriteRenderer",
    "AudioPlayer": "音频播放 AudioPlayer",
    "CollisionBox": "碰撞盒 CollisionBox",
    "Animator": "动画Animator",
    "GlobalUIRoot": "全局UI根节点 GlobalUIRoot",
}

BUILTIN_COMPONENT_NAMES = list(COMPONENT_SCHEMAS.keys())


def default_properties(comp_name: str) -> dict:
    """返回内置组件的默认 properties；自定义组件返回空 dict。"""
    schema = COMPONENT_SCHEMAS.get(comp_name)
    if schema is None:
        return {}
    return {k: spec[1] for k, spec in schema.items()}


def make_new_game_object(name: str) -> dict:
    """创建一个默认 GameObject 数据（含一个 SpriteRenderer，方便立即看到效果）。"""
    return {
        "name": name,
        "active": True,
        "parent": None,
        "tags": [],
        "transform": {"position": [0, 0], "rotation": 0.0, "scale": [1, 1]},
        "components": [
            {"name": "SpriteRenderer", "active": True,
             "properties": default_properties("SpriteRenderer")}
        ],
    }


# ---------------------------------------------------------------------------
# 场景预览：直接内嵌运行时引擎（GalgameWidget），叠加编辑层做点选/拖拽/右键
# ---------------------------------------------------------------------------

class ScenePreview(QWidget):
    """用 editor.runtime_to_editor.game_lablel.GalgameWidget 承载真实引擎画面。

    - 引擎以 headless 模式跑在 Qt 定时器里，每帧 g_o_manager.render，
      SpriteRenderer 按「相对屏幕中心」绘制，与运行时表现一致。
    - 编辑器的 game_objects[...]["transform"] 直接作为引擎 GameObject 的
      transform 引用，因此位置/缩放改动无需重建，引擎下一帧自动生效。
    - 结构性/属性改动通过 update() 触发一次去抖后的场景重建（_sync_engine）。
    """

    def __init__(self, host):
        super().__init__()
        self.host = host          # SceneEditorWindow
        self.setMinimumSize(360, 240)
        self._widget = None       # GalgameWidget
        self._overlay = None      # EditOverlay
        self._started = False
        self._failed = False
        self._size_cache = {}     # rel_path -> (w, h) | None

        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._placeholder = QLabel("正在初始化预览引擎…")
        self._placeholder.setAlignment(Qt.AlignCenter)
        self._placeholder.setStyleSheet("color:#8ab4f8;background:#141418;")
        self._lay.addWidget(self._placeholder)

        # sync 去抖：任何数据/属性变更 -> update() -> 稍后统一重建场景
        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.setInterval(80)
        self._sync_timer.timeout.connect(self._sync_engine)

    # ---- 外部主要入口：任何视觉变更都调用它（重绘选择框 + 去抖重建引擎）----
    def update(self, *a, **k):
        if self._overlay:
            self._overlay.update()
        if self._started and not self._failed:
            self._sync_timer.start()
        elif not self._started and not self._failed and self.isVisible():
            self._ensure_started()

    def clear_pix_cache(self):
        self._size_cache.clear()

    # ---- 坐标换算（overlay 局部像素 <-> 游戏中心坐标）----
    def _geom(self):
        gw, gh = int(self.host.game_size[0]), int(self.host.game_size[1])
        w, h = self.width(), self.height()
        if gw <= 0 or gh <= 0:
            gw, gh = 1, 1
        s = min(w / gw, h / gh)
        dw, dh = gw * s, gh * s
        off_x, off_y = (w - dw) / 2, (h - dh) / 2
        return off_x, off_y, s, gw, gh

    def game_to_local(self, cx, cy):
        off_x, off_y, s, gw, gh = self._geom()
        return off_x + (cx + gw / 2) * s, off_y + (cy + gh / 2) * s

    def local_to_game(self, x, y):
        off_x, off_y, s, gw, gh = self._geom()
        return (x - off_x) / s - gw / 2, (y - off_y) / s - gh / 2

    def _img_size(self, rel):
        """读取 res 相对路径对应图片的原始像素尺寸（带缓存）。"""
        rel = str(rel or "").replace("\\", "/")
        if not rel:
            return None
        if rel in self._size_cache:
            return self._size_cache[rel]
        size = None
        ap = self.host.resolve_res(rel)
        if ap and os.path.isfile(ap):
            pm = QPixmap(ap)
            if not pm.isNull():
                size = (pm.width(), pm.height())
        self._size_cache[rel] = size
        return size

    # ---- 引擎生命周期 ----
    def _engine_project_dir(self):
        pp = self.host.project_path
        if pp and os.path.isdir(os.path.join(pp, "res")):
            return pp
        return os.path.join(_REPO_ROOT, "engine_src")

    def showEvent(self, e):
        super().showEvent(e)
        if not self._started and not self._failed:
            QTimer.singleShot(0, self._ensure_started)

    def _ensure_started(self):
        if self._started or self._failed:
            return
        try:
            from editor.runtime_to_editor.game_lablel import GalgameWidget
        except Exception as ex:
            traceback.print_exc()
            self._fail(f"预览组件加载失败：{ex}")
            return
        gdir = self._engine_project_dir()
        gs = (int(self.host.game_size[0]), int(self.host.game_size[1]))
        try:
            self._widget = GalgameWidget(
                game_title="Scene Preview",
                game_size=gs,
                game_dir=gdir,
                per_frame_cwd=True,
                allow_input=False,       # 引擎不消费鼠标，交给编辑层
                smooth_scale=True,
                background_color="#141418",
            )
            self._widget.error_occurred.connect(self._fail)
            self._widget.start()
            eng = self._widget.get_engine()
            if eng is None:
                self._fail("引擎启动失败，请查看控制台")
                return
            # 清掉主菜单 UI / 背景，让场景预览干净
            with _chdir(gdir):
                try:
                    eng.ugc_ui_manager.clear_ui()
                except Exception:
                    pass
                try:
                    eng.main_menu_background = None
                except Exception:
                    pass
            self._placeholder.setParent(None)
            self._lay.addWidget(self._widget)
            self._overlay = EditOverlay(self)
            self._overlay.setParent(self._widget.view)
            self._overlay.setGeometry(self._widget.view.rect())
            self._widget.view.installEventFilter(self)
            self._overlay.raise_()
            self._started = True
            self._sync_engine()
        except Exception as ex:
            traceback.print_exc()
            self._fail(f"预览初始化异常：{ex}")

    def eventFilter(self, obj, e):
        # 视图尺寸变化时让编辑层跟随铺满
        if (self._widget is not None and obj is self._widget.view
                and e.type() == QEvent.Type.Resize):
            if self._overlay:
                self._overlay.setGeometry(self._widget.view.rect())
                self._overlay.raise_()
        return super().eventFilter(obj, e)

    def invalidate_engine(self):
        """项目/分辨率变化时重建引擎（下次显示或 update 时重新启动）。"""
        self._sync_timer.stop()
        if self._widget is not None:
            try:
                self._widget.stop()
            except Exception:
                pass
            self._widget.setParent(None)
            self._widget.deleteLater()
        self._widget = None
        if self._overlay is not None:
            self._overlay.setParent(None)
            self._overlay = None
        self._started = False
        self._failed = False
        self._size_cache.clear()
        if self._placeholder.parentWidget() is None:
            self._placeholder.setText("正在初始化预览引擎…")
            self._placeholder.show()
            self._lay.addWidget(self._placeholder)

    def _fail(self, msg):
        self._failed = True
        self._started = False
        self._placeholder.setText("预览不可用：\n" + str(msg))
        self._placeholder.setStyleSheet("color:#e08080;background:#141418;")
        if self._placeholder.parentWidget() is None:
            self._lay.addWidget(self._placeholder)

    # ---- 场景重建：把编辑器数据灌进引擎 g_o_manager ----
    def _sync_engine(self):
        if not self._started or self._failed:
            return
        eng = self._widget.get_engine() if self._widget else None
        if eng is None:
            return
        gom = eng.g_o_manager
        gdir = self._engine_project_dir()
        try:
            with _chdir(gdir):
                for go in list(gom.game_objects):
                    try:
                        gom.remove_game_object(go.name)
                    except Exception:
                        pass
                gom.game_objects = []
                for data in self.host.game_objects:
                    tf = data["transform"]        # 共享引用：位置/缩放改动引擎自动生效
                    parent = None
                    if data.get("parent"):
                        parent = gom.get_game_object(data["parent"])
                    try:
                        go = gom.create_game_object(data.get("name", "Object"), tf, parent)
                    except Exception:
                        continue
                    go.active = bool(data.get("active", True))
                    for comp in data.get("components", []):
                        cn = comp.get("name", "")
                        # 预览只关心可视化：跳过音频与自定义脚本组件
                        if cn == "AudioPlayer" or cn not in COMPONENT_SCHEMAS:
                            continue
                        props = comp.get("properties", {}) or {}
                        if cn == "SpriteRenderer" and not str(props.get("image_path", "")).strip():
                            continue
                        try:
                            gom.create_component(go, cn, props)
                        except Exception:
                            traceback.print_exc()
        except Exception:
            traceback.print_exc()
        if self._overlay:
            self._overlay.update()

    def stop(self):
        self._sync_timer.stop()
        if self._widget is not None:
            try:
                self._widget.stop()
            except Exception:
                pass


class EditOverlay(QWidget):
    """透明编辑层：叠加在引擎画面之上，负责点选、拖拽移动、右键菜单与选择框绘制。"""

    def __init__(self, preview: ScenePreview):
        super().__init__()
        self.preview = preview
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self._dragging = False
        self._drag_off = QPointF(0.0, 0.0)
        self._hover = -1

    # ---- 坐标 ----
    def _to_game(self, qpos):
        return self.preview.local_to_game(qpos.x(), qpos.y())

    def _sprite_rect_local(self, go):
        """返回该 GO 的 Sprite 在 overlay 局部坐标下的包围盒（按 auto 语义近似）。"""
        if not isinstance(go, dict):
            return None
        sprite = None
        for c in go.get("components", []):
            if c.get("name") == "SpriteRenderer":
                sprite = c
                break
        if not sprite:
            return None
        rel = sprite.get("properties", {}).get("image_path", "")
        size = self.preview._img_size(rel)
        if not size:
            return None
        tf = go.get("transform", {})
        pos = tf.get("position", [0, 0])
        scale = tf.get("scale", [1, 1])
        sx = float(scale[0]) if len(scale) > 0 else 1.0
        sy = float(scale[1]) if len(scale) > 1 else 1.0
        cx, cy = self.preview.game_to_local(float(pos[0]), float(pos[1]))
        _, _, s, _, _ = self.preview._geom()
        w = size[0] * sx * s
        h = size[1] * sy * s
        return QRectF(cx - w / 2, cy - h / 2, w, h)

    def _hit(self, qpos) -> int:
        gx, gy = self._to_game(qpos)
        del gx, gy
        lx, ly = qpos.x(), qpos.y()
        for idx in range(len(self.preview.host.game_objects) - 1, -1, -1):
            rect = self._sprite_rect_local(self.preview.host.game_objects[idx])
            if rect is not None and rect.contains(lx, ly):
                return idx
        return -1

    # ---- 绘制：选择框 / 悬停框 / 名称 ----
    def paintEvent(self, e):
        p = QPainter(self)
        host = self.preview.host
        for idx, go in enumerate(host.game_objects):
            rect = self._sprite_rect_local(go)
            if rect is None:
                continue
            if idx == host.selected_index:
                p.setPen(QPen(QColor(90, 170, 255), 2))
                p.setBrush(Qt.NoBrush)
                p.drawRect(rect)
                p.setPen(QPen(QColor(180, 215, 255)))
                p.drawText(QRectF(rect.left(), rect.top() - 18, rect.width() + 80, 16),
                           Qt.AlignLeft, str(go.get("name", "")))
            elif idx == self._hover:
                p.setPen(QPen(QColor(120, 200, 120), 1, Qt.DashLine))
                p.drawRect(rect)
            elif not go.get("active", True):
                p.setPen(QPen(QColor(120, 120, 120), 1, Qt.DotLine))
                p.drawRect(rect)
        p.end()

    # ---- 交互 ----
    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton:
            idx = self._hit(e.position())
            self.preview.host.select_object(idx)
            if idx >= 0:
                go = self.preview.host.game_objects[idx]
                gx, gy = self._to_game(e.position())
                pos = go["transform"]["position"]
                self._dragging = True
                self._drag_off = QPointF(gx - pos[0], gy - pos[1])
            e.accept()

    def mouseMoveEvent(self, e):
        if self._dragging and 0 <= self.preview.host.selected_index < len(self.preview.host.game_objects):
            gx, gy = self._to_game(e.position())
            go = self.preview.host.game_objects[self.preview.host.selected_index]
            # transform 与引擎共享，直接改即可实时移动
            go["transform"]["position"] = [round(gx - self._drag_off.x(), 2),
                                          round(gy - self._drag_off.y(), 2)]
            self.preview.host.refresh_transform_inputs()
            self.preview.host.mark_dirty()
            self.update()
        else:
            h = self._hit(e.position())
            if h != self._hover:
                self._hover = h
                self.setCursor(Qt.PointingHandCursor if h >= 0 else Qt.ArrowCursor)
                self.update()

    def mouseReleaseEvent(self, e):
        if e.button() == Qt.LeftButton:
            self._dragging = False

    def contextMenuEvent(self, e):
        host = self.preview.host
        idx = self._hit(e.pos())
        if idx >= 0 and idx != host.selected_index:
            host.select_object(idx)
        menu = QMenu(self)
        if idx >= 0:
            go = host.game_objects[idx]
            act_rename = QAction("重命名", self)
            act_rename.triggered.connect(lambda: host._rename_object(idx))
            menu.addAction(act_rename)
            menu.addSeparator()
            dup = QAction("复制物体", self)
            dup.triggered.connect(lambda: (host.select_object(idx), host._duplicate_object()))
            menu.addAction(dup)
            comp_menu = menu.addMenu("添加组件")
            for cn in BUILTIN_COMPONENT_NAMES:
                a = QAction(COMPONENT_LABEL.get(cn, cn), self)
                a.triggered.connect(lambda _, n=cn: host._add_component_named(idx, n))
                comp_menu.addAction(a)
            comp_menu.addSeparator()
            a_script = QAction("自定义脚本组件 (.py)…", self)
            a_script.triggered.connect(lambda: (host.select_object(idx), host._add_component()))
            comp_menu.addAction(a_script)
            menu.addSeparator()
            act_enable = QAction("禁用" if go.get("active", True) else "启用", self)
            act_enable.triggered.connect(lambda: host._toggle_object_active(idx))
            menu.addAction(act_enable)
            dele = QAction("删除物体", self)
            dele.triggered.connect(lambda: (host.select_object(idx), host._delete_selected()))
            menu.addAction(dele)
            menu.addSeparator()
        new_act = QAction("在此新建 GameObject", self)
        gx, gy = self._to_game(e.pos())
        new_act.triggered.connect(lambda: host._add_object_at(round(gx, 2), round(gy, 2)))
        menu.addAction(new_act)
        if idx >= 0:
            center = QAction("归位到画面中心", self)
            center.triggered.connect(lambda: host._center_object(idx))
            menu.addAction(center)
        refresh = QAction("刷新预览", self)
        refresh.triggered.connect(lambda: (host.canvas.clear_pix_cache(), host.canvas.update()))
        menu.addAction(refresh)
        menu.exec(e.globalPos())


# ---------------------------------------------------------------------------
# 右侧属性面板
# ---------------------------------------------------------------------------

class ComponentPropsPanel(QWidget):
    """根据选中组件动态生成属性编辑控件。"""

    def __init__(self, host):
        super().__init__()
        self.host = host
        self._loading = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        self.title = QLabel("未选择组件")
        f = QFont()
        f.setBold(True)
        self.title.setFont(f)
        lay.addWidget(self.title)

        self.form_host = QWidget()
        self.form = QFormLayout(self.form_host)
        self.form.setLabelAlignment(Qt.AlignLeft)
        lay.addWidget(self.form_host)
        lay.addStretch(1)

    def clear_form(self):
        while self.form.count():
            it = self.form.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()

    def show_component(self, go, comp):
        self._loading = True
        self.clear_form()
        name = comp.get("name", "")
        builtin = name in COMPONENT_SCHEMAS
        label = COMPONENT_LABEL.get(name, name)
        self.title.setText(f"组件：{label}" + ("" if builtin else "  (自定义脚本)"))

        # 启用开关
        chk_active = QCheckBox()
        chk_active.setChecked(bool(comp.get("active", True)))
        chk_active.toggled.connect(lambda v, c=comp: self.host.set_comp_active(c, v))
        self.form.addRow("启用", chk_active)

        if builtin:
            schema = COMPONENT_SCHEMAS[name]
            for key, spec in schema.items():
                self._add_field(key, spec, comp)
        else:
            # 自定义脚本组件：以 JSON 文本编辑 properties
            self.form.addRow(QLabel("脚本路径："))
            path_edit = QLineEdit(name)
            path_edit.setPlaceholderText("相对 res/ 的 .py 脚本，如 scripts/enemy.py")
            self.form.addRow(path_edit)

            json_edit = QPlainTextEdit()
            json_edit.setPlainText(json.dumps(comp.get("properties", {}),
                                              ensure_ascii=False, indent=2))
            json_edit.setMaximumHeight(160)

            def apply_json(je=json_edit, c=comp):
                try:
                    c["properties"] = json.loads(je.toPlainText() or "{}")
                    self.host.mark_dirty()
                except Exception as ex:
                    QMessageBox.warning(self, "JSON 错误", f"properties 不是合法 JSON：{ex}")
            btn = QPushButton("应用 JSON")
            btn.clicked.connect(apply_json)
            self.form.addRow(json_edit)
            self.form.addRow(btn)

        self._loading = False

    def _add_field(self, key, spec, comp):
        kind = spec[0]
        props = comp.setdefault("properties", {})
        cur = props.get(key, spec[1])

        def setter(val):
            if self._loading:
                return
            props[key] = val
            self.host.mark_dirty()
            self.host.canvas.update()

        if kind == "bool":
            w = QCheckBox()
            w.setChecked(bool(cur))
            w.toggled.connect(setter)
        elif kind == "int":
            w = QSpinBox()
            w.setRange(spec[2], spec[3])
            w.setValue(int(cur) if isinstance(cur, (int, float)) else spec[1])
            w.valueChanged.connect(setter)
        elif kind == "float":
            w = QDoubleSpinBox()
            w.setRange(spec[2], spec[3])
            w.setDecimals(3)
            w.setValue(float(cur) if isinstance(cur, (int, float)) else spec[1])
            w.valueChanged.connect(setter)
        elif kind == "choice":
            w = QComboBox()
            w.addItems(spec[2])
            w.setCurrentText(str(cur))
            w.currentTextChanged.connect(setter)
        elif kind == "path":
            row = QHBoxLayout()
            w = QLineEdit(str(cur))
            w.setPlaceholderText("相对 res/ 的资源路径")
            w.editingFinished.connect(lambda e=w: setter(e.text().strip().replace("\\", "/")))
            browse = QPushButton("浏览")
            browse.clicked.connect(lambda _, k=key, ww=w, cp=comp: self.host.browse_path(k, cp, ww))
            row.addWidget(w)
            row.addWidget(browse)
            wrap = QWidget()
            wrap.setLayout(row)
            self.form.addRow(key, wrap)
            return
        else:
            w = QLineEdit(str(cur))
            w.editingFinished.connect(lambda e=w: setter(e.text()))

        self.form.addRow(key, w)

    def show_empty(self, text="未选择组件"):
        self._loading = True
        self.clear_form()
        self.title.setText(text)
        self._loading = False


# ---------------------------------------------------------------------------
# 主窗口
# ---------------------------------------------------------------------------

class SceneEditorWindow(QMainWindow):
    """GameObject / Components 场景编辑器主窗口。"""

    def __init__(self, parent=None, scene_path: str = None):
        super().__init__(parent)
        self.setWindowTitle("AoiStudio 场景编辑器 (GameObject/Components)")
        self.resize(1200, 760)
        if os.path.exists("res/AoiStudio.png"):
            self.setWindowIcon(QIcon("res/AoiStudio.png"))

        self.project_path = ""
        self.scene_file_path = None
        self.game_objects = []          # list[dict]
        self.game_size = [1280, 720]    # 默认，会从项目 config/game.json 覆盖
        self.selected_index = -1
        self._dirty = False

        self._build_ui()

        if scene_path and os.path.isfile(scene_path):
            self._auto_project(scene_path)
            self._load_file(scene_path)

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)

        # 工具栏
        bar = QHBoxLayout()
        for text, fn in [("新建", self._new_scene), ("打开", self._open_scene),
                         ("保存", self._save_scene), ("另存为", self._save_scene_as)]:
            b = QPushButton(text)
            b.clicked.connect(fn)
            bar.addWidget(b)
        bar.addStretch()
        self.path_label = QLabel("未命名场景")
        self.path_label.setStyleSheet("color:#8ab4f8;padding:2px 8px;")
        bar.addWidget(self.path_label)
        root.addLayout(bar)

        splitter = QSplitter(Qt.Horizontal)

        # 左侧：层级树 + 操作按钮
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(4, 4, 4, 4)
        lv.addWidget(QLabel("场景层级"))
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.currentItemChanged.connect(self._on_tree_select)
        lv.addWidget(self.tree, 1)

        btn_row = QHBoxLayout()
        for text, fn in [("＋物体", self._add_object), ("＋组件", self._add_component),
                         ("复制", self._duplicate_object), ("删除", self._delete_selected)]:
            b = QPushButton(text)
            b.clicked.connect(fn)
            btn_row.addWidget(b)
        lv.addLayout(btn_row)
        splitter.addWidget(left)

        # 中间：预览画布（内嵌真实引擎）
        self.canvas = ScenePreview(self)
        splitter.addWidget(self.canvas)

        # 右侧：GameObject 属性 + 组件属性（滚动）
        right_host = QWidget()
        rv = QVBoxLayout(right_host)
        rv.setContentsMargins(6, 6, 6, 6)

        go_group = QGroupBox("GameObject")
        go_form = QFormLayout(go_group)
        self.go_name = QLineEdit()
        self.go_name.editingFinished.connect(self._apply_go_name)
        self.go_active = QCheckBox()
        self.go_active.toggled.connect(self._apply_go_active)
        self.go_parent = QComboBox()
        self.go_parent.currentIndexChanged.connect(self._apply_go_parent)
        self.go_tags = QLineEdit()
        self.go_tags.setPlaceholderText("逗号分隔")
        self.go_tags.editingFinished.connect(self._apply_go_tags)
        self.go_x = QDoubleSpinBox(); self.go_x.setRange(-99999, 99999); self.go_x.setDecimals(1)
        self.go_y = QDoubleSpinBox(); self.go_y.setRange(-99999, 99999); self.go_y.setDecimals(1)
        self.go_rot = QDoubleSpinBox(); self.go_rot.setRange(-360, 360)
        self.go_sx = QDoubleSpinBox(); self.go_sx.setRange(-99, 99); self.go_sx.setValue(1); self.go_sx.setDecimals(3)
        self.go_sy = QDoubleSpinBox(); self.go_sy.setRange(-99, 99); self.go_sy.setValue(1); self.go_sy.setDecimals(3)
        for w in (self.go_x, self.go_y):
            w.valueChanged.connect(self._apply_transform_pos)
        for w in (self.go_sx, self.go_sy):
            w.valueChanged.connect(self._apply_transform_scale)
        self.go_rot.valueChanged.connect(self._apply_transform_rot)
        go_form.addRow("名称", self.go_name)
        go_form.addRow("激活", self.go_active)
        go_form.addRow("父物体", self.go_parent)
        go_form.addRow("标签", self.go_tags)
        go_form.addRow("位置 X / Y", self._hbox(self.go_x, self.go_y))
        go_form.addRow("旋转", self.go_rot)
        go_form.addRow("缩放 X / Y", self._hbox(self.go_sx, self.go_sy))
        rv.addWidget(go_group)

        self.comp_panel = ComponentPropsPanel(self)
        comp_scroll = QScrollArea()
        comp_scroll.setWidgetResizable(True)
        comp_scroll.setWidget(self.comp_panel)
        rv.addWidget(comp_scroll, 1)

        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setWidget(right_host)
        right_scroll.setMinimumWidth(320)
        splitter.addWidget(right_scroll)

        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        splitter.setStretchFactor(2, 2)
        root.addWidget(splitter, 1)

    def _hbox(self, *widgets):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        for x in widgets:
            h.addWidget(x)
        return w

    # ------------------------------------------------------------- project
    def _auto_project(self, path):
        d = os.path.dirname(os.path.abspath(path))
        parts = os.path.normpath(d).split(os.sep)
        for i in range(len(parts) - 1, -1, -1):
            if parts[i] == "res":
                self.project_path = os.sep.join(parts[:i])
                break
        else:
            self.project_path = os.path.dirname(d)
        self._load_game_size()
        self._on_project_changed()

    def set_project_path(self, p):
        self.project_path = p
        self._load_game_size()
        self._on_project_changed()

    def _on_project_changed(self):
        """项目/分辨率变化：预览引擎需要按新的 game_dir / game_size 重建。"""
        if hasattr(self, "canvas") and self.canvas is not None:
            self.canvas.invalidate_engine()

    def _load_game_size(self):
        if not self.project_path:
            return
        cfg = os.path.join(self.project_path, "config", "game.json")
        try:
            if os.path.isfile(cfg):
                with open(cfg, "r", encoding="utf-8") as f:
                    gs = json.load(f).get("game_size")
                if isinstance(gs, list) and len(gs) == 2:
                    self.game_size = [int(gs[0]), int(gs[1])]
        except Exception:
            pass

    def resolve_res(self, rel):
        rel = str(rel).replace("\\", "/").lstrip("/")
        for base in (os.path.join(self.project_path or "", "res"),
                     os.path.join(os.path.dirname(__file__), "..", "engine_src", "res")):
            cand = os.path.normpath(os.path.join(base, rel))
            if os.path.isfile(cand):
                return cand
        return os.path.normpath(os.path.join(self.project_path or "", "res", rel))

    def browse_path(self, key, comp, line_edit):
        """在 res/ 下浏览资源文件，回填相对路径。"""
        root = os.path.join(self.project_path or "", "res")
        start = root if os.path.isdir(root) else (self.project_path or "")
        fp, _ = QFileDialog.getOpenFileName(self, f"选择 {key}", start)
        if not fp:
            return
        rel = fp
        if root and os.path.abspath(fp).startswith(os.path.abspath(root)):
            rel = os.path.relpath(fp, root).replace("\\", "/")
        comp.setdefault("properties", {})[key] = rel
        line_edit.setText(rel)
        self.mark_dirty()
        self.canvas.clear_pix_cache()
        self.canvas.update()

    # ------------------------------------------------------------- file io
    def _new_scene(self):
        self.scene_file_path = None
        self.game_objects = []
        self.selected_index = -1
        self.mark_dirty(False)
        self.path_label.setText("未命名场景")
        self.refresh_tree()

    def _open_scene(self):
        start = os.path.join(self.project_path or "", "res") if self.project_path else ""
        fp, _ = QFileDialog.getOpenFileName(
            self, "打开场景文件", start, "场景文件 (*.scene *.json);;所有文件 (*.*)")
        if fp:
            self._auto_project(fp)
            self._load_file(fp)

    def _load_file(self, fp):
        try:
            with open(fp, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            QMessageBox.warning(self, "打开失败", f"读取场景失败：{e}")
            return
        self.scene_file_path = fp
        gobs = data.get("game_objects", [])
        self.game_objects = []
        for g in gobs:
            self.game_objects.append(self._normalize_go(g))
        self.selected_index = -1
        self.path_label.setText(os.path.basename(fp))
        self.mark_dirty(False)
        self.canvas.clear_pix_cache()
        self.refresh_tree()
        self.canvas.update()

    def _normalize_go(self, g: dict) -> dict:
        tf = g.get("transform", {}) if isinstance(g.get("transform"), dict) else {}
        pos = tf.get("position", [0, 0])
        scale = tf.get("scale", [1, 1])
        comps = []
        for c in g.get("components", []) or []:
            comps.append({
                "name": c.get("name", "SpriteRenderer"),
                "active": bool(c.get("active", True)),
                "properties": dict(c.get("properties", {}) or {}),
            })
        return {
            "name": g.get("name", "Object"),
            "active": bool(g.get("active", True)),
            "parent": g.get("parent"),
            "tags": list(g.get("tags", []) or []),
            "transform": {
                "position": [float(pos[0]) if len(pos) > 0 else 0,
                             float(pos[1]) if len(pos) > 1 else 0],
                "rotation": float(tf.get("rotation", 0.0)),
                "scale": [float(scale[0]) if len(scale) > 0 else 1,
                          float(scale[1]) if len(scale) > 1 else 1],
            },
            "components": comps,
        }

    def _save_scene(self):
        if not self.scene_file_path:
            self._save_scene_as()
            return
        self._write(self.scene_file_path)

    def _save_scene_as(self):
        start = os.path.join(self.project_path or "", "res") if self.project_path else ""
        fp, _ = QFileDialog.getSaveFileName(self, "保存场景文件", start, "场景文件 (*.scene.json)")
        if not fp:
            return
        if not fp.endswith(".json"):
            fp += ".scene.json"
        self.scene_file_path = fp
        self._write(fp)

    def _write(self, fp):
        try:
            with open(fp, "w", encoding="utf-8") as f:
                json.dump({"game_objects": self.game_objects}, f,
                          ensure_ascii=False, indent=2)
            self.path_label.setText(os.path.basename(fp))
            self.mark_dirty(False)
            QMessageBox.information(self, "成功", f"已保存：{os.path.basename(fp)}")
        except Exception as e:
            traceback.print_exc()
            QMessageBox.warning(self, "保存失败", str(e))

    # ------------------------------------------------------------- tree
    def refresh_tree(self):
        self.tree.blockSignals(True)
        self.tree.clear()
        go_parent_items = {}
        for idx, go in enumerate(self.game_objects):
            label = go.get("name", f"Object{idx}")
            if not go.get("active", True):
                label = f"(禁用) {label}"
            item = QTreeWidgetItem([label])
            item.setData(0, Qt.UserRole, ("go", idx, -1))
            self.tree.addTopLevelItem(item)
            go_parent_items[idx] = item
            for ci, comp in enumerate(go.get("components", [])):
                cname = comp.get("name", "")
                clabel = COMPONENT_LABEL.get(cname, cname)
                if not comp.get("active", True):
                    clabel = f"[off] {clabel}"
                citem = QTreeWidgetItem([clabel])
                citem.setData(0, Qt.UserRole, ("comp", idx, ci))
                item.addChild(citem)
            item.setExpanded(True)
        self.tree.blockSignals(False)
        self.refresh_go_inputs()
        if 0 <= self.selected_index < len(self.game_objects):
            it = go_parent_items.get(self.selected_index)
            if it:
                self.tree.setCurrentItem(it)

    def _on_tree_select(self, cur, prev):
        if cur is None:
            return
        kind, go_idx, comp_idx = cur.data(0, Qt.UserRole)
        self.selected_index = go_idx
        self.canvas.update()
        self.refresh_go_inputs()
        if kind == "comp" and 0 <= comp_idx < len(self.game_objects[go_idx].get("components", [])):
            comp = self.game_objects[go_idx]["components"][comp_idx]
            self.comp_panel.show_component(self.game_objects[go_idx], comp)
        else:
            self.comp_panel.show_empty("选择一个组件以编辑属性")

    # ------------------------------------------------------------- selection ops
    def select_object(self, idx):
        self.selected_index = idx
        self.canvas.update()
        self.refresh_go_inputs()
        if 0 <= idx < len(self.game_objects):
            # 选中第一个组件方便直接编辑
            comps = self.game_objects[idx].get("components", [])
            if comps:
                self.comp_panel.show_component(self.game_objects[idx], comps[0])
        self.refresh_tree()

    def _add_object(self):
        name, ok = QInputDialog.getText(self, "新建 GameObject", "物体名称：",
                                        text=f"Object{len(self.game_objects)}")
        if not ok or not name.strip():
            return
        self.game_objects.append(make_new_game_object(name.strip()))
        self.selected_index = len(self.game_objects) - 1
        self.mark_dirty()
        self.refresh_tree()
        self.canvas.update()

    def _add_object_at(self, gx, gy):
        """在指定游戏坐标（相对画面中心）新建物体，供右键菜单使用。"""
        name, ok = QInputDialog.getText(self, "新建 GameObject", "物体名称：",
                                        text=f"Object{len(self.game_objects)}")
        if not ok or not name.strip():
            return
        go = make_new_game_object(name.strip())
        go["transform"]["position"] = [float(gx), float(gy)]
        self.game_objects.append(go)
        self.selected_index = len(self.game_objects) - 1
        self.mark_dirty()
        self.refresh_tree()
        self.canvas.update()

    def _rename_object(self, idx=None):
        if idx is None:
            idx = self.selected_index
        if not (0 <= idx < len(self.game_objects)):
            return
        go = self.game_objects[idx]
        name, ok = QInputDialog.getText(self, "重命名", "物体名称：", text=go.get("name", ""))
        if not ok or not name.strip():
            return
        old = go.get("name")
        go["name"] = name.strip()
        # 同步其它物体对该物体的 parent 引用
        for g in self.game_objects:
            if g.get("parent") == old:
                g["parent"] = go["name"]
        self.mark_dirty()
        self.refresh_tree()
        self.canvas.update()

    def _center_object(self, idx=None):
        if idx is None:
            idx = self.selected_index
        if not (0 <= idx < len(self.game_objects)):
            return
        self.game_objects[idx]["transform"]["position"] = [0, 0]
        self.mark_dirty()
        self.refresh_go_inputs()
        self.canvas.update()

    def _toggle_object_active(self, idx=None):
        if idx is None:
            idx = self.selected_index
        if not (0 <= idx < len(self.game_objects)):
            return
        go = self.game_objects[idx]
        go["active"] = not bool(go.get("active", True))
        self.mark_dirty()
        self.refresh_tree()
        self.canvas.update()

    def _add_component_named(self, idx, comp_name):
        """向指定物体添加内置组件（供右键菜单直接调用）。"""
        if not (0 <= idx < len(self.game_objects)):
            return
        go = self.game_objects[idx]
        go["components"].append({
            "name": comp_name, "active": True,
            "properties": default_properties(comp_name),
        })
        self.selected_index = idx
        self.mark_dirty()
        self.refresh_tree()
        self.canvas.update()

    def _add_component(self):
        if self.selected_index < 0:
            QMessageBox.information(self, "提示", "请先选中一个 GameObject")
            return
        go = self.game_objects[self.selected_index]
        items = [COMPONENT_LABEL.get(n, n) for n in BUILTIN_COMPONENT_NAMES] + ["自定义脚本组件 (.py)…"]
        pick, ok = QInputDialog.getItem(self, "添加组件", "选择组件类型：", items, 0, False)
        if not ok:
            return
        if pick.endswith("…"):
            script, ok2 = self._pick_script()
            if not ok2 or not script:
                return
            comp_name = script
            props = {}
        else:
            idx = items.index(pick)
            comp_name = BUILTIN_COMPONENT_NAMES[idx]
            props = default_properties(comp_name)
        go["components"].append({"name": comp_name, "active": True, "properties": props})
        self.mark_dirty()
        self.refresh_tree()
        self.canvas.update()

    def _pick_script(self):
        start = os.path.join(self.project_path or "", "res")
        fp, _ = QFileDialog.getOpenFileName(self, "选择脚本组件 (.py)",
                                            start, "Python 脚本 (*.py)")
        if not fp:
            return None, False
        root = os.path.join(self.project_path or "", "res")
        rel = fp
        if os.path.isdir(root) and os.path.abspath(fp).startswith(os.path.abspath(root)):
            rel = os.path.relpath(fp, root).replace("\\", "/")
        return rel, True

    def _duplicate_object(self):
        if self.selected_index < 0:
            return
        go = copy.deepcopy(self.game_objects[self.selected_index])
        go["name"] = go.get("name", "Object") + "_copy"
        go["parent"] = None
        self.game_objects.append(go)
        self.selected_index = len(self.game_objects) - 1
        self.mark_dirty()
        self.refresh_tree()
        self.canvas.update()

    def _delete_selected(self):
        if self.selected_index < 0:
            return
        cur = self.tree.currentItem()
        kind = cur.data(0, Qt.UserRole)[0] if cur else "go"
        go = self.game_objects[self.selected_index]
        if kind == "comp" and cur:
            _, _, comp_idx = cur.data(0, Qt.UserRole)
            if 0 <= comp_idx < len(go["components"]):
                go["components"].pop(comp_idx)
        else:
            # 删除物体，并清理其它物体的 parent 引用
            removed = self.game_objects.pop(self.selected_index)
            for g in self.game_objects:
                if g.get("parent") == removed.get("name"):
                    g["parent"] = None
            self.selected_index = -1
            self.comp_panel.show_empty("选择一个组件以编辑属性")
        self.mark_dirty()
        self.refresh_tree()
        self.canvas.update()

    def set_comp_active(self, comp, val):
        comp["active"] = bool(val)
        self.mark_dirty()
        self.refresh_tree()

    # ------------------------------------------------------------- go inputs
    def refresh_go_inputs(self):
        idx = self.selected_index
        enabled = 0 <= idx < len(self.game_objects)
        widgets = (self.go_name, self.go_active, self.go_parent, self.go_tags,
                   self.go_x, self.go_y, self.go_rot, self.go_sx, self.go_sy)
        for w in widgets:
            w.blockSignals(True)
            w.setEnabled(enabled)
        if enabled:
            go = self.game_objects[idx]
            self.go_name.setText(go.get("name", ""))
            self.go_active.setChecked(bool(go.get("active", True)))
            self.go_tags.setText(", ".join(go.get("tags", [])))
            tf = go["transform"]
            self.go_x.setValue(tf["position"][0])
            self.go_y.setValue(tf["position"][1])
            self.go_rot.setValue(tf["rotation"])
            self.go_sx.setValue(tf["scale"][0])
            self.go_sy.setValue(tf["scale"][1])
            self._rebuild_parent_combo(select=go.get("parent"))
        for w in widgets:
            w.blockSignals(False)

    def refresh_transform_inputs(self):
        idx = self.selected_index
        if not (0 <= idx < len(self.game_objects)):
            return
        tf = self.game_objects[idx]["transform"]
        self.go_x.blockSignals(True); self.go_y.blockSignals(True)
        self.go_x.setValue(tf["position"][0]); self.go_y.setValue(tf["position"][1])
        self.go_x.blockSignals(False); self.go_y.blockSignals(False)

    def _rebuild_parent_combo(self, select=None):
        """重建父物体下拉：0 为“无/根”，其余为除当前选中物体外的所有物体名。"""
        self.go_parent.blockSignals(True)
        self.go_parent.clear()
        self.go_parent.addItem("(无 / 根)")
        for i, g in enumerate(self.game_objects):
            if i == self.selected_index:
                continue  # 不能把自己设为父
            self.go_parent.addItem(g.get("name", f"Object{i}"))
        if select:
            r = self.go_parent.findText(str(select))
            self.go_parent.setCurrentIndex(r if r >= 0 else 0)
        else:
            self.go_parent.setCurrentIndex(0)
        self.go_parent.blockSignals(False)

    # ------------------------------------------------------------- apply edits
    def _cur_go(self):
        if 0 <= self.selected_index < len(self.game_objects):
            return self.game_objects[self.selected_index]
        return None

    def _apply_go_name(self):
        go = self._cur_go()
        if not go:
            return
        go["name"] = self.go_name.text().strip() or "Object"
        self.mark_dirty()
        self.refresh_tree()
        self.canvas.update()

    def _apply_go_active(self):
        go = self._cur_go()
        if not go:
            return
        go["active"] = self.go_active.isChecked()
        self.mark_dirty()
        self.refresh_tree()
        self.canvas.update()

    def _apply_go_tags(self):
        go = self._cur_go()
        if not go:
            return
        go["tags"] = [t.strip() for t in self.go_tags.replace("，", ",").split(",") if t.strip()]
        self.mark_dirty()

    def _apply_go_parent(self):
        go = self._cur_go()
        if not go:
            return
        i = self.go_parent.currentIndex()
        if i <= 0:
            go["parent"] = None
        else:
            # combo 第 i 项（跳过 0=无），但已排除自身；按名称回查
            name = self.go_parent.itemText(i)
            go["parent"] = name
        self.mark_dirty()

    def _apply_transform_pos(self):
        go = self._cur_go()
        if not go:
            return
        go["transform"]["position"] = [round(self.go_x.value(), 2), round(self.go_y.value(), 2)]
        self.mark_dirty()
        self.canvas.update()

    def _apply_transform_scale(self):
        go = self._cur_go()
        if not go:
            return
        go["transform"]["scale"] = [round(self.go_sx.value(), 3), round(self.go_sy.value(), 3)]
        self.mark_dirty()
        self.canvas.update()

    def _apply_transform_rot(self):
        go = self._cur_go()
        if not go:
            return
        go["transform"]["rotation"] = round(self.go_rot.value(), 2)
        self.mark_dirty()
        self.canvas.update()

    # ------------------------------------------------------------- dirty
    def mark_dirty(self, val=True):
        self._dirty = val
        base = os.path.basename(self.scene_file_path) if self.scene_file_path else "未命名场景"
        self.path_label.setText(("* " if val else "") + base)

    def can_close(self) -> bool:
        """供主编辑器关 tab / 退出时调用：有未保存改动则提示。"""
        if not self._dirty:
            return True
        ret = QMessageBox.question(
            self, "未保存的改动", "场景有未保存的改动，是否先保存？",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel)
        if ret == QMessageBox.Save:
            self._save_scene()
            return not self._dirty
        return ret == QMessageBox.Discard

    def shutdown(self):
        # 与主编辑器 tab 关闭协议兼容
        if self.can_close():
            if hasattr(self, "canvas") and self.canvas is not None:
                self.canvas.stop()


# ---------------------------------------------------------------------------
# 独立运行入口（调试用）
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import sys
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    demo = None
    test_json = os.path.join(os.path.dirname(__file__), "..", "画大饼", "GO场景文件.scene.json")
    if os.path.isfile(test_json):
        demo = os.path.abspath(test_json)
    win = SceneEditorWindow(scene_path=demo)
    win.show()
    sys.exit(app.exec())
