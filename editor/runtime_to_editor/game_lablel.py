# galgame_widget.py
"""
可复用的 PySide6 Galgame 嵌入组件。

用法（最小示例）：
    from galgame_widget import GalgameWidget
    widget = GalgameWidget(game_dir="path/to/game")
    layout.addWidget(widget)
    widget.start()

注意事项：
- pygame 是全局单例，本组件设计为**单实例**使用。
  同一个 Qt 应用内不建议同时启动多个 GalgameWidget（会共享 SDL 全局状态）。
- 组件依赖引擎使用相对路径（"config/..."、"plugins/..." 等），
  因此 start() 时会 chdir 到 game_dir，stop() 时恢复。
  如果你的游戏不需要切换目录，game_dir 传 None。
"""
from __future__ import annotations

import contextlib
import os
import sys
from typing import Callable, Optional

import pygame
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget


# --------------------------------------------------------------------------- #
# 默认键位 / 鼠标映射
# --------------------------------------------------------------------------- #
def _build_default_keymap() -> dict[int, int]:
    km = {
        Qt.Key.Key_F11: pygame.K_F11,
        Qt.Key.Key_Escape: pygame.K_ESCAPE,
        Qt.Key.Key_Return: pygame.K_RETURN,
        Qt.Key.Key_Enter: pygame.K_RETURN,
        Qt.Key.Key_Space: pygame.K_SPACE,
        Qt.Key.Key_Tab: pygame.K_TAB,
        Qt.Key.Key_Backspace: pygame.K_BACKSPACE,
        Qt.Key.Key_Delete: pygame.K_DELETE,
        Qt.Key.Key_Insert: pygame.K_INSERT,
        Qt.Key.Key_Up: pygame.K_UP,
        Qt.Key.Key_Down: pygame.K_DOWN,
        Qt.Key.Key_Left: pygame.K_LEFT,
        Qt.Key.Key_Right: pygame.K_RIGHT,
        Qt.Key.Key_Home: pygame.K_HOME,
        Qt.Key.Key_End: pygame.K_END,
        Qt.Key.Key_PageUp: pygame.K_PAGEUP,
        Qt.Key.Key_PageDown: pygame.K_PAGEDOWN,
    }
    for ch in "abcdefghijklmnopqrstuvwxyz":
        km[getattr(Qt.Key, f"Key_{ch.upper()}")] = getattr(pygame, f"K_{ch}")
    for i in range(10):
        km[getattr(Qt.Key, f"Key_{i}")] = getattr(pygame, f"K_{i}")
    return km


DEFAULT_KEYMAP: dict[int, int] = _build_default_keymap()

DEFAULT_MOUSE_MAP: dict[int, int] = {
    Qt.MouseButton.LeftButton: 1,
    Qt.MouseButton.MiddleButton: 2,
    Qt.MouseButton.RightButton: 3,
    Qt.MouseButton.XButton1: 4,
    Qt.MouseButton.XButton2: 5,
}


def _qt_mods_to_pygame(qt_mods) -> int:
    m = 0
    if qt_mods & Qt.KeyboardModifier.ShiftModifier:
        m |= pygame.KMOD_SHIFT
    if qt_mods & Qt.KeyboardModifier.ControlModifier:
        m |= pygame.KMOD_CTRL
    if qt_mods & Qt.KeyboardModifier.AltModifier:
        m |= pygame.KMOD_ALT
    if qt_mods & Qt.KeyboardModifier.MetaModifier:
        m |= pygame.KMOD_META
    return m


# --------------------------------------------------------------------------- #
# 内部渲染 / 输入控件
# --------------------------------------------------------------------------- #
_STATE_IDLE = "idle"
_STATE_RUNNING = "running"
_STATE_PAUSED = "paused"


