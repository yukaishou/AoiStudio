"""
AoiStudio 编辑器侧插件宿主

在编辑器（PySide6）进程里加载当前项目 project/plugins/ 下已启用的 .aoi 插件，
驱动 PluginBase 定义的编辑器生命周期回调：

    on_editor_load -> on_editor_start -> (on_editor_update ...) -> on_editor_end -> on_editor_unload

插件实例通过 EditorPluginAPI 与编辑器交互（在“插件”菜单里加动作、订阅编辑器事件、
读取项目路径/引擎版本等）。为兼容既有写法，实例化时把 host 作为 engine 参数传入
（插件里 self.engine.event.subscribe 仍可用，连到编辑器内部事件总线）。

设计约束：
- 只依赖 PySide6 + 标准库，不导入引擎，保持编辑器轻量。
- 单个插件出错只禁用自身，绝不让编辑器崩溃。
- 启用/禁用/卸载插件需重启编辑器（重新调用 reload）才生效，不做运行时热重载。
"""

import os
import sys
import json
import shutil
import zipfile
import tempfile
import traceback
import importlib.util
from importlib.machinery import SourceFileLoader, SourcelessFileLoader

from PySide6.QtCore import QObject, QTimer
from PySide6.QtGui import QAction


_EDITOR_DIR = os.path.dirname(os.path.abspath(__file__))


def _read_engine_version(project_path: str):
    try:
        cfg = os.path.join(project_path, "config", "game.json")
        if os.path.isfile(cfg):
            with open(cfg, "r", encoding="utf-8") as f:
                return json.load(f).get("engine_version")
    except Exception:
        pass
    return None


def _safe_extract_zip(zf: zipfile.ZipFile, target_dir: str):
    for member in zf.infolist():
        member_path = os.path.normpath(os.path.join(target_dir, member.filename))
        if not member_path.startswith(os.path.normpath(target_dir)):
            raise RuntimeError(f"Zip 路径非法逃逸: {member.filename}")
    zf.extractall(target_dir)


class EditorEventBus:
    """编辑器内部事件总线，接口与引擎 EventBus 对齐（subscribe/unsubscribe/emit/post/update）。"""

    def __init__(self):
        self._handlers = {}
        self._queue = []

    def subscribe(self, event_type, callback):
        self._handlers.setdefault(event_type, []).append(callback)

    def unsubscribe(self, event_type, callback):
        for cb in list(self._handlers.get(event_type, [])):
            if cb == callback:
                self._handlers[event_type].remove(cb)

    def emit(self, event_type, data=None):
        for cb in list(self._handlers.get(event_type, [])):
            try:
                cb(data)
            except Exception:
                traceback.print_exc()

    def post(self, event_type, data=None):
        self._queue.append((event_type, data))

    def update(self):
        while self._queue:
            et, d = self._queue.pop(0)
            self.emit(et, d)


class EditorPluginAPI:
    """传给插件构造函数的 api 对象（编辑器侧）。"""

    def __init__(self, host: "EditorPluginHost"):
        self.host = host
        self.engine = host          # 兼容 self.engine.xxx 写法
        self.event = host.event_bus  # 兼容 self.engine.event.subscribe（host 上避免与 QObject.event 冲突）

    # ---------- 模块加载 ----------
    def import_model(self, plugin_name, path, name):
        """导入插件目录下模块（path 不带 .py 后缀）。"""
        return self.host._import_model(plugin_name, path, name)

    # ---------- 跨插件调用 ----------
    def call(self, plugin_name, function_name, *args, **kwargs):
        inst = self.host.get_plugin_instance(plugin_name)
        if inst is None:
            print(f"[EditorPluginAPI] 未找到插件 '{plugin_name}'")
            return None
        if not hasattr(inst, function_name):
            print(f"[EditorPluginAPI] 插件 '{plugin_name}' 没有函数 '{function_name}'")
            return None
        try:
            return getattr(inst, function_name)(*args, **kwargs)
        except Exception as e:
            print(f"[EditorPluginAPI] 调用插件异常 {plugin_name}.{function_name}: {e}")
            return None

    def list_plugins(self):
        return list(self.host._instances.keys())

    # ---------- 编辑器 UI ----------
    def register_editor_action(self, menu_text, callback, tooltip=None):
        """在编辑器“插件”菜单里添加一项。callback 为无参可调用。返回动作 id。"""
        return self.host._add_menu_action(menu_text, callback, tooltip)

    # ---------- 事件 ----------
    def subscribe_event(self, event_name, callback):
        self.host.event_bus.subscribe(event_name, callback)
        return True

    def unsubscribe_event(self, event_name, callback):
        self.host.event_bus.unsubscribe(event_name, callback)
        return True

    def emit_event(self, event_name, data=None):
        self.host.event_bus.emit(event_name, data)
        return True

    def post_event(self, event_name, data=None):
        self.host.event_bus.post(event_name, data)
        return True

    # ---------- 项目信息 ----------
    def get_project_path(self):
        return self.host.project_path

    def get_engine_version(self):
        return self.host.engine_version

    def log(self, message, level="info"):
        print(f"[EditorPlugin:{self.host.name}][{level}] {message}")


