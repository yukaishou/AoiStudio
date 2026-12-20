"""
剧本实时预览面板（编辑器侧）

两种后端，共用一套接口，剧本编辑器只认 RuntimePreviewPanel：
- 内嵌运行时：直接把 engine_src 的 Engine 以 headless 模式跑在 Qt 定时器里，画面在编辑器里
- 独立播放器：拉起 debug player（--preview），通过调试 TCP 端口(8877) 推 preview_* 命令
  打包后的编辑器里没有引擎源码，就自动走这条路径

对应 Runtime 侧接口见 engine_src/engine/core/preview_runtime.py
"""

from __future__ import annotations

import importlib.util
import json
import os
import queue
import select
import socket
import subprocess
import sys
import threading
import time
import traceback

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
    QStackedWidget, QVBoxLayout, QWidget,
)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EDITOR_DIR = os.path.dirname(os.path.abspath(__file__))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

MODE_INPROCESS = "inprocess"
MODE_EXTERNAL = "external"
MODE_TEXT = {
    MODE_INPROCESS: "内嵌运行时（画面嵌在编辑器）",
    MODE_EXTERNAL: "独立播放器（TCP 驱动）",
}

PREVIEW_HOST = "127.0.0.1"
PREVIEW_PORT = 8877

# 预览模式常量，与 preview_runtime.MODE_* 保持一致
LIVE = "live"
SEEK = "seek"
START = "start"


# --------------------------------------------------------------------------- #
# 项目相关小工具
# --------------------------------------------------------------------------- #
def load_project_game_config(project_path: str) -> dict:
    """读项目 config/game.json，缺字段就用默认值"""
    config = {"name": "AoiStudio Preview", "game_size": [1200, 768]}
    try:
        with open(os.path.join(project_path, "config", "game.json"), "r", encoding="utf-8") as f:
            raw = json.load(f)
        config["name"] = raw.get("name", config["name"])
        size = raw.get("game_size")
        if isinstance(size, (list, tuple)) and len(size) == 2:
            config["game_size"] = [int(size[0]), int(size[1])]
    except Exception:
        pass
    return config


def to_res_relative(project_path: str, file_path: str) -> str:
    """把剧本绝对路径换算成引擎使用的 res 相对路径；不在 res 下就退回文件名"""
    if not file_path:
        return ""
    res_dir = os.path.abspath(os.path.join(project_path, "res"))
    abs_path = os.path.abspath(file_path)
    try:
        if os.path.commonpath([res_dir, abs_path]) == res_dir:
            return os.path.relpath(abs_path, res_dir).replace("\\", "/")
    except ValueError:
        pass
    return os.path.basename(abs_path)


def read_cached_path(cache_file: str) -> str:
    """
    读编辑器 caches/*.txt 里记录的 exe 路径。
    打包版 cwd 就是编辑器目录；源码运行（从仓库根启动）时 caches 在 editor/ 下，两种都试。
    """
    candidates = [cache_file, os.path.join(EDITOR_DIR, cache_file)]
    for path in candidates:
        try:
            if not os.path.exists(path):
                continue
            with open(path, "r", encoding="utf-8") as f:
                value = f.read().strip()
            if value:
                return value
        except Exception:
            continue
    return ""


def engine_module_importable() -> bool:
    """
    判断引擎模块是否可用（不再只看 engine_src/engine 目录是否存在）：
    - 源码环境：engine_src/engine 目录存在
    - 打包环境：engine_src 或 engine 能被 importlib 定位
    """
    if os.path.isdir(os.path.join(REPO_ROOT, "engine_src", "engine")):
        return True
    for name in ("engine_src", "engine"):
        try:
            if importlib.util.find_spec(name) is not None:
                return True
        except Exception:
            continue
    return False


