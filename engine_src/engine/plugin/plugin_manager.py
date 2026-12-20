import os
import re
import zipfile
import json
from engine_src.engine.plugin.plugin_api import PluginAPI
from engine_src.engine.core import log


def parse_version(s):
    """把 "1.2.3" / "v1.2" / "1.2.3-dev" 解析成整数元组；解析不出返回 None（如 "source"）。"""
    if not s:
        return None
    m = re.match(r"\s*v?(\d+(?:\.\d+){0,3})", str(s))
    if not m:
        return None
    return tuple(int(x) for x in m.group(1).split("."))


def version_satisfies(current, requirement):
    """判断引擎版本 current(元组) 是否满足插件要求 requirement(字符串)。

    支持前缀 '>=' '>' '==' '^' '~' 与裸版本（视为最小版本）。requirement 无法解析返回 None（无法判定）。
    """
    if requirement is None:
        return True
    req = str(requirement).strip()
    m = re.match(r"\s*(>=|>|==|\^|~|<=|<)?\s*v?(\d+(?:\.\d+){0,3})", req)
    if not m:
        return None
    op = m.group(1) or ">="
    req_tuple = tuple(int(x) for x in m.group(2).split("."))
    if current is None:
        return None  # 引擎版本未知，无法判定，交由调用方决定策略
    # 对齐长度比较
    n = max(len(current), len(req_tuple))
    a = current + (0,) * (n - len(current))
    b = req_tuple + (0,) * (n - len(req_tuple))
    if op == ">=":
        return a >= b
    if op == ">":
        return a > b
    if op == "==":
        return a == b
    if op == "<=":
        return a <= b
    if op == "<":
        return a < b
    if op in ("^", "~"):  # 主版本/次版本兼容：不低于要求且不越过下一个大版本
        return a >= b and a[0] == b[0]
    return a >= b


def get_engine_version(engine):
    """取当前引擎版本：优先 engine 属性，其次项目 config/game.json 的 engine_version。"""
    v = getattr(engine, "engine_version", None)
    if v:
        return v
    try:
        cfg = os.path.join("config", "game.json")
        if os.path.isfile(cfg):
            with open(cfg, "r", encoding="utf-8") as f:
                return json.load(f).get("engine_version")
    except Exception:
        pass
    return None


class PluginManager:
    def __init__(self, engine):
        self.plugins = []
        self.engine = engine
        self.plugin_api = PluginAPI(self.engine)

    def _safe_extract_zip(self, zf: zipfile.ZipFile, target_dir: str):
        """防zip路径穿越解压"""
        for member in zf.infolist():
            member_path = os.path.normpath(os.path.join(target_dir, member.filename))
            if not member_path.startswith(os.path.normpath(target_dir)):
                raise RuntimeError(f"Zip路径非法逃逸: {member.filename}")
        zf.extractall(target_dir)

    def load_plugin(self, path):
        self.engine.event.emit("plugin_load", {"plugin_path": path})
        runtime_root = "plugins_runtime"
        if not os.path.exists(runtime_root):
            os.mkdir(runtime_root)

        if not path.endswith(".aoi"):
            return

        try:
            with zipfile.ZipFile(path) as zf:
                info_raw = zf.read("info.json")
                info = json.loads(info_raw)
                if info.get("type") != "plugin":
                    log.log(2, f"[PLUGIN] {path} 不是合法插件包")
                    return

                plugin_info_raw = zf.read("plugin_info.json")
                information = json.loads(plugin_info_raw)
                plugin_name = information["name"]

                # 引擎版本兼容校验
                require_version = information.get("require_engine_version", None)
                if require_version is not None:
                    cur_ver_str = get_engine_version(self.engine)
                    cur_tuple = parse_version(cur_ver_str)
                    ok = version_satisfies(cur_tuple, require_version)
                    if ok is False:
                        log.log(2, f"[PLUGIN] 插件{plugin_name} 要求引擎版本 {require_version}，"
                                   f"当前 {cur_ver_str or '未知'}，不兼容，已跳过加载")
                        self.engine.event.emit("plugin_incompatible",
                                              {"name": plugin_name, "require": require_version,
                                               "current": cur_ver_str})
                        return
                    elif ok is None:
                        log.log(1, f"[PLUGIN] 插件{plugin_name} 声明需要引擎版本 {require_version}，"
                                   f"当前引擎版本不可解析({cur_ver_str or '未知'})，宽松放行")

                target_extract = os.path.join(runtime_root, plugin_name)
                self._safe_extract_zip(zf, target_extract)

        except Exception as e:
            log.log(2, f"[PLUGIN] 插件包读取/解压失败 {path}: {e}")
            return

        try:
            mod = self.engine.resource_manager.load_model(
                f"plugins_runtime/{plugin_name}/plugin",
                f"plugin_{plugin_name}"
            )
            plugin_main_inst = mod.Plugin(self.plugin_api, self.engine, plugin_name)
        except Exception as e:
            log.log(2, f"[PLUGIN] 插件主类实例化失败 {plugin_name}: {e}")
            return

        plugin_obj = PluginObject(plugin_main_inst, information, self)
        self.plugins.append(plugin_obj)
        log.log(0, f"[PLUGIN] 插件{plugin_name}加载成功")

    def start(self):
        """逐个启动插件；单个插件失败仅禁用自身，不崩溃整个引擎"""
        for plugin in self.plugins:
            if not plugin.is_valid:
                continue
            try:
                plugin.start()
            except RuntimeError as e:
                log.log(2, f"[PLUGIN] 插件启动失败，已禁用：{e}")
                plugin.is_valid = False
            except Exception as e:
                log.log(2, f"[PLUGIN] 插件发生致命启动异常，禁用：{e}")
                plugin.is_valid = False

    def update(self):
        for plugin in self.plugins[:]:
            if not plugin.is_valid:
                continue
            name = plugin.plugin_info['name']
            try:
                plugin.update()
            except Exception as e:
                log.log(2, f"[PLUGIN] 插件{name}更新时出错: {e}")
                try:
                    plugin.plugin.on_game_end()
                except Exception:
                    pass
                if plugin in self.plugins:
                    self.plugins.remove(plugin)
                log.log(0, f"[PLUGIN] 插件{name}已因异常卸载")

    def end(self):
        """每个插件单独捕获异常，保证全部插件执行结束回调"""
        for plugin in self.plugins[:]:
            try:
                plugin.end()
            except Exception as e:
                log.log(2, f"[PLUGIN] 插件end回调异常 {plugin.plugin_info.get('name','?')}: {e}")
        self.plugins.clear()


class PluginObject:
    def __init__(self, plugin_object, plugin_info, plugin_manager):
        self.plugin = plugin_object
        self.plugin_info = plugin_info
        self.plugin_manager = plugin_manager
        self.is_valid = True

        try:
            self.plugin.on_game_load()
        except Exception as e:
            log.log(2, f"[PLUGIN] 插件on_game_load执行失败: {e}")
            self.is_valid = False

    def start(self):
        need_deps = self.plugin_info.get("rely_ons", []).copy()
        installed_names = [p.plugin_info["name"] for p in self.plugin_manager.plugins if p.is_valid]
        missing = [dep for dep in need_deps if dep not in installed_names]
        if missing:
            raise RuntimeError(f"缺失依赖插件: {missing}")
        self.plugin.on_game_start()

    def update(self):
        self.plugin.on_game_update()

    def end(self):
        self.plugin.on_game_end()

    def on_unload(self):
        self.plugin.on_game_unload()