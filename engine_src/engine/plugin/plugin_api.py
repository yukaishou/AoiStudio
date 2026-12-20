"""
插件 API

本次修改（相对旧版）：
1. register_cfg_command 改调 decoder.register_command（修 AttributeError 真 bug）
2. 所有注册类方法记录来源（_registrations），提供 unregister_all() 供插件卸载时统一清理
3. 新增 PLUGIN_API_VERSION 常量，供插件做兼容检查
4. 新增 subscribe_event_once（一次性订阅），wait_event 场景更干净
5. 新增 is_dialogue_suspended（玩法层判断叙事是否在等它）
6. 新增 get_affection / has_flag 显式方法（affection/flags 不在 global_value，
   避免插件误以为 get_variable 能读到）
7. call() 的 print 统一改成 log；插件内部错误日志级别从 warn(2) 提到 error(3)
8. emit_event / post_event 注释里标明「跨层默认 post」的纪律
"""

import os

from engine_src.engine.core import log


# 插件 API 版本。插件可据此做兼容检查；不兼容时拒绝加载。
# 每次破坏性改动 +1。当前为初始版本。
PLUGIN_API_VERSION = 1


class PluginAPI:
    """
    插件 API
    """

    # 类常量，方便插件通过 PluginAPI.PLUGIN_API_VERSION 读取
    API_VERSION = PLUGIN_API_VERSION

    def __init__(self, engine):
        self.engine = engine
        self.resource_manager = engine.resource_manager
        self.dialogue_manager = engine.dialog
        self.ugc_ui_manager = engine.ugc_ui_manager
        self.dialog_choice_table = engine.dialog_choice
        self.dialog_table = engine.dialog_table
        self.dialog_backlog = engine.dialog_backlog

        # 【新增】记录本 API 实例注册的所有东西，供插件卸载时统一回滚
        self._registrations = {
            "events": [],          # [(event_name, callback)]
            "once_events": [],     # [(event_name, wrapper)]  wrapper 是内部包装，用于 unsubscribe
            "cfg_commands": [],    # [name]
            "components": [],      # [name]
        }

    # ------------------------------------------------------------------ #
    # 模块导入
    # ------------------------------------------------------------------ #
    def import_model(self, plugin_name, path, name):
        """
        导入模型
        :param path: 模型路径
        :return: 模型
        """
        path = f"plugins_runtime/{plugin_name}/{path}".replace(".py", "")
        return self.resource_manager.load_model(path, name)

    def call(self, plugin_name, function_name, *args, **kwargs):
        """调用其他插件的函数"""
        log.log(0, f"[PluginAPI] Call {plugin_name} function {function_name}")
        try:
            for wrapper in self.engine.plugin_manager.plugins:
                if wrapper.plugin_info["name"] == plugin_name:
                    plugin = wrapper.plugin
                    if not hasattr(plugin, function_name):
                        log.log(2, f"[PluginAPI] 插件 '{plugin_name}' 没有函数 '{function_name}'")
                        return None
                    func = getattr(plugin, function_name)
                    try:
                        return func(*args, **kwargs)
                    except Exception as e:
                        log.log(3, f"[PluginAPI] 被调用插件内部异常 {plugin_name}.{function_name}: {e}")
                        return None
            log.log(2, f"[PluginAPI] 未找到插件 '{plugin_name}'")
            return None
        except Exception as e:
            log.log(3, f"[PluginAPI] 调用错误: {plugin_name}.{function_name} - {e}")
            return None

    # ------------------------------------------------------------------ #
    # CFG 命令注册
    # ------------------------------------------------------------------ #
    def register_cfg_command(self, command_name, command_func):
        """注册 CFG 命令。

        修 P0：旧版调 self.engine.cfg_decoder.register_command，
        但 CFGDecoder 只有 register，会 AttributeError。
        现在 decoder 同时提供 register / register_command，优先用新名。
        """
        try:
            decoder = self.engine.cfg_decoder
            if hasattr(decoder, "register_command"):
                decoder.register_command(command_name, command_func)
            else:
                decoder.register(command_name, command_func)
            self._registrations["cfg_commands"].append(command_name.lower())
            return True
        except Exception as e:
            log.log(3, f"[PluginAPI] register_cfg_command 失败 {command_name}: {e}")
            return False

    # ------------------------------------------------------------------ #
    # 事件
    # ------------------------------------------------------------------ #
    def subscribe_event(self, event_name, callback):
        """订阅引擎事件总线（带防护）。"""
        try:
            self.engine.event.subscribe(event_name, callback)
            self._registrations["events"].append((event_name, callback))
            return True
        except Exception as e:
            log.log(2, f"[PLUGIN API] subscribe_event 失败 {event_name}: {e}")
            return False

    def subscribe_event_once(self, event_name, callback):
        """【新增】一次性订阅：回调触发后自动取消订阅。

        语义最接近 wait_event 需要的「等下一个事件」，插件用这个比手写 flag 干净。
        """
        def _wrapper(data=None):
            try:
                self.engine.event.unsubscribe(event_name, _wrapper)
            except Exception:
                pass
            try:
                # 兼容 EventBus 是否传 data：这里统一按 0/1 参数自适应
                callback(data)
            except TypeError:
                callback()

        try:
            self.engine.event.subscribe(event_name, _wrapper)
            self._registrations["once_events"].append((event_name, _wrapper))
            return True
        except Exception as e:
            log.log(2, f"[PLUGIN API] subscribe_event_once 失败 {event_name}: {e}")
            return False

    def unsubscribe_event(self, event_name, callback):
        try:
            self.engine.event.unsubscribe(event_name, callback)
            # 从记录里移除（可能不存在，忽略）
            try:
                self._registrations["events"].remove((event_name, callback))
            except ValueError:
                pass
            return True
        except Exception as e:
            log.log(2, f"[PLUGIN API] unsubscribe_event 失败 {event_name}: {e}")
            return False

    def emit_event(self, event_name, data=None):
        """同步触发一个事件。

        ⚠️ 跨层事件（玩法→叙事）建议改用 post_event：
        同步 emit 会在玩法层调用栈里重入叙事层的执行器，
        后续 DSL 可能修改/销毁正在 tick 的 GameObject。
        emit 只用于同层、确定安全的场景（如纯 UI 刷新）。
        """
        try:
            self.engine.event.emit(event_name, data)
            return True
        except Exception as e:
            log.log(2, f"[PLUGIN API] emit_event 失败 {event_name}: {e}")
            return False

    def post_event(self, event_name, data=None):
        """投递事件到下一帧处理。

        跨层事件（玩法→叙事）默认走这个，天然错开当前 tick，
        避免在玩法层 update 中重入执行器导致的 use-after-free / 迭代器失效。
        """
        try:
            self.engine.event.post(event_name, data)
            return True
        except Exception as e:
            log.log(2, f"[PLUGIN API] post_event 失败 {event_name}: {e}")
            return False

    # ------------------------------------------------------------------ #
    # 变量 / 存档相关状态
    # ------------------------------------------------------------------ #
    def get_variable(self, key, default=None):
        """读取全局游戏变量（engine.global_value 里的通用变量）。

        注意：角色好感 / flags 不在 global_value 里，
        它们分别由 get_affection / has_flag 读取（见下方显式方法）。
        """
        try:
            return self.engine.global_value.get(key, default)
        except Exception as e:
            log.log(2, f"[PLUGIN API] get_variable 失败 {key}: {e}")
            return default

    def set_variable(self, key, value):
        try:
            self.engine.global_value.set(key, value)
            return True
        except Exception as e:
            log.log(2, f"[PLUGIN API] set_variable 失败 {key}: {e}")
            return False

    def get_affection(self, name, default=0):
        """【新增】读取角色好感（在 Dialogue.characters_affection 里，不在 global_value）。"""
        try:
            return self.dialogue_manager.get_affection(name, default)
        except Exception as e:
            log.log(2, f"[PLUGIN API] get_affection 失败 {name}: {e}")
            return default

    def has_flag(self, name):
        """【新增】判断 flag（在 Dialogue.flags 里，不在 global_value）。"""
        try:
            return self.dialogue_manager.has_flag(name)
        except Exception as e:
            log.log(2, f"[PLUGIN API] has_flag 失败 {name}: {e}")
            return False

    # ------------------------------------------------------------------ #
    # 资源
    # ------------------------------------------------------------------ #
    def load_image(self, path):
        """加载一张图片（返回 pygame.Surface 或 None）。"""
        try:
            return self.resource_manager.load_image(path)
        except Exception as e:
            log.log(2, f"[PLUGIN API] load_image 失败 {path}: {e}")
            return None

    def load_sound(self, path):
        try:
            return self.resource_manager.load_sound(path)
        except Exception as e:
            log.log(2, f"[PLUGIN API] load_sound 失败 {path}: {e}")
            return None

    def load_json(self, path):
        try:
            return self.resource_manager.load_json_file(path)
        except Exception as e:
            log.log(2, f"[PLUGIN API] load_json 失败 {path}: {e}")
            return None

    # ------------------------------------------------------------------ #
    # GameObject / Component
    # ------------------------------------------------------------------ #
    def register_game_object_component(self, component_name, component_class):
        """把一个自定义组件类注册到引擎 COMPONENTS_MAP，
        这样 .scene.json / create_component 就能按名字使用它。
        component_class 建议继承 ComponentBase。返回是否成功。"""
        try:
            from engine_src.engine.g_o import g_o_manager
            g_o_manager.COMPONENTS_MAP[component_name] = component_class
            self._registrations["components"].append(component_name)
            log.log(0, f"[PLUGIN API] 已注册组件: {component_name}")
            return True
        except Exception as e:
            log.log(3, f"[PLUGIN API] register_game_object_component 失败 {component_name}: {e}")
            return False

    def unregister_game_object_component(self, component_name):
        try:
            from engine_src.engine.g_o import g_o_manager
            if component_name in g_o_manager.COMPONENTS_MAP:
                del g_o_manager.COMPONENTS_MAP[component_name]
                try:
                    self._registrations["components"].remove(component_name)
                except ValueError:
                    pass
                return True
            return False
        except Exception as e:
            log.log(2, f"[PLUGIN API] unregister_game_object_component 失败 {component_name}: {e}")
            return False

    def create_game_object(self, name, transform=None, parent_name=None):
        """在运行时场景里创建一个 GameObject，返回 GameObjectBase 或 None。"""
        try:
            gom = self.engine.g_o_manager
            parent = gom.get_game_object(parent_name) if parent_name else None
            tf = transform or {"position": [0, 0], "rotation": 0.0, "scale": [1, 1]}
            return gom.create_game_object(name, tf, parent)
        except Exception as e:
            log.log(3, f"[PLUGIN API] create_game_object 失败 {name}: {e}")
            return None

    def add_component(self, game_object, component_name, properties=None):
        """给一个 GameObject 添加已注册的组件（properties 传引用，支持实时预览）。"""
        try:
            return self.engine.g_o_manager.create_component(
                game_object, component_name, properties or {})
        except Exception as e:
            log.log(3, f"[PLUGIN API] add_component 失败 {component_name}: {e}")
            return None

    # ------------------------------------------------------------------ #
    # 对话状态查询（新增）
    # ------------------------------------------------------------------ #
    def is_dialogue_suspended(self):
        """【新增】叙事层当前是否处于挂起（等待时间或等待事件）。

        玩法层用这个决定「要不要 tick」：
        - True：叙事在等玩法，玩法应该推进并最终 emit/post 事件唤醒
        - False：叙事在正常跑，玩法可按自身节奏
        """
        try:
            return bool(self.engine.cfg_decoder.is_waiting)
        except Exception:
            return False

    # ------------------------------------------------------------------ #
    # 日志 / 版本
    # ------------------------------------------------------------------ #
    def log(self, level, message):
        """写引擎日志：level 0=info 1=debug 2=warn 3=error。"""
        try:
            log.log(level, f"[PLUGIN] {message}")
        except Exception:
            pass

    def get_engine_version(self):
        """返回当前引擎版本字符串（开发构建为 'source'）。"""
        try:
            from engine_src.engine.plugin import plugin_manager
            return plugin_manager.get_engine_version(self.engine)
        except Exception:
            return getattr(self.engine, "engine_version", None)

    def get_api_version(self):
        """【新增】返回插件 API 版本，供插件做兼容检查。"""
        return PLUGIN_API_VERSION

    # ------------------------------------------------------------------ #
    # 插件卸载时统一清理（新增）
    # ------------------------------------------------------------------ #
    def unregister_all(self):
        """【新增】回滚本 API 实例注册的所有东西。

        调用方：plugin_manager 在卸载插件时应调用 wrapper.api.unregister_all()。
        ⚠️ 需要你确认 plugin_manager 的卸载流程在哪里，把这一句加进去。
        """
        # 事件
        for event_name, callback in list(self._registrations["events"]):
            try:
                self.engine.event.unsubscribe(event_name, callback)
            except Exception:
                pass
        for event_name, wrapper in list(self._registrations["once_events"]):
            try:
                self.engine.event.unsubscribe(event_name, wrapper)
            except Exception:
                pass

        # CFG 命令
        for name in list(self._registrations["cfg_commands"]):
            try:
                self.engine.cfg_decoder.commands.pop(name, None)
            except Exception:
                pass

        # 组件
        for name in list(self._registrations["components"]):
            self.unregister_game_object_component(name)

        # 清空记录
        self._registrations = {
            "events": [],
            "once_events": [],
            "cfg_commands": [],
            "components": [],
        }