def find_debug_player() -> str:
    """
    定位 debug player 可执行文件，优先级：
    1. 编辑器 caches/debug_player_path.txt（安装扩展时写入）
    2. 环境变量 AOISTUDIO_PLAYER（源码版调试用）
    """
    exe = read_cached_path(os.path.join("caches", "debug_player_path.txt"))
    if exe and os.path.exists(exe):
        return exe
    env = os.environ.get("AOISTUDIO_PLAYER", "").strip()
    if env and os.path.exists(env):
        return env
    return ""


def import_engine_class(project_path: str):
    """
    在项目目录下导入 Engine（引擎有模块在 import 阶段就读 fonts/ 相对路径资源，
    所以必须先把 cwd 切到项目根，导入完再还原）。
    兼容源码包名 engine_src.engine.core.engine 与打包摊平后的 engine.core.engine。
    :return: (Engine 类或 None, 错误信息)
    """
    prev_cwd = os.getcwd()
    try:
        os.chdir(project_path)
        try:
            from engine_src.engine.core.engine import Engine
            return Engine, ""
        except ImportError:
            from engine.core.engine import Engine
            return Engine, ""
    except Exception as e:
        traceback.print_exc()
        return None, f"引擎导入失败：{e}"
    finally:
        try:
            os.chdir(prev_cwd)
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# 后端：内嵌运行时
# --------------------------------------------------------------------------- #
class InProcessBackend:
    mode = MODE_INPROCESS

    def __init__(self):
        self.widget = None

    def check(self, project_path: str):
        if project_path and not os.path.isdir(project_path):
            return False, "项目目录不存在"
        if not engine_module_importable():
            return False, "找不到引擎模块（源码版需 engine_src/engine，发布版需打包时包含引擎）"
        try:
            import pygame  # noqa: F401
        except Exception:
            return False, "当前 Python 环境没有安装 pygame-ce"
        if not os.path.exists(os.path.join(project_path, "fonts", "default.ttf")):
            return False, "项目缺少 fonts/default.ttf，无法内嵌预览"
        for cfg in ("config/dialog_index.json", "config/main_menu.json", "config/game.json"):
            if not os.path.exists(os.path.join(project_path, cfg)):
                return False, f"项目缺少 {cfg}"
        return True, ""

    def create_view(self, project_path: str, game_title: str, game_size):
        engine_cls, err = import_engine_class(project_path)
        if engine_cls is None:
            raise RuntimeError(err)
        from editor.runtime_to_editor.game_lablel import GalgameWidget
        self.widget = GalgameWidget(
            game_title=f"{game_title} [PREVIEW]",
            game_size=tuple(game_size),
            game_dir=project_path,
            engine_factory=engine_cls,
            per_frame_cwd=True,
            smooth_scale=True,
            background_color="#111111",
        )
        return self.widget

    def start(self, data, source_path, index, options):
        if self.widget is None:
            return {"status": "error", "msg": "预览视图还没建好"}
        self.widget.start()
        engine = self.widget.get_engine()
        if engine is None:
            return {"status": "error", "msg": "内嵌运行时启动失败，详见编辑器控制台"}
        return engine.preview.enter(
            source_path=source_path, data=data, index=index, options=options)

    def call(self, method: str, **params):
        engine = self.widget.get_engine() if self.widget else None
        if engine is None:
            return {"status": "error", "msg": "预览未在运行"}
        fn = getattr(engine.preview, method, None)
        if fn is None:
            return {"status": "error", "msg": f"运行时没有接口 {method}"}
        return fn(**params)

    def state(self):
        engine = self.widget.get_engine() if self.widget else None
        if engine is None:
            return {}
        try:
            return engine.preview.get_state()
        except Exception:
            return {}

    def stop(self):
        if self.widget is not None:
            try:
                self.widget.stop()
            except Exception:
                pass
            self.widget = None

    def is_running(self):
        return bool(self.widget and self.widget.is_running())