class EditorPluginHost(QObject):
    """编辑器侧插件宿主：加载插件、驱动 on_editor_* 生命周期。"""

    name = "EditorPluginHost"

    def __init__(self, main_window=None, plugins_menu=None, update_interval_ms: int = 200):
        super().__init__(main_window)
        self.main_window = main_window
        self.plugins_menu = plugins_menu
        self.project_path = ""
        self.engine_version = None
        self._runtime_root = os.path.join(_EDITOR_DIR, "editor_plugins_runtime")
        self._instances = {}      # plugin_name -> Plugin 实例
        self._modules = {}        # plugin_name -> module
        self._wrappers = []       # [(name, inst, is_valid)]
        self._added_actions = []  # [(menu, QAction)]
        self._model_seq = 0
        # 注意：不能命名为 self.event，QObject.event 是 Qt 虚函数，覆盖会导致崩溃
        self.event_bus = EditorEventBus()

        self._timer = QTimer(self)
        self._timer.setInterval(max(50, int(update_interval_ms)))
        self._timer.timeout.connect(self._on_update)

    # ------------------------------------------------------------------ load
    def reload(self, project_path: str):
        """卸载当前全部插件，然后加载 project_path/plugins 下启用的插件。"""
        self.shutdown()
        self.project_path = project_path or ""
        self.engine_version = _read_engine_version(self.project_path) if self.project_path else None
        if not self.project_path:
            return

        plugins_dir = os.path.join(self.project_path, "plugins")
        if not os.path.isdir(plugins_dir):
            return

        # 干净的解压根目录
        try:
            if os.path.isdir(self._runtime_root):
                shutil.rmtree(self._runtime_root, ignore_errors=True)
            os.makedirs(self._runtime_root, exist_ok=True)
        except Exception:
            traceback.print_exc()
            return

        loaded_any = False
        for fn in sorted(os.listdir(plugins_dir)):
            full = os.path.join(plugins_dir, fn)
            if not os.path.isfile(full) or not fn.endswith(".aoi"):
                continue  # .aoi.disabled 天然被跳过
            if self._load_one(full):
                loaded_any = True

        # 全部加载完再统一 start
        for name, inst, valid in self._wrappers:
            if not valid:
                continue
            try:
                inst.on_editor_start()
            except Exception as e:
                traceback.print_exc()
                self._disable(name, f"on_editor_start 异常: {e}")

        if self._wrappers:
            self._timer.start()

    def _load_one(self, aoi_path: str) -> bool:
        """解压并加载单个插件；返回是否成功实例化。"""
        try:
            with zipfile.ZipFile(aoi_path) as zf:
                info = json.loads(zf.read("info.json"))
                if info.get("type") != "plugin":
                    return False
                pi = json.loads(zf.read("plugin_info.json"))
                pname = pi.get("name") or os.path.splitext(os.path.basename(aoi_path))[0]
                extract_dir = os.path.join(self._runtime_root, pname)
                os.makedirs(extract_dir, exist_ok=True)
                _safe_extract_zip(zf, extract_dir)
        except Exception as e:
            print(f"[EditorPluginHost] 读取/解压插件失败 {aoi_path}: {e}")
            return False

        # 依赖检查
        deps = pi.get("rely_ons", []) or []
        missing = [d for d in deps if d not in self._instances]
        if missing:
            print(f"[EditorPluginHost] 插件 {pname} 缺失依赖 {missing}，跳过")
            return False

        try:
            self._model_seq += 1
            mod_name = f"editor_plugin_{pname}_{self._model_seq}"
            mod = self._load_module(extract_dir, "plugin", mod_name)
            if mod is None or not hasattr(mod, "Plugin"):
                print(f"[EditorPluginHost] 插件 {pname} 无 Plugin 主类")
                return False
            api = EditorPluginAPI(self)
            self._runtime_by_plugin = getattr(self, "_runtime_by_plugin", {})
            self._runtime_by_plugin[pname] = extract_dir
            inst = mod.Plugin(api, self, pname)
            self._modules[pname] = mod
            self._instances[pname] = inst
            self._wrappers.append([pname, inst, True])
            try:
                inst.on_editor_load()
            except Exception as e:
                traceback.print_exc()
                self._disable(pname, f"on_editor_load 异常: {e}")
            return True
        except Exception as e:
            traceback.print_exc()
            print(f"[EditorPluginHost] 插件 {pname} 实例化失败: {e}")
            return False

    def _load_module(self, base_dir: str, stem: str, mod_name: str):
        """在 base_dir 下加载 {stem}.py / {stem}.pyc。"""
        py = os.path.join(base_dir, stem + ".py")
        pyc = os.path.join(base_dir, stem + ".pyc")
        if os.path.isfile(pyc):
            loader = SourcelessFileLoader(mod_name, pyc)
        elif os.path.isfile(py):
            loader = SourceFileLoader(mod_name, py)
        else:
            return None
        try:
            spec = importlib.util.spec_from_loader(mod_name, loader)
            mod = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = mod
            loader.exec_module(mod)
            return mod
        except Exception:
            traceback.print_exc()
            sys.modules.pop(mod_name, None)
            return None

    def _import_model(self, plugin_name, path, name):
        """实现 api.import_model：从插件解压目录加载子模块（path 不带扩展名）。"""
        root = getattr(self, "_runtime_by_plugin", {}).get(plugin_name)
        if not root:
            print(f"[EditorPluginHost] import_model 未找到插件运行时 {plugin_name}")
            return None
        rel = str(path).replace("\\", "/")
        # path 可能带 .py（import_model 约定不带），统一去掉
        if rel.endswith(".py"):
            rel = rel[:-3]
        self._model_seq += 1
        mod_name = f"editor_plugin_model_{plugin_name}_{name}_{self._model_seq}".replace("/", "_")
        base = os.path.join(root, rel)
        return self._load_module(os.path.dirname(base) or root,
                                 os.path.basename(base), mod_name)

    # ------------------------------------------------------------------ lifecycle
    def _on_update(self):
        for w in self._wrappers[:]:
            name, inst, valid = w
            if not valid:
                continue
            try:
                inst.on_editor_update()
                self.event_bus.update()
            except Exception as e:
                traceback.print_exc()
                self._disable(name, f"on_editor_update 异常: {e}")

    def _disable(self, plugin_name, reason):
        print(f"[EditorPluginHost] 插件 {plugin_name} 已禁用：{reason}")
        for w in self._wrappers:
            if w[0] == plugin_name:
                w[2] = False
                break
        try:
            inst = self._instances.get(plugin_name)
            if inst is not None:
                inst.on_editor_end()
        except Exception:
            pass

    def get_plugin_instance(self, plugin_name):
        return self._instances.get(plugin_name)

    # ------------------------------------------------------------------ ui helpers
    def _add_menu_action(self, text, callback, tooltip=None):
        if self.plugins_menu is None:
            return None
        act = QAction(str(text), self.main_window)
        if tooltip:
            act.setToolTip(str(tooltip))
        act.triggered.connect(lambda: self._safe_cb(callback))
        self.plugins_menu.addAction(act)
        self._added_actions.append((self.plugins_menu, act))
        return act

    def _safe_cb(self, callback):
        try:
            callback()
        except Exception:
            traceback.print_exc()

    # ------------------------------------------------------------------ teardown
    def shutdown(self):
        self._timer.stop()
        for name, inst, valid in self._wrappers:
            if not valid:
                continue
            try:
                inst.on_editor_end()
            except Exception:
                traceback.print_exc()
            try:
                inst.on_editor_unload()
            except Exception:
                traceback.print_exc()
        self._wrappers.clear()
        self._instances.clear()
        self._modules.clear()
        # 移除插件添加的菜单项
        for menu, act in self._added_actions:
            try:
                menu.removeAction(act)
            except Exception:
                pass
        self._added_actions.clear()
        # 清理运行时目录
        try:
            if os.path.isdir(self._runtime_root):
                shutil.rmtree(self._runtime_root, ignore_errors=True)
        except Exception:
            pass

    def enabled_plugin_names(self):
        return [w[0] for w in self._wrappers if w[2]]
