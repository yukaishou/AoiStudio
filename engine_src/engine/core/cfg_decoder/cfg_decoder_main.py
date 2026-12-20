"""
CFG 解码器主类 - 整合所有模块

保持与原 cfg_decoder.CFGDecoder 完全兼容

本次修改（相对旧版）：
1. 新增 wait_event 指令，与 wait 共用挂起出口（is_waiting）
2. 新增 notify_event 事件到达入口，支持「事件先到」缓存（event_flags），防竞态
3. 新增 get_save_data / load_save_data：把执行器状态纳入存档
   → 修 P0：旧版存档只存节点索引，挂起中未执行的指令会静默丢失
4. 新增 _prepend_stmts：修 if/run 内部展开插队尾导致的执行顺序错位
5. 新增 register_command 别名，兼容 PluginAPI.register_cfg_command 的调用
6. reset 清理新增状态
"""

import json
import os
import sys
import pygame
from engine_src.engine.core import log
from .error_handler import CFGErrorHandler
from .variable_manager import VariableManager
from .parser import CFGParser
from .commands import CommandExecutor


class CFGDecoder:
    """
    CFG 解码器 - 重构版本

    完全兼容原 cfg_decoder.CFGDecoder 接口，同时提供新功能：
    - 增强的错误处理
    - 变量系统
    - 改进的解析器
    - 模块化命令执行
    """

    def __init__(self, engine=None):
        if not pygame.get_init():
            pygame.init()

        self.engine = engine

        # 初始化新模块
        self.error_handler = CFGErrorHandler()
        self.variable_manager = VariableManager()
        self.parser = CFGParser(self.error_handler, self.variable_manager)
        self.command_executor = CommandExecutor(engine, self.error_handler, self.variable_manager)

        # 保持与原代码兼容的命令字典
        self.commands = self.command_executor.commands

        # 状态变量（与原代码保持一致）
        self.is_waiting = False
        self.wait_until = 0
        self.pending_lines = []
        self.is_processing = False
        self._current_block_payload = None

        # 【新增】wait_event 相关状态
        self.waiting_event = None   # 当前等待的事件名；None 表示不是在等事件
        self.event_flags = {}       # 已到达但尚未被 wait_event 消费的事件名 -> True

    # ------------------------------------------------------------------ #
    # 命令注册
    # ------------------------------------------------------------------ #
    def register(self, name, func):
        """注册自定义命令（旧接口，保持兼容）"""
        if self.engine is not None:
            self.engine.event.emit("cfg_command_register", {"name": name, "func": func})
        self.commands[name.lower()] = func

    def register_command(self, name, func):
        """注册自定义命令（别名）。
        修 PluginAPI.register_cfg_command 调了不存在的 register_command 的问题。
        两种名字都能用，向后兼容。
        """
        return self.register(name, func)

    # ------------------------------------------------------------------ #
    # 执行入口
    # ------------------------------------------------------------------ #
    def execute(self, line: str):
        """外部入口：解析脚本并追加到执行队列末尾。

        注意：内部展开子块（if/run）请用 _prepend_stmts，不要调本方法。
        本方法的语义是「外部追加脚本」（追加到当前所有待执行之后）。
        """
        if self.engine is not None:
            self.engine.event.emit("cfg_command_execute", {"line": line})

        stmts = self.parser.parse(line)

        log.log(0, f"[CFG-DBG] split stmts count={len(stmts)}")
        for idx, s in enumerate(stmts):
            log.log(0, f"[CFG-DBG] stmt[{idx}] = |{s}|")

        if not stmts:
            return

        self.pending_lines.extend(stmts)
        if not self.is_processing:
            self.is_processing = True
            self._resume()

    def _prepend_stmts(self, stmts):
        """【新增】把内部展开的子块语句插到队首，保证紧接着执行。

        区别：
        - execute() 是外部追加（extend 末尾）
        - 本方法是内部展开（插队首），用于 if / run 展开子块

        修 P0：旧版 __IF_BLOCK__ / run 都调 execute() 追加到队尾，
        导致「if 块后面还有语句」时，if 块内的指令会延迟到最后才执行。
        """
        if stmts:
            self.pending_lines[0:0] = stmts

    def _resume(self):
        """恢复执行：循环消费队列，直到队列空或进入等待。"""
        while self.pending_lines and not self.is_waiting:
            stmt = self.pending_lines.pop(0)
            self.execute_line(stmt)
        self.is_processing = False

    # ------------------------------------------------------------------ #
    # 单行执行
    # ------------------------------------------------------------------ #
    def execute_line(self, line: str):
        """执行单行"""
        # 处理内联 if/else/endif 块
        if line.startswith("__IF_BLOCK__:"):
            content = line[len("__IF_BLOCK__:"):]
            parts = content.split("||", 2)
            if len(parts) < 3:
                self.error_handler.report_error(f"if 块格式错误: {content[:80]}")
                return

            cond_str = parts[0]
            true_block = parts[1]
            false_block = parts[2]

            # 评估条件
            if cond_str:
                cond_args = cond_str.split()
                cond_result, err = self.command_executor._eval_condition(cond_args)
                if err is not None:
                    self.error_handler.report_error(f"[CFG if] {err}")
                    return
            else:
                cond_result = True

            # 【修改】内部展开用 _prepend_stmts，插队首，保证紧接着执行
            if cond_result:
                log.log(0, "[CFG if] 条件成立，执行 if 块")
                if true_block.strip():
                    self._prepend_stmts(self.parser.parse(true_block))
            else:
                log.log(0, "[CFG if] 条件不成立，执行 else 块")
                if false_block.strip():
                    self._prepend_stmts(self.parser.parse(false_block))
            return

        # 移除注释
        if "//" in line:
            line = line.split("//", 1)[0].strip()
        if "#" in line:
            line = line.split("#", 1)[0].strip()

        if not line:
            return

        # 解析 tokens
        tokens = []
        idx = 0
        n = len(line)
        while idx < n:
            while idx < n and line[idx].isspace():
                idx += 1
            if idx >= n:
                break
            if line[idx] == '{':
                block_content, new_idx = CFGParser.extract_brace_block(line, idx)
                block_content = CFGParser.strip_inner_comment(block_content)
                tokens.append(("__BLOCK__", block_content))
                idx = new_idx
            else:
                j = idx
                while j < n and not line[j].isspace() and line[j] != '{':
                    j += 1
                word = line[idx:j]
                tokens.append(("TOKEN", word))
                idx = j

        if not tokens:
            return

        cmd = tokens[0][1].lower()
        args = []
        block_payload = None
        for typ, val in tokens[1:]:
            if typ == "__BLOCK__":
                block_payload = val
            else:
                args.append(val)

        try:
            self._current_block_payload = block_payload

            # 使用新的命令执行器
            if cmd == "wait":
                wait_time = self.command_executor.cmd_wait(args)
                if wait_time is not None:
                    now = pygame.time.get_ticks()
                    self.wait_until = now + int(wait_time * 1000)
                    self.is_waiting = True

            # 【新增】wait_event：与 wait 共用挂起出口，等外部事件到达
            elif cmd == "wait_event":
                if not args:
                    self.error_handler.report_error("wait_event 需要事件名")
                    return
                event_name = args[0].strip()
                if self.event_flags.pop(event_name, False):
                    # 事件已到（玩法层响应太快，事件先到），不挂起，继续下一条
                    log.log(0, f"[CFG wait_event] 事件已缓存，跳过等待: {event_name}")
                else:
                    # 挂起，等 notify_event 唤醒
                    self.waiting_event = event_name
                    self.is_waiting = True
                    log.log(0, f"[CFG wait_event] 挂起等待事件: {event_name}")

            elif cmd == "run":
                script_text = self.command_executor.cmd_run(args)
                if script_text:
                    # 【修改】run 的语义若是「紧接着执行」，用插队首；
                    # 若是「追加到队列后」，改回 self.execute(script_text)
                    self._prepend_stmts(self.parser.parse(script_text))
            else:
                self.command_executor.execute_command(cmd, args)

            self._current_block_payload = None
        except Exception as e:
            self.error_handler.report_error(f"指令执行异常 cmd={cmd}, err={repr(e)}")
            import traceback
            traceback.print_exc()
            self._current_block_payload = None

    # ------------------------------------------------------------------ #
    # 事件到达入口（新增）
    # ------------------------------------------------------------------ #
    def notify_event(self, event_name):
        """【新增】事件到达入口。

        调用方：EventBus 回调，或主循环轮询。
        行为：
        - 若正等待该事件：恢复执行（_resume 会继续消费 pending_lines）
        - 否则：缓存 event_flags，等后续 wait_event 来消费，防「事件先到」竞态

        ⚠️ 重入注意：如果是从玩法层 Component.update 里同步 emit 触发进来的，
        本方法会同步执行后续 DSL，可能修改/销毁正在 tick 的 GameObject。
        建议跨层事件（玩法→叙事）统一走 post_event（下一帧恢复），
        emit_event 只用于同层、确定安全的场景。
        """
        if self.is_waiting and self.waiting_event == event_name:
            log.log(0, f"[CFG wait_event] 收到事件，恢复执行: {event_name}")
            self.is_waiting = False
            self.waiting_event = None
            self._resume()
        else:
            self.event_flags[event_name] = True

    # ------------------------------------------------------------------ #
    # 等待更新（时间等待）
    # ------------------------------------------------------------------ #
    def update_wait(self, now_ms):
        """更新等待状态（只处理时间等待 wait；事件等待由 notify_event 唤醒）"""
        if self.is_waiting and self.waiting_event is None:
            if now_ms >= self.wait_until:
                self.is_waiting = False
                self.wait_until = 0
                self._resume()
                # 等待结束后，如果处于对话模式且当前节点有script已执行，自动推进对话
                # TODO(设计决策)：恢复后无条件推进，wait_event 接入后
                #   「战斗结束该显示当前句结果还是进下一句」需要参数化意图，此处先保留原行为
                if self.engine and hasattr(self.engine, 'dialog') and self.engine.in_dialog_game:
                    self.engine.dialog.start_dialogue(not_choice=False)

    # ------------------------------------------------------------------ #
    # 存档 / 读档（新增，修 P0 静默丢命令）
    # ------------------------------------------------------------------ #
    def get_save_data(self) -> dict:
        """【新增】导出执行器状态，供存档系统调用。

        必须和 Dialogue 的存档一起存，否则挂起中 pending_lines 里的指令会丢失：
        旧版只存 executed_script_indices，读档后该节点被认为「已执行」，
        但剩余指令没了 → 静默丢逻辑（如 add_flag B 永远不执行）。
        """
        return {
            "pending_lines": list(self.pending_lines),
            "is_waiting": self.is_waiting,
            "wait_until": self.wait_until,
            "waiting_event": self.waiting_event,
            "event_flags": dict(self.event_flags),
        }

    def load_save_data(self, save_data: dict):
        """【新增】读档恢复执行器状态，与 get_save_data 对称。"""
        self.pending_lines = list(save_data.get("pending_lines", []))
        self.is_waiting = save_data.get("is_waiting", False)
        self.wait_until = save_data.get("wait_until", 0)
        self.waiting_event = save_data.get("waiting_event")
        self.event_flags = dict(save_data.get("event_flags", {}))
        self.is_processing = False
        self._current_block_payload = None

    # ------------------------------------------------------------------ #
    # 重置
    # ------------------------------------------------------------------ #
    def reset(self):
        """重置解码器"""
        self.pending_lines.clear()
        self.is_waiting = False
        self.wait_until = 0
        self.is_processing = False
        self._current_block_payload = None
        # 【新增】清理事件等待状态
        self.waiting_event = None
        self.event_flags.clear()
        self.error_handler.clear()