# --------------------------------------------------------------------------- #
# 后端：独立播放器 + 调试 TCP
# --------------------------------------------------------------------------- #
class ExternalBackend(QObject):
    """拉起 debug player（--preview），用 JSON-line 协议把 preview_* 命令发给运行时"""

    mode = MODE_EXTERNAL

    # 工作线程 -> 主线程的回调投递（Qt 自动跨线程排队，避免直接碰 UI 控件）
    state_received = Signal(dict)
    error_occurred = Signal(str)

    def __init__(self, on_state=None, on_error=None, parent=None):
        super().__init__(parent)
        if on_state is not None:
            self.state_received.connect(on_state)
        if on_error is not None:
            self.error_occurred.connect(on_error)

        self.proc = None
        self.label = None
        self.project_path = ""
        self._state_cache = {}
        self._cmd = queue.Queue()
        self._thread = None
        self._alive = False
        self._sock = None
        self._buf = b""
        self._send_buf = b""
        self._last_poll = 0.0

    def check(self, project_path: str):
        exe = find_debug_player()
        if not exe or not os.path.exists(exe):
            return False, "还没有安装调试播放器（AoiStudio / 安装扩展，或设置 AOISTUDIO_PLAYER）"
        if not os.path.isdir(project_path):
            return False, "项目目录不存在"
        return True, ""

    def create_view(self, project_path: str, game_title: str, game_size):
        self.label = QLabel(
            "独立播放器预览\n\n"
            "已在本机启动带 --preview 参数的播放器窗口，剧本编辑器的改动会通过\n"
            f"调试端口 {PREVIEW_PORT} 实时推送过去（画面在播放器窗口里）。\n\n"
            "想要把画面嵌在编辑器里，请从源码环境运行编辑器并选择“内嵌运行时”。"
        )
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setWordWrap(True)
        self.label.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        return self.label

    def set_project_path(self, project_path: str):
        self.project_path = project_path

    def start(self, data, source_path, index, options):
        exe = find_debug_player()
        if not exe or not os.path.exists(exe):
            return {"status": "error", "msg": "找不到播放器可执行文件"}
        args = [exe, "--preview", source_path or "", "--preview-index", str(int(index or 0))]
        if not (options or {}).get("execute_script", True):
            args.append("--preview-no-script")
        if not (options or {}).get("play_voice", True):
            args.append("--preview-quiet")
        if not (options or {}).get("reset_scene_on_enter", True):
            args.append("--preview-keep-scene")
        if (options or {}).get("keep_variables", False):
            args.append("--preview-keep-vars")
        creation = getattr(subprocess, "CREATE_NEW_CONSOLE", 0) if os.name == "nt" else 0
        try:
            self.proc = subprocess.Popen(args, cwd=self.project_path, creationflags=creation)
        except Exception as e:
            return {"status": "error", "msg": f"播放器启动失败：{e}"}

        self._alive = True
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        # 内存数据在连接建立后整包推送一次，未保存的改动也能立刻看到
        self.submit("preview_enter", {
            "source_path": source_path or "",
            "data": data,
            "index": int(index or 0),
            "options": options or {},
        })
        return {"status": "ok"}

    def submit(self, cmd: str, params: dict = None):
        """把命令排进发送队列（非阻塞，UI 线程可直接调）"""
        if not self._alive:
            return {"status": "error", "msg": "播放器连接尚未就绪"}
        self._cmd.put({"cmd": cmd, "params": params or {}})
        return {"status": "ok", "queued": True}

    def call(self, method: str, **params):
        self.submit("preview_" + method, params)
        return {"status": "ok", "queued": True}

    def state(self):
        return self._state_cache

    def stop(self):
        self._alive = False
        try:
            self._cmd.put_nowait(None)
        except Exception:
            pass
        if self.proc is not None:
            try:
                self.proc.terminate()
            except Exception:
                pass
            self.proc = None
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
            self._sock = None

    def is_running(self):
        return bool(self._alive and (self.proc is None or self.proc.poll() is None))

    # ---------- 工作线程 ----------
    def _loop(self):
        while self._alive:
            if self._sock is None:
                if not self._connect():
                    time.sleep(0.4)
                    continue
            try:
                self._pump_once()
            except (OSError, ConnectionError) as e:
                self.error_occurred.emit(f"与播放器断开：{e}")
                self._drop_socket()
            time.sleep(0.03)
        self._drop_socket()

    def _connect(self) -> bool:
        try:
            sock = socket.create_connection((PREVIEW_HOST, PREVIEW_PORT), timeout=1.0)
            sock.setblocking(False)
            self._sock = sock
            self._buf = b""
            return True
        except OSError:
            return False

    def _drop_socket(self):
        if self._sock is not None:
            try:
                self._sock.close()
            except Exception:
                pass
        self._sock = None

    def _pump_once(self):
        # 1. 把待处理命令追加到发送缓冲
        while True:
            try:
                item = self._cmd.get_nowait()
            except queue.Empty:
                break
            if item is None:
                return
            self._send_buf += (json.dumps(item, ensure_ascii=False) + "\n").encode("utf-8")

        # 2. 定时轮询状态（发送缓冲空闲时再追加，避免堆积）
        now = time.time()
        if now - self._last_poll > 0.8 and not self._send_buf:
            self._last_poll = now
            self._send_buf += (json.dumps({"cmd": "preview_state"}) + "\n").encode("utf-8")

        # 3. 非阻塞发送（sendall 在非阻塞 socket 上会抛 BlockingIOError）
        if self._send_buf:
            try:
                sent = self._sock.send(self._send_buf)
                self._send_buf = self._send_buf[sent:]
            except BlockingIOError:
                pass
            except OSError as e:
                raise ConnectionError(f"发送失败：{e}")

        # 4. 收回复
        readable, _, _ = select.select([self._sock], [], [], 0.05)
        if not readable:
            return
        data = self._sock.recv(65536)
        if not data:
            raise ConnectionError("播放器已关闭连接")
        self._buf += data
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            self._handle_reply(line)

    def _handle_reply(self, line: bytes):
        try:
            reply = json.loads(line.decode("utf-8"))
        except Exception:
            return
        status = reply.get("status")
        if status == "error":
            self.error_occurred.emit(str(reply.get("msg", "未知错误")))
            return
        if "data" in reply and isinstance(reply["data"], dict) and "displayed_index" in reply["data"]:
            self._state_cache = reply["data"]
            self.state_received.emit(reply["data"])


