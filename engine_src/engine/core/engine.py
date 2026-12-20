import os
import threading
import pygame
import json

from engine_src.engine.resource import resource
from engine_src.engine.core import scene_manager
from engine_src.engine.core import image
from engine_src.engine.ui import dialog_table
from engine_src.engine.ui import dialog_choice
from engine_src.engine.core import dialogue
from engine_src.engine.core import cfg_decoder
import engine_src.engine.core.cfg_decoder
CFGDecoderClass = engine_src.engine.core.cfg_decoder.CFGDecoder
from engine_src.engine.utils import dpi_tool, smooth_tween
from engine_src.engine.core import save_game
from engine_src.engine.ui import dialog_backtext
from engine_src.engine.ugc_ui import ui_manager
from engine_src.engine.ugc_ui import ui_loader
from engine_src.engine.plugin import plugin_manager
from engine_src.engine.core import log
from engine_src.engine.debug import debugger_tcp_serevr
from engine_src.engine.core.event import event_bus
from engine_src.engine.g_o import g_o_manager
from engine_src.engine.core import input
from engine_src.engine.core import preview_runtime
from engine_src.engine.core.screen_transition import ScreenTransition
from engine_src.engine.utils import image_tool

class GlobalValue:
    def __init__(self,properties):
        self.properties = properties

    def get(self,name,default=None):
        return self.properties.get(name,default)

    def set(self,name,value):
        self.properties[name] = value

    def delete(self,name):
        if name in self.properties:
            del self.properties[name]