class _PygameView(QLabel):
    """内部专用：渲染 pygame Surface + 把 Qt 事件注入到 pygame 事件队列。"""

    def __init__(self, host: "GalgameWidget"):
        super().__init__()
        self._host = host
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.setScaledContents(False)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet(f"background-color: {host.background_color};")
        self.setMinimumSize(160, 120)

    # ---------- 帧刷新 ----------
    def refresh(self):
        engine = self._host.engine
        if engine is None or engine.screen is None:
            return
        surf = engine.screen
        w, h = surf.get_size()
        to_bytes = getattr(pygame.image, "tobytes", None) or pygame.image.tostring
        data = to_bytes(surf, "RGB")
        img = QImage(data, w, h, w * 3, QImage.Format.Format_RGB888).copy()
        mode = (Qt.TransformationMode.SmoothTransformation
                if self._host.smooth_scale
                else Qt.TransformationMode.FastTransformation)
        pm = QPixmap.fromImage(img).scaled(
            self.size(), Qt.AspectRatioMode.KeepAspectRatio, mode,
        )
        self.setPixmap(pm)

    def _resolve_button(self, qt_btn) -> int:
        """兼容 mouse_map 用 Qt.MouseButton 枚举或 int 做 key 两种写法。"""
        m = self._host.mouse_map
        if qt_btn in m:
            return m[qt_btn]
        v = getattr(qt_btn, "value", None)  # enum.IntEnum 或 enum.Enum 都有 value
        if v in m:
            return m[v]
        return 1

    # ---------- 坐标换算：label 像素 → 游戏逻辑坐标 ----------
    def _to_game_pos(self, qpos) -> tuple[float, float]:
        pm = self.pixmap()
        if pm is None or pm.isNull():
            return (0.0, 0.0)
        dw, dh = pm.width(), pm.height()
        if dw == 0 or dh == 0:
            return (0.0, 0.0)
        gw, gh = self._host.game_size
        off_x = (self.width() - dw) / 2
        off_y = (self.height() - dh) / 2
        gx = (qpos.x() - off_x) * gw / dw
        gy = (qpos.y() - off_y) * gh / dh
        # 限制在游戏区域内，避免黑边被映射到负坐标
        gx = max(0.0, min(float(gw), gx))
        gy = max(0.0, min(float(gh), gy))
        return (gx, gy)

    def _post_event(self, ev) -> bool:
        """统一出口：engine 已 stop 或 pygame 已 quit 时静默忽略。"""
        if self._host.engine is None:
            return False
        if not pygame.get_init():
            return False
        try:
            pygame.event.post(ev)
            return True
        except pygame.error:
            return False

    def _push_mouse_move(self, qpos):
        if not self._host.allow_input:
            return
        gx, gy = self._to_game_pos(qpos)
        if self._host.engine is not None:
            self._host.engine.set_virtual_mouse_pos(gx, gy)
        self._post_event(pygame.event.Event(
            pygame.MOUSEMOTION,
            pos=(gx, gy), rel=(0, 0), buttons=(False, False, False),
        ))

    def mouseMoveEvent(self, e):
        self._push_mouse_move(e.position())

    def mousePressEvent(self, e):
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self._push_mouse_move(e.position())
        if not self._host.allow_input or not self._host.can_use_mouse_button:
            e.accept()
            return
        b = self._resolve_button(e.button())  # ★ 不再 int()
        gx, gy = self._to_game_pos(e.position())
        self._post_event(pygame.event.Event(
            pygame.MOUSEBUTTONDOWN, pos=(gx, gy), button=b,
        ))
        e.accept()

    def mouseReleaseEvent(self, e):
        if not self._host.allow_input or not self._host.can_use_mouse_button:
            e.accept()
            return
        b = self._resolve_button(e.button())  # ★ 不再 int()
        gx, gy = self._to_game_pos(e.position())
        self._post_event(pygame.event.Event(
            pygame.MOUSEBUTTONUP, pos=(gx, gy), button=b,
        ))
        e.accept()

    def wheelEvent(self, e):
        if not self._host.allow_input or not self._host.can_use_mouse_button:
            return
        dy = e.angleDelta().y()
        btn = 4 if dy > 0 else 5
        pos = self._to_game_pos(e.position())
        self._post_event(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=pos, button=btn))
        self._post_event(pygame.event.Event(pygame.MOUSEBUTTONUP, pos=pos, button=btn))
        e.accept()

    def keyPressEvent(self, e):
        if not self._host.allow_input or not self._host.can_use_key:
            return super().keyPressEvent(e)
        k = self._host.key_map.get(int(e.key()))
        if k is None:
            return super().keyPressEvent(e)
        self._post_event(pygame.event.Event(
            pygame.KEYDOWN, key=k,
            mod=_qt_mods_to_pygame(e.modifiers()),
            unicode=e.text(), scancode=0,
        ))
        e.accept()

    def keyReleaseEvent(self, e):
        if not self._host.allow_input or not self._host.can_use_key:
            return super().keyReleaseEvent(e)
        k = self._host.key_map.get(int(e.key()))
        if k is None:
            return super().keyReleaseEvent(e)
        self._post_event(pygame.event.Event(
            pygame.KEYUP, key=k, mod=_qt_mods_to_pygame(e.modifiers()),
        ))
        e.accept()