# --------------------------------------------------------------------------- #
# 预览面板
# --------------------------------------------------------------------------- #
class RuntimePreviewPanel(QWidget):
    """剧本编辑器右侧的实时预览面板"""

    status_changed = Signal(str)
    node_changed = Signal(int)
    runtime_error = Signal(str)

    POLL_INTERVAL_MS = 700

    def __init__(self, project_path: str, parent=None):
        super().__init__(parent)
        self.project_path = project_path
        self.source_path = ""
        self.running = False
        self.backend = None
        self._data_provider = None

        game_cfg = load_project_game_config(project_path)
        self.game_title = game_cfg["name"]
        self.game_size = game_cfg["game_size"]

        self.inprocess = InProcessBackend()
        self.external = ExternalBackend(
            on_state=self._on_backend_state, on_error=self._on_backend_error)

        root = QVBoxLayout(self)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(4)

        # ---- 工具条第一行：模式 / 启动停止 ----
        row1 = QHBoxLayout()
        row1.addWidget(QLabel("预览方式"))
        self.cb_mode = QComboBox()
        for mode in (MODE_INPROCESS, MODE_EXTERNAL):
            ok, msg = self._check_mode(mode)
            self.cb_mode.addItem(f"{MODE_TEXT[mode]}{'' if ok else '（不可用）'}", mode)
            idx = self.cb_mode.count() - 1
            self.cb_mode.setItemData(idx, msg, Qt.ToolTipRole)
            if not ok:
                item = self.cb_mode.model().item(idx)
                if item is not None:
                    item.setEnabled(False)
        # 默认内嵌优先，不可用再退到独立播放器
        default_mode = MODE_INPROCESS if self._check_mode(MODE_INPROCESS)[0] else MODE_EXTERNAL
        self.cb_mode.setCurrentIndex(max(self.cb_mode.findData(default_mode), 0))
        self.cb_mode.currentIndexChanged.connect(self._on_mode_changed)
        row1.addWidget(self.cb_mode, 1)

        self.btn_start = QPushButton("启动预览")
        self.btn_start.clicked.connect(lambda: self.start_preview())
        self.btn_stop = QPushButton("停止")
        self.btn_stop.clicked.connect(lambda: self.stop_preview())
        self.btn_stop.setEnabled(False)
        row1.addWidget(self.btn_start)
        row1.addWidget(self.btn_stop)
        root.addLayout(row1)

        # ---- 工具条第二行：同步选项 ----
        row2 = QHBoxLayout()
        self.cb_follow = QCheckBox("跟随选中节点")
        self.cb_follow.setChecked(True)
        self.cb_live = QCheckBox("输入即时刷新")
        self.cb_live.setChecked(True)
        self.cb_script = QCheckBox("执行脚本")
        self.cb_script.setChecked(True)
        self.cb_script.setToolTip("勾选后跳句会真的执行该句 script（CFG 演出）；打字即时刷新始终不执行")
        self.cb_voice = QCheckBox("语音")
        self.cb_voice.setChecked(True)
        self.cb_voice.setToolTip("勾选后跳句播放语音；打字即时刷新始终静音")
        for w in (self.cb_follow, self.cb_live, self.cb_script, self.cb_voice):
            row2.addWidget(w)
        row2.addStretch(1)
        root.addLayout(row2)
        # 执行开关改动同步给运行时（live 始终不跑脚本，所以只有这两个有意义）
        self.cb_script.toggled.connect(lambda _=False: self.set_options())
        self.cb_voice.toggled.connect(lambda _=False: self.set_options())

        # ---- 工具条第三行：播放控制 ----
        row3 = QHBoxLayout()
        self.btn_prev = QPushButton("◀ 上一句")
        self.btn_prev.clicked.connect(lambda: self._step(-1))
        self.btn_next = QPushButton("下一句 ▶")
        self.btn_next.clicked.connect(lambda: self._step(1))
        self.btn_restart = QPushButton("从本句重开")
        self.btn_restart.clicked.connect(lambda: self.restart_preview())
        self.btn_restart.setToolTip("清空场景与变量后重新进入预览")
        self.btn_clear_scene = QPushButton("清空画面")
        self.btn_clear_scene.clicked.connect(self._clear_scene)
        for w in (self.btn_prev, self.btn_next, self.btn_restart, self.btn_clear_scene):
            row3.addWidget(w)
        row3.addStretch(1)
        root.addLayout(row3)

        # ---- 画面 ----
        self.stack = QStackedWidget()
        self.placeholder = QLabel("预览未启动")
        self.placeholder.setAlignment(Qt.AlignCenter)
        self.stack.addWidget(self.placeholder)
        self.stack.setCurrentWidget(self.placeholder)
        self.stack.setMinimumSize(320, 200)
        root.addWidget(self.stack, 1)

        # ---- 状态栏 ----
        self.lbl_status = QLabel("就绪")
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("color:#8ab4f8;")
        root.addWidget(self.lbl_status)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(self.POLL_INTERVAL_MS)
        self._poll_timer.timeout.connect(self._poll_state)

    # ---------- 能力检查 ----------
    def _backend_for(self, mode: str):
        return self.inprocess if mode == MODE_INPROCESS else self.external

    def _check_mode(self, mode: str):
        return self._backend_for(mode).check(self.project_path)

    def _current_mode(self) -> str:
        return self.cb_mode.currentData() or MODE_INPROCESS

    def _on_mode_changed(self):
        if self.running:
            self.stop_preview()
        self._set_status(f"预览方式：{MODE_TEXT[self._current_mode()]}")

    # ---------- 剧本上下文 ----------
    def set_script_context(self, source_path: str):
        """source_path：res 下的相对路径（跳转匹配与 --preview 参数用）"""
        self.source_path = source_path or ""

    def set_data_provider(self, provider):
        """
        注册取数据回调：provider() -> (剧本 dict, 当前行号) 或 剧本 dict。
        点"启动预览"/"从本句重开"时用，这样面板不需要反过来依赖编辑器。
        """
        self._data_provider = provider

    def _provide_data(self):
        if self._data_provider is None:
            return None, 0
        try:
            result = self._data_provider()
        except Exception:
            traceback.print_exc()
            return None, 0
        if isinstance(result, tuple):
            data = result[0] if len(result) > 0 else None
            index = result[1] if len(result) > 1 and isinstance(result[1], int) else 0
            return data, index
        return result, 0

    def follow_enabled(self) -> bool:
        return self.cb_follow.isChecked()

    def live_enabled(self) -> bool:
        return self.cb_live.isChecked()

    def is_running(self) -> bool:
        return self.running

    def options(self) -> dict:
        return {
            "execute_script": self.cb_script.isChecked(),
            "play_voice": self.cb_voice.isChecked(),
            "record_history": True,
            "instant_text": True,
            "reset_scene_on_enter": True,
            "keep_variables": False,
        }

    # ---------- 生命周期 ----------
    def start_preview(self, data: dict = None, index: int = None) -> bool:
        if self.running:
            self.stop_preview()

        if not isinstance(data, dict):
            data, provider_index = self._provide_data()
            if index is None:
                index = provider_index
        if index is None:
            index = 0

        mode = self._current_mode()
        ok, msg = self._check_mode(mode)
        if not ok:
            self._set_status(f"{MODE_TEXT[mode]} 不可用：{msg}")
            return False

        backend = self._backend_for(mode)
        try:
            if mode == MODE_EXTERNAL:
                backend.set_project_path(self.project_path)
            view = backend.create_view(self.project_path, self.game_title, self.game_size)
        except Exception as e:
            self._set_status(f"预览视图创建失败：{e}")
            return False

        self.stack.addWidget(view)
        self.stack.setCurrentWidget(view)
        if mode == MODE_INPROCESS:
            view.error_occurred.connect(self._on_backend_error)
            view.stopped.connect(self._on_runtime_stopped)
            view.fullscreen_requested.connect(lambda: self._set_status("预览请求全屏（内嵌模式已忽略）"))

        self.backend = backend
        result = backend.start(data or {"dialogs": []}, self.source_path, int(index), self.options())
        if isinstance(result, dict) and result.get("status") not in (None, "ok"):
            msg = result.get("msg")
            self.stop_preview()  # 回收已建好的视图，别留半启动态
            self._set_status(f"预览启动失败：{msg}")
            return False

        self.running = True
        self.btn_start.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self.cb_mode.setEnabled(False)
        self._poll_timer.start()
        self._set_status(f"预览已启动（{MODE_TEXT[mode]}）：{self.source_path or '内存剧本'}")
        return True

    def stop_preview(self):
        self._poll_timer.stop()
        if self.backend is not None:
            try:
                if self.backend is self.inprocess and self.inprocess.widget is not None:
                    self.inprocess.call("exit")
                self.backend.stop()
            except Exception:
                traceback.print_exc()
            self.backend = None
        old = self.stack.currentWidget()
        if old is not None and old is not self.placeholder:
            self.stack.setCurrentWidget(self.placeholder)
            old.setParent(None)
            old.deleteLater()
        self.running = False
        self.btn_start.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self.cb_mode.setEnabled(True)
        self._set_status("预览已停止")

    def restart_preview(self, data: dict = None, index: int = None) -> bool:
        """重置场景/变量后重新进入预览"""
        if not isinstance(data, dict):
            data, provider_index = self._provide_data()
            if index is None:
                index = provider_index
        if not self.running:
            return self.start_preview(data, index or 0)
        result = self.push(data, index, START)
        return isinstance(result, dict) and result.get("status") == "ok"

    # ---------- 数据推送 ----------
    def push(self, data: dict, index: int = None, mode: str = LIVE) -> dict:
        """把一版剧本数据推给运行时；mode: live / seek / start"""
        if not self.running or self.backend is None:
            return {"status": "skipped", "msg": "预览未在运行"}
        if not isinstance(data, dict):
            return {"status": "skipped", "msg": "剧本数据无效"}
        try:
            if self.backend is self.external:
                cmd = "preview_enter" if mode == START else "preview_push"
                params = {"data": data, "source_path": self.source_path,
                          "index": index, "mode": mode}
                if mode == START:
                    params["options"] = self.options()
                return self.external.submit(cmd, params) or {"status": "ok"}
            if mode == START:
                return self.backend.call("enter", source_path=self.source_path, data=data,
                                         index=index or 0, options=self.options())
            return self.backend.call("push", data=data, source_path=self.source_path,
                                     index=index, mode=mode)
        except Exception as e:
            traceback.print_exc()
            self._on_backend_error(str(e))
            return {"status": "error", "msg": str(e)}

    def seek(self, index: int) -> dict:
        if self.backend is None or not self.running:
            return {"status": "skipped", "msg": "预览未在运行"}
        return self.backend.call("seek", index=int(index))

    def _step(self, delta: int):
        if self.running and self.backend is not None:
            self.backend.call("step", delta=delta)

    def _clear_scene(self):
        if self.running and self.backend is not None:
            self.backend.call("clear_scene")

    def set_options(self):
        """把面板上的开关同步给运行时"""
        if self.running and self.backend is not None:
            self.backend.call("set_options", **self.options())

    # ---------- 运行时状态 ----------
    def _poll_state(self):
        if self.backend is None:
            return
        state = self.backend.state()
        if state:
            self._show_state(state)

    def _on_backend_state(self, state: dict):
        self._show_state(state or {})

    def _show_state(self, state: dict):
        try:
            shown = int(state.get("displayed_index", 0))
            total = int(state.get("node_count", 0))
            cursor = int(state.get("cursor_index", shown))
            err = state.get("last_error") or ""
            text = f"预览中：第 {shown + 1}/{max(total, 1)} 句"
            if cursor != shown:
                text += f"（播放指针 {cursor + 1}）"
            bg = state.get("background") or "None"
            if bg != "None":
                text += f" | 背景 {os.path.basename(str(bg).replace(chr(92), '/'))}"
            if state.get("runtime_file") and self.source_path \
                    and state["runtime_file"] != self.source_path:
                text += f" | 已跳转到 {state['runtime_file']}"
            if err:
                text += f" | 上次错误：{err}"
            self._set_status(text)
            self.node_changed.emit(shown)
        except Exception:
            pass

    def _on_backend_error(self, message: str):
        self._set_status(f"预览错误：{message}")
        self.runtime_error.emit(str(message))

    def _on_runtime_stopped(self):
        if self.running:
            self.stop_preview()

    def _set_status(self, text: str):
        self.lbl_status.setText(text)
        self.status_changed.emit(text)

    # ---------- 宿主可见性 ----------
    def set_host_visible(self, visible: bool):
        """tab 被切走时暂停渲染，切回来再恢复，省 CPU/GPU"""
        if self.backend is not self.inprocess or not self.running:
            return
        widget = self.inprocess.widget
        if widget is None:
            return
        try:
            if visible:
                widget.resume()
                self._poll_timer.start()
            else:
                widget.pause()
                self._poll_timer.stop()
        except Exception:
            pass

    def closeEvent(self, e):
        self.stop_preview()
        super().closeEvent(e)