class Engine:
    def __init__(self, game_title, game_size, headless: bool = False):
        """
        初始化游戏窗口
        :param game_title: 窗口标题
        :param game_size: 逻辑窗口大小 (width, height)
        :param headless: 是否以无窗口（隐藏 video mode）方式运行，供 Qt 嵌入使用
        """
        self.headless = headless
        self._virtual_mouse_pos = (0, 0)
        self._cleaned_up = False                                # ★ cleanup 幂等标志

        if not headless:
            pygame.display.set_caption(game_title)
            pygame.display.set_icon(pygame.image.load("icons/AppIcon.png"))
        # 初始化全局变量类，方便外部调用且可一定程度上解耦
        self.global_value = GlobalValue({})

        # 使用with上下文防止文件句柄泄露
        with open("config/dialog_index.json", "r", encoding="utf-8") as f:
            self.id_index_map = json.load(f)
            self.global_value.properties["id_index_map"] = self.id_index_map
        with open("config/main_menu.json", "r", encoding="utf-8") as f:
            self.main_menu_config = json.load(f)
            self.global_value.properties["main_menu_config"] = self.main_menu_config
        with open("config/characters.json", "r", encoding="utf-8") as f:
            self.characters_config = json.load(f)
            self.global_value.properties["characters_config"] = self.characters_config

        self.global_value.set("dialogue_table_visible",True)

        self.center = [game_size[0] // 2, game_size[1] // 2]
        self.screen_size = self._detect_screen_size()           # ★ 替换 list_modes()[0]
        self.fullscreen_center = [self.screen_size[0] // 2, self.screen_size[1] // 2]
        self.game_name = game_title
        self.game_size = game_size

        if headless:
            # ★ HIDDEN 建立 video mode，但窗口不可见；.convert()/.convert_alpha() 正常工作
            self.screen = pygame.display.set_mode(game_size, pygame.HIDDEN)
        else:
            self.screen = pygame.display.set_mode(
                game_size, pygame.HWSURFACE | pygame.DOUBLEBUF | pygame.SCALED
            )

        if headless:
            # 让所有内部直接调用 pygame.mouse.get_pos() 的模块拿到 Qt 注入的坐标
            pygame.mouse.get_pos = lambda: self._virtual_mouse_pos

        # 游戏状态
        self.running = True
        self.in_dialog_game = False
        self.fps = 60
        self.clock = pygame.time.Clock()
        self.is_full_screen = False
        self.is_looking_backtext = False
        self.save_game_ui_selected_slot = -1
        self.save_game_ui_active = False

        # 黑屏转场相关
        self.transition_active = False
        self.transition_start_time = 0
        self.transition_duration = 0.5
        self.transition_alpha = 0
        self.transition_target_callback = None

        # 工具赋值，方便外部调用
        self.image_tool = image_tool
        self.smooth_tween = smooth_tween

        # 初始化模块
        self.dpi = dpi_tool.DPITool(self.game_size, self.screen_size)  # ★ 用已检测值
        self.save_game_system = save_game.SaveGame(self)
        self.resource_manager = resource.AssetManager(self)
        self.scene = scene_manager.Scene(self)
        self.dialog = dialogue.Dialogue(self)
        self.cfg_decoder = CFGDecoderClass(self)
        self.debug_server = debugger_tcp_serevr.DebugServerMain(self)
        self.event = event_bus.EventBus()
        self.g_o_manager = g_o_manager.GOManager(self)
        self.input = input.InputManager(self.event)

        # 屏幕转场管理器
        self.screen_transition = ScreenTransition(self)

        # 初始化 UI
        self._create_global_ui_root_game_object()
        self.ugc_ui_manager = ui_manager.UIManager(self.game_size, self)
        # 剧本实时预览控制器（编辑器 / --preview 启动 / 调试器 TCP 命令都走这里）
        self.preview = preview_runtime.PreviewRuntime(self)
        self.dialog_table = dialog_table.GalDialogBox(
            self.screen, 40, game_size[1] - 180, game_size[0] - 80, 160, self.dialog
        )
        self.dialog_choice = dialog_choice.GalChoiceUI(self.screen)
        self.dialog_choice.set_panel_pos(game_size[0] * 0.5 - 200, game_size[1] * 0.5 - 100)
        self.dialog_backlog = dialog_backtext.BacklogViewer()
        self.dialog_backlog.set_backlog_panel_center(self.center[0], self.center[1])

        ui_loader_ = ui_loader.UILoader(self.global_ui_root.get_component("GlobalUIRoot"), self)
        self.main_menu_ui = ui_loader_.load_from_file(self.main_menu_config["main_menu_ui_path"][5:])
        self.save_game_ui = ui_loader_.load_from_file(self.main_menu_config["save_game_ui_path"][5:])
        self._save_game_ui_loader = ui_loader_
        self.settings = ui_loader_.load_from_file(self.main_menu_config["settings_ui_path"][5:])

        # ★ 加载失败也要给属性赋 None，避免 tick 里 AttributeError 刷屏
        try:
            self.main_menu_bgm = self.resource_manager.load_sound(self.main_menu_config["bgm"][5:])
        except Exception as e:
            log.log(2, f"[ENGINE] 加载背景音乐失败: {e}")
            self.main_menu_bgm = None

        try:
            self.main_menu_background = image.Image(
                self.resource_manager.load_image(self.main_menu_config["background"][5:]),
                None, [0, 0], [1, 1], "fill", self.center, True
            )
        except Exception as e:
            log.log(2, f"[ENGINE] 加载背景图片失败: {e}")
            self.main_menu_background = None

        self.ugc_ui_manager.set_root(self.main_menu_ui)

        # 插件系统初始化
        self.plugin_manager = plugin_manager.PluginManager(self)

        # 自动初始化 CGViewer
        self._init_cg_viewer()

    # ------------------------------------------------------------------ #
    # 工具方法
    # ------------------------------------------------------------------ #
    def _detect_screen_size(self):
        try:
            modes = pygame.display.list_modes()
            if modes:
                return modes[0]
        except Exception:
            pass
        return (1920, 1080)  # headless fallback

    def set_virtual_mouse_pos(self, x, y):
        self._virtual_mouse_pos = (x, y)

    def stop(self):
        self.running = False

    def _init_cg_viewer(self):
        """初始化全屏 CG 查看器"""
        from engine_src.engine.ugc_ui.cg_viewer import CGViewer

        cg_viewer = CGViewer(
            x=self.game_size[0] // 2,
            y=self.game_size[1] // 2,
            width=self.game_size[0],
            height=self.game_size[1],
            anchor="center",
            engine=self
        )
        self.ugc_ui_manager.add_cg_viewer(cg_viewer)

    # ------------------------------------------------------------------ #
    # 主循环（独立运行） / 单帧（Qt 嵌入）
    # ------------------------------------------------------------------ #
    def run(self):
        """独立运行模式；Qt 端不要调这个，用 setup() + tick()"""
        self.setup()
        while self.tick():
            pass
        self._cleanup()

    def setup(self):
        """一次性初始化。Qt 端在启动定时器前调用一次"""
        self.fps_font = pygame.font.Font("fonts/default.ttf", 24)

        # ★ BGM 判空
        if not self.in_dialog_game and self.main_menu_bgm is not None:
            try:
                self.main_menu_bgm.play(loops=-1)
            except Exception as e:
                log.log(3, f"[ENGINE] BGM播放失败 {e}")

        # 加载插件
        if os.path.exists("plugins"):
            for root, _, files in os.walk("plugins"):
                for file in files:
                    if file.endswith(".aoi"):
                        self.plugin_manager.load_plugin(os.path.join(root, file))
        self.plugin_manager.start()

        # 调试服务线程
        threading.Thread(target=self.debug_server.start, daemon=True).start()

    def tick(self) -> bool:
        """
        执行一帧；返回 True 表示继续，False 表示应退出。
        ★ 不再包含 while 循环，不再调用 _cleanup。
        """
        if not self.running or self._cleaned_up:
            return False

        # ---------- 预览请求：编辑器/调试线程排队的操作统一在主线程执行 ----------
        self.preview.pump()

        # ---------- 事件处理 + 输入注入 ----------
        try:
            self.input.frame_begin()
            for event in pygame.event.get():
                self.input.process_pygame_event(event)
                if event.type == pygame.QUIT:
                    self.running = False
                    continue

                if event.type == pygame.MOUSEBUTTONDOWN:
                    pos = event.pos
                    self.event.emit("mouse_click", {
                        "pos": pos,
                        "pos_for_scene": self._to_scene_pos(pos),
                        "button": event.button,
                    })
                    if self.in_dialog_game and not self.is_looking_backtext and not self.save_game_ui_active:
                        if self.global_value.get("dialogue_table_visible", True):
                            self.dialog_choice.handle_click()
                            if self.dialog_table.rect.collidepoint(pos):
                                has_next = self.dialog_table.handle_click()
                                if has_next:
                                    self.dialog.on_text_complete()
                                    self.dialog.on_next()
                                else:
                                    self.dialog.on_text_complete()

                if event.type == pygame.KEYDOWN:
                    if event.key == pygame.K_F11:
                        self.request_fullscreen()
                    if event.key == pygame.K_s and self.in_dialog_game and not self.preview.active:
                        self.global_ui_root.get_component("GlobalUIRoot").on_open_save_in_game()
                    if event.key == pygame.K_l and self.in_dialog_game and not self.preview.active:
                        self.global_ui_root.get_component("GlobalUIRoot").on_open_load_in_game()
                    if event.key == pygame.K_b and self.in_dialog_game:
                        self.is_looking_backtext = not self.is_looking_backtext
                        self.dialog_backlog.active = self.is_looking_backtext
                    if event.key == pygame.K_F1 and self.in_dialog_game and not self.preview.active:
                        self.global_value.set("dialogue_table_visible", not self.global_value.get("dialogue_table_visible",True))

                if self.is_looking_backtext:
                    self.dialog_backlog.handle_event(event)
                else:
                    self.ugc_ui_manager.handle_event(event)
        except pygame.error as e:
            log.log(2, f"[ENGINE] tick 事件处理 pygame 异常: {e}")
            self.running = False
            return False

        if not self.headless:
            try:
                pygame.display.update()
            except pygame.error:
                pass

        # ---------- 逻辑 + 渲染 ----------
        try:
            # ★ 无窗口（Qt 嵌入）时用 tick(0) 只算 delta；独立运行时按 fps 控帧
            delta_time = self.clock.tick(0 if self.headless else self.fps) / 1000.0
            self.screen.fill((0, 0, 0))

            self.scene.update()
            self.g_o_manager.update(delta_time)

            if not self.in_dialog_game and self.main_menu_background is not None:
                try:
                    self.main_menu_background.draw(self.screen)
                except Exception as e:
                    log.log(3, f"[ENGINE] 主菜单背景绘制异常 {e}")

            self.scene.draw(self.screen)
            self.g_o_manager.render(self.screen)
            self.cfg_decoder.update_wait(pygame.time.get_ticks())

            if not self.is_looking_backtext:
                if self.global_value.get("dialogue_table_visible",True):
                    self.dialog_table.update(delta_time)
                self.dialog_choice.update()
            self.ugc_ui_manager.update(delta_time)

            if self.in_dialog_game:
                if self.global_value.get("dialogue_table_visible",True):
                    self.dialog_table.render()
                self.dialog_choice.render()
                self.ugc_ui_manager.draw(self.screen)
                self.dialog_backlog.draw(self.screen)
            else:
                self.ugc_ui_manager.draw(self.screen)

            self.screen_transition.draw(self.screen)
            self.plugin_manager.update()
            self.screen_transition.update(delta_time)
            self.event.update()

            self.screen.blit(
                self.fps_font.render(f"FPS: {int(self.clock.get_fps())}", True, (200, 200, 0)),
                (10, 10)
            )
        except pygame.error as e:
            log.log(2, f"[ENGINE] tick 渲染 pygame 异常: {e}")
            self.running = False
            return False

        # ★★★ 关键：不再调用 self._cleanup()，只返回状态
        return self.running

    # ------------------------------------------------------------------ #
    # 辅助 / 生命周期
    # ------------------------------------------------------------------ #
    def _to_scene_pos(self, pos):
        cx, cy = self.get_center()
        return [pos[0] - cx, pos[1] - cy]

    def request_fullscreen(self):
        """默认实现（独立运行时用），Qt 端会覆盖它"""
        if not self.headless:
            pygame.display.toggle_fullscreen()
            self.is_full_screen = not self.is_full_screen
            self.event.emit("fullscreen", {"is_full_screen": self.is_full_screen})

    def _create_global_ui_root_game_object(self):
        self.global_ui_root = self.g_o_manager.create_game_object(
            "GlobalUIRoot", {"position": [0, 0], "rotate": 0, "scale": [1, 1]}
        )
        self.g_o_manager.create_component(self.global_ui_root, "GlobalUIRoot", {})

    def _cleanup(self):
        if getattr(self, "_cleaned_up", False):
            return
        self._cleaned_up = True

        log.log(1, "[ENGINE] 执行引擎退出清理")
        try:
            self.plugin_manager.end()
        except Exception as e:
            log.log(2, f"[ENGINE] plugin_manager.end 异常: {e}")
        try:
            self.debug_server.stop()
        except Exception:
            pass
        if pygame.mixer.get_init():
            try:
                pygame.mixer.music.stop()
            except Exception:
                pass
        try:
            pygame.quit()
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    # 游戏流程
    # ------------------------------------------------------------------ #
    def start_dialog_game(self, is_go_from_save_game=False, save_path=""):
        """开始对话游戏，先播放黑屏转场"""

        def on_transition_half_complete():
            self.event.emit("dialog_start_game", {
                "is_go_from_save_game": is_go_from_save_game,
                "save_path": save_path,
            })
            if not is_go_from_save_game:
                try:
                    if self.main_menu_bgm is not None:
                        self.main_menu_bgm.stop()
                except Exception as e:
                    log.log(2, f"[ENGINE]停止主菜单BGM失败 {e}")
                self.in_dialog_game = True
                self.ugc_ui_manager.clear_ui()
                with open("config/dialog.json", "r", encoding="utf-8") as f:
                    first_start_dialog_config = json.load(f)

                if first_start_dialog_config["startFrom"].startswith("file:"):
                    start_from_path = first_start_dialog_config["startFrom"][5:]
                    self.dialog.load_dialogue(start_from_path)
                elif first_start_dialog_config["startFrom"].startswith("id:"):
                    start_from_path = self.id_index_map[first_start_dialog_config["startFrom"][3:]]
                    self.dialog.load_dialogue(start_from_path)

                if first_start_dialog_config["startBG"].startswith("file:"):
                    start_bg = first_start_dialog_config["startBG"][5:]
                    self.scene.add_background(start_bg)
                self.dialog.start_dialogue()
            else:
                self.save_game_system.load_game(save_path)

        self.screen_transition.start_transition(
            "black_fade", 1, half_callback=on_transition_half_complete
        )

    def fullscreen(self):
        """保留原 API，委托给 request_fullscreen"""
        self.request_fullscreen()

    def quit(self):
        self.running = False

    # ------------------------------------------------------------------ #
    # 查询 / 设置
    # ------------------------------------------------------------------ #
    def get_center(self):
        return self.center

    def get_screen_size(self):
        if self.is_full_screen:
            return self.screen_size
        else:
            return self.game_size

    def get_mouse_pos(self):
        return [pygame.mouse.get_pos()[0], pygame.mouse.get_pos()[1]]

    def get_mouse_pos_for_scene(self):
        game_center = self.get_center()
        mouse_pos = self.get_mouse_pos()
        mouse_pos = [mouse_pos[0] - game_center[0], mouse_pos[1] - game_center[1]]
        return mouse_pos

    def set_mouse_visible(self, visible):
        pygame.mouse.set_visible(visible)

    # ------------------------------------------------------------------ #
    # 测试入口
    # ------------------------------------------------------------------ #
    def test_g_o(self):
        if self.g_o_manager is None:
            return
        obj = self.g_o_manager.create_game_object(
            "test_go",
            {"position": [-300, -100], "scale": [1, 1], "rotation": 0},
            None
        )
        self.g_o_manager.create_component(
            obj,
            "SpriteRenderer",
            {"image_path": "characters/chr_2.png", "alpha": 255}
        )
        self.event.subscribe("dialog_start_game", self.delete_test_go)

    def delete_test_go(self, data=None):
        self.g_o_manager.remove_game_object("test_go")

    def test_cg_viewer(self):
        """测试CG查看器功能"""
        from engine_src.engine.ugc_ui.cg_viewer import CGViewer

        cg_viewer = CGViewer(
            x=self.game_size[0] // 2,
            y=self.game_size[1] // 2,
            width=self.game_size[0] - 100,
            height=self.game_size[1] - 200,
            anchor="center",
            engine=self
        )

        cg_viewer.set_cg_list([
            {
                'image_path': 'backgrounds/bg1.png',
                'title': '场景一',
                'description': '这是第一个CG场景的描述'
            },
            {
                'image_path': 'backgrounds/bg2.png',
                'title': '场景二',
                'description': '这是第二个CG场景的描述'
            }
        ])

        cg_viewer.show_cg(cg_index=0)
        self.ugc_ui_manager.add_cg_viewer(cg_viewer)

        from engine_src.engine.ugc_ui.ui_element import UIElement
        root = UIElement(0, 0, self.game_size[0], self.game_size[1], engine=self)
        root.add_child(cg_viewer)
        self.ugc_ui_manager.set_root(root)

        log.log(0, "[ENGINE] CG查看器测试已启动")