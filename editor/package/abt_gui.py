import sys
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QComboBox, QLabel, QLineEdit, QFileDialog,
    QFrame, QSizePolicy, QCheckBox, QGroupBox
)
from PySide6.QtCore import Qt


class BuildSettingsWindow(QMainWindow):
    def __init__(self,briage,parent=None):
        super().__init__(parent)
        self.setWindowTitle("打包项目")
        self.resize(300, 320)
        self.briage = briage
        self.build_config = {
            "show_console":False,
            "target":"Windows",
            "output_path":"./build"
        }

        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        main_layout = QVBoxLayout(central_widget)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(10)

        # 构建目标
        target_layout = QHBoxLayout()
        target_layout.addWidget(QLabel("输出目标:"))
        self.cmb_target = QComboBox()
        self.cmb_target.addItems([
            "Windows",

        ])
        target_layout.addWidget(self.cmb_target)
        main_layout.addLayout(target_layout)

        # 输出路径
        path_layout = QHBoxLayout()
        path_layout.addWidget(QLabel("输出路径:"))
        self.edt_path = QLineEdit("./build")
        self.btn_browse = QPushButton("浏览...")
        path_layout.addWidget(self.edt_path)
        path_layout.addWidget(self.btn_browse)
        self.btn_browse.clicked.connect(self.select_output_dir)
        main_layout.addLayout(path_layout)

        # 构建选项组
        group_options = QGroupBox("打包选项")
        opt_layout = QVBoxLayout(group_options)
        self.chk_dev_build = QCheckBox("显示控制面板")

        opt_layout.addWidget(self.chk_dev_build)

        main_layout.addWidget(group_options)

        # 占位弹性空间
        spacer = QWidget()
        spacer.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        main_layout.addWidget(spacer)

        # 底部按钮行
        btn_row = QHBoxLayout()
        #self.btn_player_settings = QPushButton("玩家设置...")
        self.btn_build = QPushButton("打包")
        #btn_row.addWidget(self.btn_player_settings)
        btn_row.addStretch()
        btn_row.addWidget(self.btn_build)
        main_layout.addLayout(btn_row)

        # 状态栏
        self.info_label = QLabel("就绪 | 0 个错误")
        main_layout.addWidget(self.info_label)

        # 按钮事件绑定
        self.btn_build.clicked.connect(self.on_build)
        #self.btn_player_settings.clicked.connect(self.on_player_settings)

    def select_output_dir(self):
        folder = QFileDialog.getExistingDirectory(self, "选择输出文件夹", self.edt_path.text())
        if folder:
            self.edt_path.setText(folder)

    def on_build(self):
        target = self.cmb_target.currentText()
        path = self.edt_path.text()
        dev = self.chk_dev_build.isChecked()
        self.info_label.setText(f"开始构建 | 目标平台: {target} | 开发构建={dev} | 输出路径: {path}")
        print(f"开始构建 | 目标平台: {target} | 开发构建={dev} | 输出路径: {path}")
        self.briage.build(target,dev,path)
        self.close()

    def closeEvent(self, event, /):
        if self.briage.i.is_cancel:
            self.briage.cancel()

    def on_build_and_run(self):
        self.info_label.setText("触发【构建并运行】")

    def on_player_settings(self):
        self.info_label.setText("打开玩家设置面板")


if __name__ == "__main__":
    app = QApplication(sys.argv)
    win = BuildSettingsWindow(None)
    win.show()
    sys.exit(app.exec())