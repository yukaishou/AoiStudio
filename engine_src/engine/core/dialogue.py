"""
Dialogue 对话层

本次修改（相对旧版）：
1. get_save_data / load_save_data 接入 cfg_decoder 状态
   → 修 P0：旧版存档只存节点索引，挂起中 pending_lines 丢失（静默丢命令）
2. _on_option_selected 加索引越界保护
3. load_save_data 恢复顺序：先恢复 cfg_decoder，再 load_dialogue；挂起中不刷新 UI
4. 保留原有全部行为；script before/after 拆分是设计决策，未擅自改，
   仅在 _run_node_script 注释中标 TODO（等 JSON 格式定了再改）
"""

import pygame
import json
import operator
import re
import os
import sys
from engine_src.engine.core import log
from cfg_compiler.cfg_decompiler import decompile_cfgc_to_cfg
from engine_src.engine.core import sty_paser


def parse_and_eval(condition_str, context):
    """
    简单数值条件解析，支持 >= <= == != > <
    example: "千绘>=5"  context传入好感字典
    """
    parts = re.split(r'(>=|<=|==|!=|>|<)', condition_str)
    parts = [p.strip() for p in parts if p.strip()]
    if len(parts) != 3:
        raise ValueError(f"条件表达式格式错误: {condition_str}")

    var, op_str, val_str = parts

    # 左侧一定是上下文中的变量
    if var not in context:
        raise ValueError(f"条件变量不存在：{var}")

    # 右侧支持数字 OR 另一个上下文变量
    if val_str in context:
        val = context[val_str]
    else:
        try:
            if "." in val_str:
                val = float(val_str)
            else:
                val = int(val_str)
        except ValueError:
            raise ValueError(f"条件右侧不是有效数字或变量: {val_str}")

    ops = {
        '>=': operator.ge, '<=': operator.le,
        '==': operator.eq, '!=': operator.ne,
        '>': operator.gt, '<': operator.lt
    }
    real_val = context.get(var, 0)
    return ops[op_str](real_val, val)


