import ctypes
import os
import shutil
import sys
from datetime import datetime

import pygame
from engine_src.engine.core import engine
from engine_src.engine import splash_screen
from common import AoiStudioCrasher
from common import check_game_file_full
from tkinter import messagebox
import json
import traceback
import platform


def parse_preview_args(argv):
    """
    解析剧本预览启动参数，没带 --preview 时返回 None。

        python engine_src/main.py --preview dialogs/chapter01.json [--preview-index 3]
        python engine_src/main.py --preview id:example1 --preview-no-script

    --preview <路径|id:xxx>  要预览的剧本（res/ 下的相对路径，或用 id: 走 dialog_index）
    --preview-index N        直接从第 N 句开始（0 基）
    --preview-no-script      不执行节点 script（CFG 演出），只看文本
    --preview-quiet          不播语音
    --preview-keep-scene     进预览时不清空背景/立绘/BGM
    --preview-keep-vars      进预览时不重置好感度与 flag
    """
    if "--preview" not in argv and "--preview-id" not in argv:
        return None

    def _value(name, default=None):
        if name in argv:
            i = argv.index(name)
            if i + 1 < len(argv):
                return argv[i + 1]
        return default

    target = _value("--preview") or _value("--preview-id")
    if not target:
        print("[PREVIEW] --preview 需要跟一个剧本路径或 id")
        return None

    try:
        start_index = int(_value("--preview-index", "0"))
    except ValueError:
        start_index = 0

    options = {
        "execute_script": "--preview-no-script" not in argv,
        "play_voice": "--preview-quiet" not in argv,
        "reset_scene_on_enter": "--preview-keep-scene" not in argv,
        "keep_variables": "--preview-keep-vars" in argv,
    }
    return {"target": target, "index": start_index, "options": options}


def launch_game():  # 这里是游戏启动的入口函数,负责初始化游戏环境、启动游戏、处理异常并安全退出。
    game = None
    preview_args = parse_preview_args(sys.argv[1:])
    if os.name == 'nt':  # Windows DPI感知
        from ctypes import windll
        windll.user32.SetProcessDPIAware()
        try:
            windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    # 仅Windows执行
    if sys.platform == "win32":
        # 设置独立AppUserModelID，让Windows把这个进程当成独立应用，不再归到pygame通用组
        buf = ctypes.create_unicode_buffer("aoistudio.runtime.game")
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(buf)

    pygame.init()
    if not check_game_file_full.check_game_file_full(os.getcwd()) == check_game_file_full.NOT_MISS:
        messagebox.showwarning("关键文件缺失")
    try:
        game_config = json.load(open("config/game.json", "r", encoding="utf-8"))
        game_window_size = (game_config["game_size"][0], game_config["game_size"][1])
        # 预览模式不开启动画面，让调试服务尽快就绪（编辑器可能随时推命令）
        if game_config["splash_screen"] and not preview_args:
            splash_screen.main(game_window_size, game_config["name"],
                               game_config["show_studio_logo"],
                               game_config["show_made_with_engine"])
        game = engine.Engine(game_config["name"], game_window_size)
        if preview_args:
            _start_runtime_preview(game, game_config["name"], preview_args)
        game.run()
        if os.path.exists("plugins_runtime"):
            shutil.rmtree("plugins_runtime")
        game.debug_server.stop()
    except Exception as e:
        # 安全退出引擎，game可能未实例化
        if game is not None:
            try:
                game.debug_server.stop()
                game.quit()
            except Exception:
                pass
        # 确保pygame关闭
        try:
            pygame.quit()
        except Exception:
            pass

        crash_text = f"""AoiStudio Fatal Crash Report
    ========================================
    Crash Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}
    OS: {platform.system()} {platform.release()}
    Python Version: {platform.python_version()}
    Pygame Version: {pygame.__version__}
    Engine Version: {json.load(open("config/game.json", "r", encoding="utf-8"))["engine_version"]}
    ========================================

    Exception Traceback:
    {traceback.format_exc()}
    """
        # 注释掉messagebox，避免双重弹窗干扰；也可以保留，按需选择
        # messagebox.showerror("AoiStudio Error", str(e) + "\n Click OK to exit")
        AoiStudioCrasher.main(crash_text)

    finally:
        # 兜底释放pygame资源
        try:
            pygame.quit()
        except Exception:
            pass
    if os.path.exists("plugins_runtime"):
        shutil.rmtree("plugins_runtime")

def _start_runtime_preview(game, game_name, preview_args):
    """播放器 --preview 入口：直接在运行时里进入预览状态并显示指定节点"""
    target = str(preview_args["target"]).strip()
    if target.startswith("id:"):
        dialog_id = target[3:]
        source_path = game.id_index_map.get(dialog_id)
        if not source_path:
            print(f"[PREVIEW] 剧本ID不存在: {dialog_id}")
            return
    else:
        source_path = target
    result = game.preview.enter(
        source_path=source_path,
        index=preview_args.get("index", 0),
        options=preview_args.get("options"),
    )
    if result.get("status") != "ok":
        print(f"[PREVIEW] 进入预览失败: {result.get('msg')}")
        return
    try:
        pygame.display.set_caption(f"{game_name} [PREVIEW]")
    except Exception:
        pass


if __name__ == "__main__":
    launch_game()

