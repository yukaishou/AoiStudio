# main_window.py
import os
import sys
import pygame
from PySide6.QtWidgets import QApplication, QMainWindow, QLabel
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QImage, QPixmap


KEYMAP = {
    Qt.Key.Key_F11: pygame.K_F11,
    Qt.Key.Key_S: pygame.K_s,
    Qt.Key.Key_L: pygame.K_l,
    Qt.Key.Key_B: pygame.K_b,
    Qt.Key.Key_Space: pygame.K_SPACE,
    Qt.Key.Key_Return: pygame.K_RETURN,
    Qt.Key.Key_Escape: pygame.K_ESCAPE,
    Qt.Key.Key_Up: pygame.K_UP,
    Qt.Key.Key_Down: pygame.K_DOWN,
    Qt.Key.Key_Left: pygame.K_LEFT,
    Qt.Key.Key_Right: pygame.K_RIGHT,
    # 按你的游戏补全
}
MOUSE_BTN = {
    Qt.MouseButton.LeftButton: 1,
    Qt.MouseButton.MiddleButton: 2,
    Qt.MouseButton.RightButton: 3,
}


class PygameView(QLabel):
    def __init__(self, engine,can_use_mouse_button:bool=True,can_use_key:bool=True):
        super().__init__()
        self.engine = engine
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)  # 接收键盘
        self.setMouseTracking(True)                      # 接收鼠标移动
        self.setMinimumSize(640, 480)
        self.can_use_mouse_button = can_use_mouse_button
        self.can_use_key = can_use_key

    # ---------- 帧刷新 ----------
    def refresh(self):
        surf = self.engine.screen
        w, h = surf.get_size()
        # pygame-ce 用 tobytes；旧版是 tostring
        data = pygame.image.tobytes(surf, "RGB")
        img = QImage(data, w, h, w * 3, QImage.Format.Format_RGB888).copy()
        pm = QPixmap.fromImage(img).scaled(
            self.width(), self.height(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.setPixmap(pm)

    # ---------- 坐标换算：控件像素 → 游戏逻辑坐标 ----------
    def _to_game_pos(self, qpos) -> tuple[float, float]:
        pm = self.pixmap()
        if pm is None or pm.isNull():
            return (0.0, 0.0)
        dw, dh = pm.width(), pm.height()
        gw, gh = self.engine.game_size
        off_x = (self.width() - dw) / 2
        off_y = (self.height() - dh) / 2
        return ((qpos.x() - off_x) * gw / dw,
                (qpos.y() - off_y) * gh / dh)

    def _push_mouse_move(self, qpos):
        gx, gy = self._to_game_pos(qpos)
        self.engine.set_virtual_mouse_pos(gx, gy)
        pygame.event.post(pygame.event.Event(
            pygame.MOUSEMOTION,
            pos=(gx, gy), rel=(0, 0), buttons=(False, False, False),
        ))

    # ---------- Qt → pygame 事件注入 ----------
    def mouseMoveEvent(self, e):
        self._push_mouse_move(e.position())

    def mousePressEvent(self, e):
        self._push_mouse_move(e.position())
        b = MOUSE_BTN.get(e.button(), 1)
        gx, gy = self._to_game_pos(e.position())
        pygame.event.post(pygame.event.Event(
            pygame.MOUSEBUTTONDOWN, pos=(gx, gy), button=b,
        ))
        e.accept()

    def mouseReleaseEvent(self, e):
        b = MOUSE_BTN.get(e.button(), 1)
        gx, gy = self._to_game_pos(e.position())
        pygame.event.post(pygame.event.Event(
            pygame.MOUSEBUTTONUP, pos=(gx, gy), button=b,
        ))

    def keyPressEvent(self, e):
        k = KEYMAP.get(e.key())
        if k is None:
            return super().keyPressEvent(e)
        pygame.event.post(pygame.event.Event(
            pygame.KEYDOWN, key=k, mod=0, unicode=e.text(), scancode=0,
        ))

    def keyReleaseEvent(self, e):
        k = KEYMAP.get(e.key())
        if k is None:
            return super().keyReleaseEvent(e)
        pygame.event.post(pygame.event.Event(pygame.KEYUP, key=k, mod=0))


class MainWindow(QMainWindow):
    def __init__(self, engine):
        super().__init__()
        self.engine = engine
        self.view = PygameView(engine)
        self.setCentralWidget(self.view)
        self.setWindowTitle("嵌入pyside6窗口测试")

        # 覆盖引擎的全屏入口：交给 Qt 窗口处理
        def _qt_fullscreen():
            if self.isFullScreen():
                self.showNormal()
            else:
                self.showFullScreen()
            engine.is_full_screen = self.isFullScreen()
            engine.event.emit("fullscreen",
                               {"is_full_screen": engine.is_full_screen})
        engine.request_fullscreen = _qt_fullscreen

        engine.setup()

        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.timeout.connect(self._on_frame)
        self.timer.start(max(1, int(1000 / engine.fps)))

    def _on_frame(self):
        if not self.engine.tick():
            self.timer.stop()
            self.engine._cleanup()
            self.close()
            return
        self.view.refresh()

    def closeEvent(self, e):
        self.engine.stop()
        self.timer.stop()
        super().closeEvent(e)


def main():
    app = QApplication(sys.argv)

    from engine_src.engine.core.engine import Engine # 你的 engine.py

    engine = Engine("My Galgame", (1200, 768), headless=True)

    win = MainWindow(engine)
    win.resize(1200, 768)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()