"""
Runtime 剧本预览接口（PreviewRuntime）

用途：
- 编辑器"剧本实时预览"把未保存的剧本数据直接推进 Runtime，不需要写盘
- 播放器 `--preview` 启动参数直接进入预览状态
- 调试器 TCP 服务通过 preview_* 命令远程驱动（跨线程请求会排队到主线程执行）

线程约定：
- 除 submit()/get_cached_state() 外，其余方法都必须在引擎主线程（tick 所在线程）调用
- 非主线程一律用 submit(action, **params) 投递，由 Engine.tick() 里的 pump() 执行
"""

import copy
import threading
from collections import deque

from engine_src.engine.core import log

PREVIEW_PROTOCOL_VERSION = 1

# 三种推送模式
MODE_LIVE = "live"    # 打字即时刷新：不跑脚本、不放语音、不记历史
MODE_SEEK = "seek"    # 跳到某个节点：按预览选项决定跑不跑脚本
MODE_START = "start"  # 重置预览并从某个节点开始


def norm_res_path(path) -> str:
    """把各种写法的路径统一成引擎内部使用的相对路径（正斜杠、去 res/ 前缀）"""
    if not path:
        return ""
    p = str(path).replace("\\", "/").strip()
    while p.startswith("res/"):
        p = p[4:]
    return p


class PreviewOptions:
    """预览行为开关，编辑器面板与 TCP 命令都能改"""

    _FIELDS = (
        "execute_script",   # 节点 script（CFG 演出）是否真执行
        "play_voice",       # 是否播放语音
        "record_history",   # 是否写入回溯（backlog）
        "instant_text",     # live 模式下是否直接显示完整文本（不走打字机）
        "reset_scene_on_enter",  # 进入/重置预览时清空背景立绘BGM
        "keep_variables",   # 重置预览时保留好感度与 flag
    )

    def __init__(self, **kwargs):
        self.execute_script = True
        self.play_voice = True
        self.record_history = True
        self.instant_text = True
        self.reset_scene_on_enter = True
        self.keep_variables = False
        self.update(kwargs)

    def update(self, kwargs: dict):
        if not kwargs:
            return self
        for key, value in dict(kwargs).items():
            if key in self._FIELDS and value is not None:
                setattr(self, key, bool(value))
            elif key not in self._FIELDS:
                log.log(1, f"[PREVIEW] 忽略未知预览选项: {key}")
        return self

    def to_dict(self) -> dict:
        return {key: getattr(self, key) for key in self._FIELDS}