class Dialogue:
    def __init__(self, engine):
        self.engine = engine
        self.dialogue = {}
        self.current_dialogue_index = 0
        self.is_choice_active = False
        self.auto_mode = False
        self.this_dialogue_is_finished = False
        self.dialogue_file_path = None
        self.history_text = []
        self.flags = set()
        self.characters_affection = {}
        self._active_options = []
        self._current_voice_sound = None  # 持有音频对象防止GC销毁
        # 记录已执行过script的节点索引，避免重复执行
        self.executed_script_indices = set()

        # 加载角色配置，增加异常捕获
        try:
            characters_config = self.engine.global_value.get("characters_config", {"characters": []})
            for i in characters_config["characters"]:
                self.characters_affection[i["name"]] = 0
        except Exception as e:
            log.log(2, f"加载角色配置失败 config/characters.json : {e}")

    def _norm_empty(self, val: str) -> str:
        """统一空值处理："" 和 "None" 归一为 "None"""
        if not isinstance(val, str):
            return "None"
        val = val.strip()
        return "None" if val in ("", "None") else val

    def _load_cfg_script(self, script_path: str) -> str:
        """加载 CFG 脚本，自动处理 .cfg_c 格式的转换"""
        script_content = self.engine.resource_manager.load_text_file(script_path)

        if script_content is None and not script_path.endswith('_c'):
            script_path_with_c = script_path + "_c"
            script_content = self.engine.resource_manager.load_text_file(script_path_with_c)
            if script_content is not None:
                script_path = script_path_with_c

        if script_content is None:
            log.log(2, f"无法加载CFG脚本: {script_path}")
            return ""

        if script_path.endswith('.cfg_c') or (script_content.strip() and script_content.strip().startswith('[')):
            if decompile_cfgc_to_cfg is None:
                log.log(2, f"反编译器未加载，无法处理 .cfg_c 文件: {script_path}")
                return ""

            import tempfile
            temp_dir = tempfile.gettempdir()
            temp_cfg_c = os.path.join(temp_dir, 'aoi_temp_runtime.cfg_c')
            temp_cfg = os.path.join(temp_dir, 'aoi_temp_runtime.cfg')

            try:
                with open(temp_cfg_c, "w", encoding="utf-8") as f:
                    f.write(script_content)
                decompile_cfgc_to_cfg(temp_cfg_c, temp_cfg)
                with open(temp_cfg, "r", encoding="utf-8") as f:
                    cfg_text = f.read()
                if os.path.exists(temp_cfg_c):
                    os.remove(temp_cfg_c)
                if os.path.exists(temp_cfg):
                    os.remove(temp_cfg)
                return cfg_text
            except Exception as e:
                log.log(2, f"反编译 .cfg_c 文件失败 {script_path}: {e}")
                if os.path.exists(temp_cfg_c):
                    os.remove(temp_cfg_c)
                if os.path.exists(temp_cfg):
                    os.remove(temp_cfg)
                return ""
        else:
            return script_content

    def load_dialogue(self, file_path, data=None):
        """
        加载剧本。
        :param file_path: 剧本相对路径（res/ 之下）
        :param data: 传入 dict 时直接使用这份内存数据（编辑器实时预览推送），不再读盘
        """
        self.engine.event.emit("dialogue_load", {"dialogue_file_path": file_path})
        self.this_dialogue_is_finished = False
        self.current_dialogue_index = 0
        self.executed_script_indices.clear()
        if data is not None:
            self.dialogue = data
        else:
            try:
                if str(file_path).endswith(".sty"):
                    self.dialogue = sty_paser.compile_to_json(sty_paser.parse(self.engine.resource_manager.load_text_file(file_path)))
                else:
                    self.dialogue = self.engine.resource_manager.load_json_file(file_path)
            except Exception as e:
                log.log(2, f"对话文件加载失败 {file_path}: {e}")
                self.dialogue = None
            if not isinstance(self.dialogue, dict):
                log.log(2, f"对话文件内容无效 {file_path}")
                self.dialogue = {"dialogs": []}
        self.dialogue_file_path = file_path
        return self.dialogue

    def _on_option_selected(self, opt_index: int):
        """统一选项回调入口"""
        self.engine.event.emit("dialogue_option_selected", {"opt_index": opt_index})
        self.is_choice_active = False
        self.engine.dialog_choice.set_active(False)

        # 【修改】索引越界保护：避免 _active_options 被重建/清空时 IndexError 打断对话流
        if not (0 <= opt_index < len(self._active_options)):
            log.log(2, f"选项索引越界: {opt_index}, 总数={len(self._active_options)}")
            return

        opt_data = self._active_options[opt_index]
        opt_script = self._norm_empty(opt_data["script"])

        if opt_script != "None":
            if opt_script.startswith("file:"):
                cfg_text = self._load_cfg_script(opt_script[5:])
                self.engine.cfg_decoder.execute(cfg_text)
            elif opt_script.startswith("cmd:"):
                self.engine.cfg_decoder.execute(opt_script[4:])

        path_raw = opt_data["next_dialog"]
        if path_raw.startswith("file:"):
            target_path = path_raw[5:]
        elif path_raw.startswith("id:"):
            target_id = path_raw[3:]
            if target_id not in self.engine.id_index_map:
                log.log(2, f"对话ID不存在: {target_id}")
                return
            target_path = self.engine.id_index_map[target_id]
        else:
            return
        # 预览时跳回正在预览的剧本，用编辑器推进来的内存数据，避免被磁盘旧内容覆盖
        preview = getattr(self.engine, "preview", None)
        preview_data = preview.match_preview_source(target_path) if preview else None
        self.load_dialogue(target_path, data=preview_data)
        self.start_dialogue()

    def start_dialogue(self, not_choice=False):
        self.engine.event.emit("dialogue_start", {
            "dialogue_index": self.current_dialogue_index,
            "not_choice": not_choice
        })
        self.auto_mode = not not_choice

        if len(self.dialogue.get("dialogs", [])) == 0:
            return
        # CFG等待时直接停止推进对话
        if self.engine.cfg_decoder.is_waiting:
            return

        if self.is_choice_active:
            if not_choice:
                self.engine.dialog_choice.set_active(False)
                self.engine.dialog_backlog.history = self.history_text
            else:
                return

        dialog_list = self.dialogue.get("dialogs", [])
        if self.current_dialogue_index >= len(dialog_list):
            self.this_dialogue_is_finished = True
            log.log(0, "Dialogue is finished")
            return

        log.log(0, f"Now Dialogue index : {self.current_dialogue_index}")
        self.show_node(self.current_dialogue_index)

    def show_node(self, index: int, execute_script: bool = True, play_voice: bool = True,
                  record_history: bool = True, advance: bool = True) -> bool:
        """
        把第 index 个节点直接铺到对话框上（预览/回看单句用）。
        与 start_dialogue 的区别：脚本、语音、历史、指针推进都可单独开关。
        :return: True 表示本节点已显示；False 表示被 CFG 等待拦住
        """
        dialog_list = self.dialogue.get("dialogs", [])
        if len(dialog_list) == 0:
            return False
        index = max(0, min(int(index), len(dialog_list) - 1))
        self.current_dialogue_index = index
        current_node = dialog_list[index]

        # 先执行script，如果进入等待则不显示文本，避免重复
        # TODO(设计决策)：目前 script 是「显示前执行」语义。如果 wait_event 要表达
        #   「台词已显示、后台等战斗结束」，需要拆 script_before / script_after 两个键。
        #   这是 JSON 格式变更，需先改编辑器，此处不改默认行为。
        if execute_script and not self._run_node_script(current_node):
            return False

        if record_history:
            self._record_history(current_node)

        self.engine.dialog_table.load_text(current_node.get("text", ""))
        self.engine.dialog_table.set_speaker(current_node.get("speaker", ""))
        self._apply_voice(current_node, play_voice)
        has_options = self._apply_options(current_node)

        if advance and not has_options:
            self.current_dialogue_index = min(index + 1, len(dialog_list))
        return True

    def _run_node_script(self, current_node) -> bool:
        """执行节点上的 CFG 脚本；返回 False 代表脚本进入等待，本次不显示文本。

        目前是「显示前执行」（before）语义。
        """
        node_script = self._norm_empty(current_node.get("script", "None"))
        if node_script == "None" or self.current_dialogue_index in self.executed_script_indices:
            return True
        if node_script.startswith("file:"):
            cfg_text = self._load_cfg_script(node_script[5:])
            self.engine.cfg_decoder.execute(cfg_text)
        elif node_script.startswith("cmd:"):
            self.engine.cfg_decoder.execute(node_script[4:])
        self.executed_script_indices.add(self.current_dialogue_index)
        # CFG执行后进入等待，直接返回，不显示文本
        return not self.engine.cfg_decoder.is_waiting

    def _record_history(self, current_node):
        """把本句写入回溯历史（最多50条）"""
        if len(self.engine.scene.bgm) > 0:
            now_bgm = f"file:{self.engine.scene.bgm[-1].path}"
        else:
            now_bgm = "None"

        if len(self.history_text) >= 50:
            self.history_text.pop(0)

        log_item = {
            "text": current_node.get("text", ""),
            "speaker": current_node.get("speaker", ""),
            "dialogue_file_path": self.dialogue_file_path,
            "bgm": now_bgm,
            "index": self.current_dialogue_index
        }
        self.history_text.append(log_item)
        self.engine.dialog_backlog.add_log(self.history_text[-1])

    def _apply_voice(self, current_node, play_voice: bool = True):
        """播放本句语音；play_voice=False 时只清引用不发声"""
        voice_str = self._norm_empty(current_node.get("voice", "None"))
        self._current_voice_sound = None
        if not play_voice or voice_str == "None" or not voice_str.startswith("file:"):
            return
        voice_path = voice_str[5:]
        voice = self.engine.resource_manager.load_sound(voice_path)
        if voice is None:
            log.log(2, f"语音加载失败: {voice_path}")
            return
        voice.set_volume(min(1.5, 1.0))
        voice.play()
        self._current_voice_sound = voice

    def _apply_options(self, current_node) -> bool:
        """根据本节点 options 重建选项面板，返回该节点是否存在选项"""
        option_list = current_node.get("options", [])
        self.engine.dialog_choice.clear_options()
        if len(option_list) == 0:
            self.is_choice_active = False
            return False

        self.is_choice_active = True
        self._active_options = option_list

        for idx, opt in enumerate(option_list):
            show_option = True
            cond_raw = self._norm_empty(opt.get("condition", "None"))
            if cond_raw != "None":
                if cond_raw.startswith("have_flags:"):
                    flag_str = cond_raw[11:]
                    flags_req = [x.strip() for x in flag_str.split() if x.strip()]
                    if not all(f in self.flags for f in flags_req):
                        show_option = False
                elif cond_raw.startswith("affection:"):
                    expr = cond_raw[11:]
                    try:
                        if not parse_and_eval(expr, self.characters_affection):
                            show_option = False
                    except Exception as e:
                        log.log(2, f"选项条件解析失败 {expr} : {e}")
                        show_option = False
                else:
                    log.log(1, f"未知condition {cond_raw}")
                    show_option = False

            if not show_option:
                continue

            callback = lambda i=idx: self._on_option_selected(i)
            self.engine.dialog_choice.add_option(opt["text"], callback)
        return True

    def stop_voice(self):
        """停掉当前语音（预览刷新、切句、退出预览时用）"""
        voice = getattr(self, "_current_voice_sound", None)
        if voice is not None:
            try:
                voice.stop()
            except Exception:
                pass
        self._current_voice_sound = None

    def get_node(self, index=None) -> dict:
        """取指定（默认当前）对话节点数据，越界返回空字典"""
        dialog_list = self.dialogue.get("dialogs", []) if isinstance(self.dialogue, dict) else []
        if not dialog_list:
            return {}
        if index is None:
            index = self.current_dialogue_index
        if 0 <= index < len(dialog_list):
            return dialog_list[index]
        return {}

    def get_node_count(self) -> int:
        dialog_list = self.dialogue.get("dialogs", []) if isinstance(self.dialogue, dict) else []
        return len(dialog_list)

    def on_text_complete(self):
        """文本结束回调"""
        self.engine.event.emit("dialogue_text_complete", {
            "dialogue_index": self.current_dialogue_index
        })
        if self.is_choice_active:
            self.engine.dialog_choice.set_active(True)

    def on_next(self):
        self.engine.event.emit("dialogue_next", {
            "dialogue_index": self.current_dialogue_index
        })
        self.start_dialogue()

    def set_affection(self, name, value):
        """设置角色好感，覆盖原有值"""
        self.engine.event.emit("dialogue_set_affection", {"name": name, "value": value})
        self.characters_affection[name] = value

    def add_affection(self, name, value):
        """增加好感，不存在该角色则初始为0再加"""
        self.engine.event.emit("dialogue_add_affection", {"name": name, "value": value})
        self.characters_affection[name] = self.characters_affection.get(name, 0) + value

    def reduce_affection(self, name, value):
        """减少好感，不存在角色自动初始0再减"""
        self.engine.event.emit("dialogue_reduce_affection", {"name": name, "value": value})
        self.characters_affection[name] = self.characters_affection.get(name, 0) - value

    def add_flag(self, name):
        """添加flag标记"""
        self.engine.event.emit("dialogue_add_flag", {"name": name})
        self.flags.add(name)

    def remove_flag(self, name):
        """移除flag标记"""
        if name in self.flags:
            self.flags.remove(name)

    def has_flag(self, name) -> bool:
        """判断是否拥有flag"""
        return name in self.flags

    def get_affection(self, name, default=0):
        """获取角色好感"""
        return self.characters_affection.get(name, default)

    # ------------------------------------------------------------------ #
    # 存档 / 读档（修改：接入 cfg_decoder 状态）
    # ------------------------------------------------------------------ #
    def get_save_data(self):
        """导出存档数据，供存档系统调用。

        【修改】新增 cfg_decoder 字段：
        旧版只存 executed_script_indices，读档后挂起中 pending_lines 里的
        剩余指令会丢失 → 静默丢逻辑（如 add_flag B 永远不执行）。
        """
        return {
            "flags": list(self.flags),
            "characters_affection": self.characters_affection.copy(),
            "dialogue_file_path": self.dialogue_file_path,
            "current_dialogue_index": self.current_dialogue_index,
            "this_dialogue_is_finished": self.this_dialogue_is_finished,
            "history_text": self.history_text.copy(),
            "executed_script_indices": list(self.executed_script_indices),
            # 【新增】执行器状态，必须一起存
            "cfg_decoder": self.engine.cfg_decoder.get_save_data(),
        }

    def load_save_data(self, save_data):
        """读档恢复对话状态"""
        self.flags = set(save_data.get("flags", []))
        self.characters_affection = save_data.get("characters_affection", {})
        self.dialogue_file_path = save_data.get("dialogue_file_path")
        self.current_dialogue_index = save_data.get("current_dialogue_index", 0)
        self.this_dialogue_is_finished = save_data.get("this_dialogue_is_finished", False)
        self.history_text = save_data.get("history_text", [])
        self.executed_script_indices = set(save_data.get("executed_script_indices", []))
        self.engine.dialog_backlog.history = self.history_text.copy()

        # 【新增】恢复执行器状态。
        # 顺序：先恢复 cfg_decoder，再 load_dialogue——load_dialogue 会 emit
        # "dialogue_load" 事件，监听方可能需要看到恢复后的等待状态。
        cfg_data = save_data.get("cfg_decoder")
        if cfg_data:
            self.engine.cfg_decoder.load_save_data(cfg_data)

        if self.dialogue_file_path:
            self.load_dialogue(self.dialogue_file_path)
            # 【修改】如果读档后执行器仍处于挂起，不要刷新 UI 覆盖等待中的文本。
            # 让 update_wait / notify_event 的恢复逻辑自己处理显示。
            if not self.engine.cfg_decoder.is_waiting:
                dialog_list = self.dialogue.get("dialogs", [])
                if 0 <= self.current_dialogue_index < len(dialog_list):
                    node = dialog_list[self.current_dialogue_index]
                    self.engine.dialog_table.load_text(node.get("text", ""))
                    self.engine.dialog_table.set_speaker(node.get("speaker", ""))