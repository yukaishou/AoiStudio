# demo.py
import sys
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QPushButton, QLabel,
)
from PySide6.QtCore import Qt

from game_lablel import GalgameWidget


class HostWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("宿主应用 + GalgameWidget")

        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)

        # ---- 嵌入组件 ----
        self.gal = GalgameWidget(
            game_title="My Galgame",
            game_size=(1200, 768),
            game_dir=r"D:\AoiStudio\engine_src",   # 你的游戏资源根目录
            smooth_scale=True,
            background_color="#111111",
        )
        layout.addWidget(self.gal, stretch=1)

        # ---- 状态栏 ----
        self.status = QLabel("就绪")
        layout.addWidget(self.status)

        # ---- 控制按钮 ----
        btns = QHBoxLayout()
        self.btn_start = QPushButton("启动")
        self.btn_pause = QPushButton("暂停")
        self.btn_resume = QPushButton("继续")
        self.btn_stop = QPushButton("停止")
        self.btn_dialog = QPushButton("进入对话游戏")
        for b in (self.btn_start, self.btn_pause, self.btn_resume, self.btn_stop, self.btn_dialog):
            btns.addWidget(b)
        layout.addLayout(btns)

        # ---- 信号连接 ----
        self.btn_start.clicked.connect(self.gal.start)
        self.btn_pause.clicked.connect(self.gal.pause)
        self.btn_resume.clicked.connect(self.gal.resume)
        self.btn_stop.clicked.connect(self.gal.stop)
        self.btn_dialog.clicked.connect(self.gal.start_dialog_game)

        self.gal.started.connect(lambda: self.status.setText("已启动"))
        self.gal.stopped.connect(lambda: self.status.setText("已停止"))
        self.gal.paused.connect(lambda: self.status.setText("已暂停"))
        self.gal.resumed.connect(lambda: self.status.setText("已恢复"))
        self.gal.error_occurred.connect(self._on_error)
        self.gal.fullscreen_requested.connect(self._on_fullscreen_request)

    def _on_error(self, msg: str):
        self.status.setText(f"错误：{msg}")
        print(f"[GALGAME ERROR] {msg}")

    def _on_fullscreen_request(self):
        # 嵌入场景下，宿主决定"全屏"是什么语义
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def closeEvent(self, e):
        self.gal.stop()          # 宿主关闭时主动 stop（子控件 closeEvent 不会被 Qt 自动触发）
        super().closeEvent(e)


def main():
    app = QApplication(sys.argv)
    win = HostWindow()
    win.resize(1300, 900)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()