class PreviewRuntime:
    """引擎侧剧本预览控制器，挂在 Engine.preview 上"""

    def __init__(self, engine):
        self.engine = engine
        self.options = PreviewOptions()

        self.active = False
        self.source_path = ""      # 正在预览的剧本（res 相对路径，仅作标识/跳转匹配用）
        self.data = None           # 当前预览的剧本数据（内存 dict）
        self.displayed_index = 0   # 画面上正在显示的节点
        self.push_count = 0
        self.last_error = ""

        self._queue = deque()
        self._lock = threading.Lock()
        self._snapshot = {}

    # ------------------------------------------------------------------ #
    # 跨线程入口
    # ------------------------------------------------------------------ #
    def submit(self, action: str, **params) -> dict:
        """供 TCP / 其它线程调用：把预览请求排到主线程执行"""
        if action not in self._ACTIONS:
            return {"status": "error", "msg": f"unknown preview action: {action}"}
        with self._lock:
            self._queue.append((action, params))
        return {"status": "ok", "queued": True, "action": action}

    def pump(self):
        """由 Engine.tick() 每帧调用，执行排队的预览请求"""
        while True:
            with self._lock:
                if not self._queue:
                    return
                action, params = self._queue.popleft()
            self._run_action(action, params)

    def clear_requests(self):
        with self._lock:
            self._queue.clear()

    def _run_action(self, action: str, params: dict):
        try:
            self._ACTIONS[action](self, **(params or {}))
        except Exception as e:
            self.last_error = f"{action} 执行失败: {e}"
            log.log(2, f"[PREVIEW] {self.last_error}")
            self._emit("preview_error", {"action": action, "msg": str(e)})

    # ------------------------------------------------------------------ #
    # 主线程 API
    # ------------------------------------------------------------------ #
    def enter(self, source_path=None, data=None, index=0, options=None) -> dict:
        """进入（或重置）预览状态：可选清空场景与变量，然后显示指定节点"""
        self.options.update(options or {})
        engine = self.engine

        if not isinstance(data, dict):
            if not source_path:
                self.last_error = "进入预览失败：缺少剧本数据或剧本路径"
                return {"status": "error", "msg": self.last_error}
            data = engine.dialog.load_dialogue(norm_res_path(source_path))
            if not isinstance(data, dict):
                self.last_error = f"剧本读取失败: {source_path}"
                return {"status": "error", "msg": self.last_error}
        if not isinstance(data.get("dialogs"), list) or not data["dialogs"]:
            # 空剧本直接报错，避免把运行时切到一个什么都没有的预览态
            self.last_error = "进入预览失败：剧本没有任何对话条目"
            return {"status": "error", "msg": self.last_error}

        self.active = True
        self.source_path = norm_res_path(source_path)
        self.data = data
        self.push_count = 0
        engine.in_dialog_game = True
        engine.is_looking_backtext = False
        engine.save_game_ui_active = False
        engine.dialog_backlog.active = False

        try:
            engine.ugc_ui_manager.clear_ui()
        except Exception as e:
            log.log(2, f"[PREVIEW] 清空主菜单UI失败 {e}")
        try:
            if engine.main_menu_bgm is not None:
                engine.main_menu_bgm.stop()
        except Exception:
            pass

        engine.cfg_decoder.reset()
        engine.dialog.stop_voice()
        engine.dialog.is_choice_active = False
        engine.dialog_choice.set_active(False)
        engine.dialog_choice.clear_options()

        if self.options.reset_scene_on_enter:
            self.clear_scene()
        if not self.options.keep_variables:
            self.reset_variables()
            self.clear_history()
        engine.dialog.executed_script_indices.clear()

        log.log(0, f"[PREVIEW] 进入预览: {self.source_path or '<内存剧本>'}")
        self._emit("preview_enter", {"source_path": self.source_path, "index": index})
        return self.show(index, MODE_START)

    def exit(self) -> dict:
        """退出预览：只停预览标记，画面交给调用方（编辑器/播放器）决定后续"""
        if not self.active:
            return {"status": "ok", "msg": "当前不在预览状态"}
        self.active = False
        self.clear_requests()
        self.engine.dialog.stop_voice()
        log.log(0, "[PREVIEW] 退出预览")
        self._emit("preview_exit", {})
        return {"status": "ok"}

    def push(self, data=None, source_path=None, index=None, mode=MODE_LIVE) -> dict:
        """推送一版剧本数据（编辑器改动实时同步）；index 为 None 时保持当前节点"""
        if not self.active:
            return self.enter(source_path=source_path, data=data, index=index or 0)
        if not isinstance(data, dict):
            self.last_error = "推送失败：剧本数据不是字典"
            return {"status": "error", "msg": self.last_error}

        self.data = data
        if source_path is not None:
            self.source_path = norm_res_path(source_path)
        self.push_count += 1

        if index is None:
            index = self.displayed_index
        # 剧本结构可能变了，节点数变少时把画面拉回最后一句
        total = len(self.get_dialogs())
        if total == 0:
            self.last_error = "剧本没有任何对话条目"
            return {"status": "error", "msg": self.last_error}
        if index >= total:
            index = total - 1
        return self.show(index, mode)

    def show(self, index=0, mode=MODE_SEEK) -> dict:
        """显示第 index 个节点（0 基）"""
        dialogs = self.get_dialogs()
        if not dialogs:
            self.last_error = "剧本没有任何对话条目"
            return {"status": "error", "msg": self.last_error}

        try:
            index = int(index or 0)
        except (TypeError, ValueError):
            index = 0
        index = max(0, min(index, len(dialogs) - 1))

        dialogue = self.engine.dialog
        # 直接接管数据引用，避免走磁盘读取
        if dialogue.dialogue is not self.data:
            dialogue.load_dialogue(self.source_path, data=self.data)
        if self.source_path:
            dialogue.dialogue_file_path = self.source_path

        live = mode == MODE_LIVE
        if not live:
            # 跳节点：目标之后的"已执行脚本"记录作废，改过的 script 才会重新生效
            dialogue.executed_script_indices = {
                i for i in dialogue.executed_script_indices if i < index
            }
            dialogue.is_choice_active = False
            dialogue.this_dialogue_is_finished = False

        shown = dialogue.show_node(
            index,
            execute_script=self.options.execute_script and not live,
            play_voice=self.options.play_voice and not live,
            record_history=self.options.record_history and not live,
        )
        self.displayed_index = index

        if live and self.options.instant_text:
            self._settle_current_page()

        state = self.get_state()
        self._emit("preview_show", {"index": index, "mode": mode, "shown": shown})
        return {"status": "ok", "shown": shown, "data": state}

    def seek(self, index=0) -> dict:
        return self.show(index, MODE_SEEK)

    def step(self, delta=1) -> dict:
        return self.show(self.displayed_index + int(delta), MODE_SEEK)

    def reload(self) -> dict:
        """从磁盘重新读取正在预览的剧本（编辑器保存后可调用）"""
        if not self.source_path:
            return {"status": "error", "msg": "当前预览没有关联剧本文件"}
        res = self.engine.resource_manager
        # 丢掉资源缓存，保证读到磁盘上的最新内容
        if hasattr(res, "invalidate"):
            res.invalidate(self.source_path)
        data = res.load_json_file(self.source_path)
        if not isinstance(data, dict):
            self.last_error = f"重新读取剧本失败: {self.source_path}"
            return {"status": "error", "msg": self.last_error}
        return self.push(data=data, index=self.displayed_index, mode=MODE_SEEK)

    def set_options(self, **kwargs) -> dict:
        self.options.update(kwargs)
        return {"status": "ok", "options": self.options.to_dict()}

    def clear_scene(self) -> dict:
        self.engine.scene.clear()
        self.engine.dialog.stop_voice()
        return {"status": "ok"}

    def reset_variables(self) -> dict:
        dialogue = self.engine.dialog
        dialogue.flags = set()
        default_affection = {}
        try:
            for char_name in list(dialogue.characters_affection.keys()):
                default_affection[char_name] = 0
        except Exception:
            default_affection = {}
        dialogue.characters_affection = default_affection
        return {"status": "ok"}

    def clear_history(self) -> dict:
        self.engine.dialog.history_text = []
        self.engine.dialog_backlog.clear()
        return {"status": "ok"}

    def set_variables(self, flags=None, affection=None) -> dict:
        dialogue = self.engine.dialog
        if flags is not None:
            dialogue.flags = set(str(f) for f in flags)
        if affection is not None:
            for name, value in dict(affection).items():
                try:
                    dialogue.characters_affection[str(name)] = int(value)
                except (TypeError, ValueError):
                    log.log(1, f"[PREVIEW] 非法好感度 {name}={value}")
        self._refresh_displayed()
        return {"status": "ok", "data": self.get_state()}

    # ------------------------------------------------------------------ #
    # 查询
    # ------------------------------------------------------------------ #
    def get_dialogs(self) -> list:
        if not isinstance(self.data, dict):
            return []
        dialogs = self.data.get("dialogs")
        return dialogs if isinstance(dialogs, list) else []

    def match_preview_source(self, path) -> dict | None:
        """选项跳转时用来判断目标是否就是正在预览的剧本（是则用内存数据）"""
        if not self.active or not isinstance(self.data, dict):
            return None
        target = norm_res_path(path)
        if target and self.source_path and target == self.source_path:
            return self.data
        return None

    def get_state(self) -> dict:
        dialogue = getattr(self.engine, "dialog", None)
        state = {
            "protocol": PREVIEW_PROTOCOL_VERSION,
            "active": self.active,
            "source_path": self.source_path,
            "displayed_index": self.displayed_index,
            "node_count": len(self.get_dialogs()),
            "cursor_index": getattr(dialogue, "current_dialogue_index", 0) if dialogue else 0,
            "runtime_file": norm_res_path(getattr(dialogue, "dialogue_file_path", "")) if dialogue else "",
            "in_dialog_game": bool(getattr(self.engine, "in_dialog_game", False)),
            "is_choice_active": bool(getattr(dialogue, "is_choice_active", False)) if dialogue else False,
            "push_count": self.push_count,
            "last_error": self.last_error,
            "options": self.options.to_dict(),
            "flags": sorted(str(f) for f in getattr(dialogue, "flags", set())) if dialogue else [],
            "affection": copy.deepcopy(getattr(dialogue, "characters_affection", {})) if dialogue else {},
            "background": self.engine.scene.backgrounds[0].image_path if self.engine.scene.backgrounds else "None",
            "bgm": self.engine.scene.bgm[0].path if self.engine.scene.bgm else "None",
        }
        self._snapshot = state
        return state

    def get_cached_state(self) -> dict:
        """跨线程安全：返回主线程最近一次计算的快照"""
        return copy.deepcopy(self._snapshot)

    # ------------------------------------------------------------------ #
    # 内部
    # ------------------------------------------------------------------ #
    def _settle_current_page(self):
        """live 模式：直接铺满当前页文本，让输入内容和选项立刻可见"""
        engine = self.engine
        try:
            engine.dialog_table.skip_all_text()
            if engine.dialog.is_choice_active:
                engine.dialog_choice.set_active(True)
        except Exception as e:
            log.log(3, f"[PREVIEW] 即时刷新文本失败 {e}")

    def _refresh_displayed(self):
        """变量变化可能影响选项可见性，重画当前节点"""
        if self.active:
            self.show(self.displayed_index, MODE_LIVE)

    def _emit(self, event_name: str, payload: dict):
        try:
            self.engine.event.emit(event_name, payload)
        except Exception:
            pass

    # action 白名单：TCP 侧只能调用这里登记的方法
    _ACTIONS = {
        "enter": enter,
        "push": push,
        "show": show,
        "seek": seek,
        "step": step,
        "reload": reload,
        "exit": exit,
        "set_options": set_options,
        "clear_scene": clear_scene,
        "reset_variables": reset_variables,
        "clear_history": clear_history,
        "set_variables": set_variables,
    }