# --------------------------------------------------------------------------- #
# 对外组件
# --------------------------------------------------------------------------- #
class GalgameWidget(QWidget):
    """把 pygame-ce 引擎画面嵌入到 PySide6 的容器组件。"""

    # 生命周期信号
    started = Signal()
    stopped = Signal()
    paused = Signal()
    resumed = Signal()

    # 状态信号
    error_occurred = Signal(str)         # 异常时发出，参数为错误描述
    fullscreen_requested = Signal()      # 游戏请求全屏，宿主处理

    def __init__(
        self,
        game_title: str = "Galgame",
        game_size: tuple[int, int] = (1280, 720),
        game_dir: Optional[str] = None,
        engine_factory: Optional[Callable] = None,
        engine_kwargs: Optional[dict] = None,
        fps: int = 60,
        smooth_scale: bool = True,
        background_color: str = "#000000",
        allow_input: bool = True,
        can_use_mouse_button: bool = True,
        can_use_key: bool = True,
        per_frame_cwd: bool = False,
        key_map: Optional[dict[int, int]] = None,
        mouse_map: Optional[dict[int, int]] = None,
        parent: Optional[QWidget] = None,
    ):
        """
        :param game_title:        游戏标题（传给 Engine）
        :param game_size:         逻辑分辨率
        :param game_dir:          游戏资源根目录；设置后会 chdir，stop 时恢复。None 表示不改 cwd
        :param engine_factory:    自定义 Engine 类/工厂，签名 (title, size, **kwargs)
        :param engine_kwargs:     额外传给 Engine 的关键字参数
        :param fps:               宿主定时器频率（Engine 内部 fps 优先）
        :param smooth_scale:      True 平滑缩放，False 像素风
        :param background_color:  QLabel 背景色（黑边填充色）
        :param allow_input:       总开关，False 时完全吞掉输入
        :param can_use_mouse_button: 允许鼠标按键事件注入
        :param can_use_key:       允许键盘事件注入
        :param per_frame_cwd:     True 时只在每帧 tick 期间切到 game_dir，帧间立即恢复宿主
                                 cwd（编辑器要用相对路径读写自己的配置时必须开）
        :param key_map:           自定义 Qt Key → pygame Key 映射
        :param mouse_map:         自定义 Qt MouseButton → pygame button 映射
        """
        super().__init__(parent)
        self.game_title = game_title
        self.game_size = game_size
        self.game_dir = game_dir
        self._engine_factory = engine_factory
        self._engine_kwargs = engine_kwargs or {}
        self.fps = fps
        self.smooth_scale = smooth_scale
        self.background_color = background_color
        self.allow_input = allow_input
        self.can_use_mouse_button = can_use_mouse_button
        self.can_use_key = can_use_key
        self.per_frame_cwd = per_frame_cwd
        self.key_map = key_map if key_map is not None else DEFAULT_KEYMAP
        self.mouse_map = mouse_map if mouse_map is not None else DEFAULT_MOUSE_MAP

        self.engine = None
        self._state = _STATE_IDLE
        self._prev_cwd: Optional[str] = None

        self.view = _PygameView(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.view)

        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._on_frame)

    # ---------- 生命周期 ----------
    def start(self):
        """启动游戏渲染循环。重复调用无副作用。"""
        if self._state != _STATE_IDLE:
            return

        try:
            # 确保 pygame 子系统已初始化（幂等）
            if not pygame.get_init():
                pygame.init()
            if not pygame.mixer.get_init():
                try:
                    pygame.mixer.init()
                except Exception:
                    pass

            pygame.font.init()

            # 先切工作目录再导入引擎：引擎里有模块在 import 阶段就读 fonts/ 等相对路径资源
            if self.game_dir:
                self._prev_cwd = os.getcwd()
                os.chdir(self.game_dir)

            # 解析 Engine 工厂
            if self._engine_factory is not None:
                factory = self._engine_factory
            else:
                from engine_src.engine.core.engine import Engine as _DefaultEngine
                factory = _DefaultEngine

            kwargs = dict(self._engine_kwargs)
            kwargs.setdefault("headless", True)
            self.engine = factory(self.game_title, self.game_size, **kwargs)

            # 全屏请求 → 通过信号让宿主处理（嵌入场景下不应 widget 自己 showFullScreen）
            def _on_fs_request():
                self.fullscreen_requested.emit()
            self.engine.request_fullscreen = _on_fs_request

            self.engine.setup()

            if self.per_frame_cwd:
                # 引擎已经建好，立刻把 cwd 还给宿主，之后每帧临时切回去
                self._release_cwd()

            self.view.setFocus(Qt.FocusReason.OtherFocusReason)
            interval = max(1, int(1000 / (self.engine.fps or self.fps)))
            self.timer.start(interval)
            self._state = _STATE_RUNNING
            self.started.emit()

        except Exception as e:
            # 启动失败，回滚
            self._state = _STATE_IDLE
            self.timer.stop()
            self.engine = None
            self._restore_cwd()
            self.error_occurred.emit(f"启动失败: {e}")

    def pause(self):
        """暂停渲染循环（保留引擎状态）。"""
        if self._state != _STATE_RUNNING:
            return
        self.timer.stop()
        self._state = _STATE_PAUSED
        self.paused.emit()

    def resume(self):
        """从暂停恢复。"""
        if self._state != _STATE_PAUSED:
            return
        # 清空暂停期间累积的时间差，避免恢复后 delta_time 跳变
        if self.engine is not None:
            try:
                self.engine.clock.tick(0)
            except Exception:
                pass
        interval = max(1, int(1000 / (self.engine.fps if self.engine else self.fps)))
        self.timer.start(interval)
        self._state = _STATE_RUNNING
        self.resumed.emit()

    def stop(self):
        """停止游戏并清理资源。可重复调用。"""
        if self._state == _STATE_IDLE:
            return
        self.timer.stop()
        engine = self.engine
        self.engine = None
        self._state = _STATE_IDLE

        if engine is not None:
            try:
                engine.stop()
            except Exception:
                pass
            try:
                engine._cleanup()          # 幂等，内部有 _cleaned_up 保护
            except Exception:
                pass

        self._restore_cwd()
        self.stopped.emit()

    # ---------- 状态查询 ----------
    def is_running(self) -> bool:
        return self._state == _STATE_RUNNING

    def is_paused(self) -> bool:
        return self._state == _STATE_PAUSED

    def get_engine(self):
        """获取底层 Engine（如需订阅 event bus、调用自定义方法等）。"""
        return self.engine

    # ---------- 转发常用游戏 API ----------
    def start_dialog_game(self, *args, **kwargs):
        """转发到 Engine.start_dialog_game，供宿主在 UI 上点击"开始游戏"时调用。"""
        if self.engine is not None:
            self.engine.start_dialog_game(*args, **kwargs)

    # ---------- 内部 ----------
    def _on_frame(self):
        engine = self.engine
        if engine is None:
            self.timer.stop()
            return
        try:
            with self._frame_cwd():
                alive = engine.tick()
        except Exception as e:
            self.timer.stop()
            self._state = _STATE_IDLE
            self.engine = None  # ★ 先置 None，让 _post_event 拦截
            try:
                engine._cleanup()
            except Exception:
                pass
            self._restore_cwd()
            self.error_occurred.emit(f"运行时异常: {e}")
            self.stopped.emit()
            return
        if not alive:
            self.stop()
            return
        self.view.refresh()

    def _restore_cwd(self):
        if self._prev_cwd is not None:
            try:
                os.chdir(self._prev_cwd)
            except Exception:
                pass
            self._prev_cwd = None

    def _release_cwd(self):
        """per_frame_cwd 模式：先回宿主目录，但保留 _prev_cwd 作为 stop 时的归位点"""
        if self._prev_cwd is not None:
            try:
                os.chdir(self._prev_cwd)
            except Exception:
                pass

    @contextlib.contextmanager
    def _frame_cwd(self):
        """只在 tick 期间占用 game_dir，避免长期改掉宿主（编辑器）的工作目录"""
        if not (self.per_frame_cwd and self.game_dir and self._prev_cwd):
            yield
            return
        current = os.getcwd()
        switched = False
        try:
            if os.path.normcase(os.path.abspath(current)) != os.path.normcase(os.path.abspath(self.game_dir)):
                os.chdir(self.game_dir)
                switched = True
            yield
        finally:
            if switched:
                try:
                    os.chdir(current)
                except Exception:
                    pass

    def closeEvent(self, e):
        # 组件作为 top-level 窗口被关闭时兜底
        self.stop()
        super().closeEvent(e)