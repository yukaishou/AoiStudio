import sys
import time

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QMainWindow,
    QMessageBox, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)


class LoadingDialog(QDialog):
    """Windows 原生风格、无关闭按钮、支持形态切换的加载弹窗"""

    cancelled = Signal()

    def __init__(self, parent=None, title="请稍候",
                 text="正在处理…", cancellable=True, indeterminate=False):
        super().__init__(parent)
        self._allow_close = False

        # 保留标题栏，去掉系统菜单 / 关闭 / 最小化 / 最大化 按钮
        self.setWindowFlags(Qt.Dialog | Qt.CustomizeWindowHint | Qt.WindowTitleHint)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setWindowModality(Qt.ApplicationModal)
        if cancellable:
            self.setFixedSize(350, 125)
        else:
            self.setFixedSize(350, 100)

        self._build_ui(text, cancellable)
        self.set_indeterminate(indeterminate)
        self._center_on_parent(parent)

    # ---------- UI ----------
    def _build_ui(self, text, cancellable):
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 12)
        root.setSpacing(10)

        self.text_label = QLabel(text)
        self.text_label.setWordWrap(True)
        self.text_label.setMinimumHeight(34)
        self.text_label.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        root.addWidget(self.text_label)

        self.progress = QProgressBar()
        self.progress.setFixedHeight(22)
        self.progress.setFormat("%p%")
        root.addWidget(self.progress)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.cancel_btn = None
        if cancellable:
            self.cancel_btn = QPushButton("取消")
            self.cancel_btn.setFixedWidth(88)
            self.cancel_btn.clicked.connect(self._on_cancel)
            btn_row.addWidget(self.cancel_btn)
        root.addLayout(btn_row)

    def _center_on_parent(self, parent):
        if not parent:
            return
        geo = self.frameGeometry()
        geo.moveCenter(parent.frameGeometry().center())
        self.move(geo.topLeft())

    # ---------- 进度形态切换 ----------
    def set_indeterminate(self, on: bool = True):
        if on:
            self.progress.setRange(0, 0)
            self.progress.setTextVisible(False)
        else:
            self.progress.setTextVisible(True)
            self.progress.setRange(0, 100)
            self.progress.setValue(0)

    def set_value(self, value: int):
        if self.progress.maximum() == 0:   # 不确定模式忽略
            return
        self.progress.setValue(value)

    def set_text(self, text: str):
        self.text_label.setText(text)

    # ---------- 关闭控制 ----------
    def accept(self):
        """允许内部正常结束（任务完成时由外部调用）"""
        self._allow_close = True
        super().accept()

    def closeEvent(self, event):
        """屏蔽所有来自窗口系统的关闭请求（Alt+F4、任务栏右键等）"""
        if self._allow_close:
            event.accept()
        else:
            event.ignore()

    def _on_cancel(self):
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.setText("正在取消…")
        self.text_label.setText("正在取消，请稍候…")
        self.cancelled.emit()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            event.ignore()
            return
        super().keyPressEvent(event)


# ----------------------------------------------------------------------
# 后台工作线程
# ----------------------------------------------------------------------
class Worker(QThread):
    progress    = Signal(int)
    stage       = Signal(bool)
    finished_ok = Signal(object)
    failed      = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            self.stage.emit(True)               # 阶段 1：不确定
            for _ in range(20):
                if self._cancelled:
                    return
                time.sleep(0.05)

            self.stage.emit(False)              # 阶段 2：确定
            total = 60
            result = []
            for i in range(total):
                if self._cancelled:
                    return
                time.sleep(0.05)
                result.append(i)
                self.progress.emit(int((i + 1) / total * 100))

            self.finished_ok.emit(result)
        except Exception as exc:                # noqa: BLE001
            self.failed.emit(str(exc))


# ----------------------------------------------------------------------
# 主窗口
# ----------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("PySide6 加载进度条示例（无 X / 形态切换）")
        self.resize(480, 240)

        self._dlg = None
        self._worker = None
        self._result = None
        self._error = None

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.addStretch()

        self.btn = QPushButton("开始加载")
        self.btn.setFixedHeight(32)
        self.btn.setFixedWidth(140)
        self.btn.clicked.connect(self.start_task)

        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(self.btn)
        row.addStretch()
        layout.addLayout(row)

        layout.addStretch()
        self.setCentralWidget(central)

    def start_task(self):
        self._result = None
        self._error = None

        self._dlg = LoadingDialog(self, "正在加载", "正在准备…",
                                  cancellable=False, indeterminate=True)
        self._worker = Worker()

        self._worker.progress.connect(self._on_progress)
        self._worker.stage.connect(self._dlg.set_indeterminate)
        self._worker.finished_ok.connect(self._on_finished)
        self._worker.failed.connect(self._on_failed)
        self._worker.finished.connect(self._dlg.accept)
        self._dlg.cancelled.connect(self._worker.cancel)

        self.btn.setEnabled(False)
        self._worker.start()

        self._dlg.exec()

        self.btn.setEnabled(True)
        self._worker.deleteLater()
        self._worker = None
        self._dlg = None

        if self._error:
            QMessageBox.critical(self, "出错了", self._error)
        elif self._result is not None:
            QMessageBox.information(self, "完成", f"加载完成，共 {len(self._result)} 项")
        else:
            QMessageBox.information(self, "已取消", "操作已被取消")

    def _on_progress(self, value: int):
        if self._dlg:
            self._dlg.set_value(value)
            self._dlg.set_text(f"正在处理… {value}%")

    def _on_finished(self, result):
        self._result = result

    def _on_failed(self, msg):
        self._error = msg


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("windowsvista")
    win = MainWindow()
    win.show()
    sys.exit(app.exec())