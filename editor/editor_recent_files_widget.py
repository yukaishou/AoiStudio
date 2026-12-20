import os
import json
import datetime
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QIcon, QAction
from PySide6.QtWidgets import QWidget, QVBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu


class RecentFilesWidget(QWidget):
    # 定义信号，双击时通知主窗口打开文件
    file_double_clicked = Signal(str)

    def __init__(self, project_path, parent=None):
        super().__init__(parent)
        self.project_path = project_path
        self.cache_file = os.path.join(project_path, "caches", "recent_files.json")

        # 确保 caches 文件夹存在
        os.makedirs(os.path.dirname(self.cache_file), exist_ok=True)

        # UI 布局
        self.layout = QVBoxLayout(self)
        self.layout.setContentsMargins(5, 5, 5, 5)

        self.title_label = QLabel("🕒 最近编辑")
        self.title_label.setStyleSheet("font-weight: bold; font-size: 14px; margin-bottom: 5px;")
        self.layout.addWidget(self.title_label)

        self.list_widget = QListWidget()
        self.list_widget.setStyleSheet("""
            QListWidget { border: none; background: transparent; }
            QListWidget::item { padding: 6px; border-bottom: 1px solid rgba(128,128,128,0.2); }
            QListWidget::item:hover { background: rgba(128,128,128,0.1); }
        """)
        # 开启右键菜单
        self.list_widget.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list_widget.customContextMenuRequested.connect(self.show_context_menu)
        # 绑定双击
        self.list_widget.itemDoubleClicked.connect(self.on_item_double_clicked)

        self.layout.addWidget(self.list_widget)

        self.recent_data = []
        self.load_from_file()

    def load_from_file(self):
        """从本地读取最近文件记录"""
        if os.path.exists(self.cache_file):
            try:
                with open(self.cache_file, "r", encoding="utf-8") as f:
                    self.recent_data = json.load(f)
            except Exception:
                self.recent_data = []
        self.refresh_ui()

    def save_to_file(self):
        """保存到本地"""
        try:
            with open(self.cache_file, "w", encoding="utf-8") as f:
                json.dump(self.recent_data, f, ensure_ascii=False, indent=4)
        except Exception:
            pass

    def record_file(self, file_path):
        """记录一个打开的文件"""
        # 过滤掉不需要记录的文件类型（比如纯图片预览）
        if file_path.endswith((".png", ".jpg", ".mp3", ".wav", ".txt")):
            return

        file_path = os.path.abspath(file_path)
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

        # 如果已存在，先删除旧的
        self.recent_data = [d for d in self.recent_data if d.get("path") != file_path]

        # 插入到最前面
        self.recent_data.insert(0, {
            "path": file_path,
            "time": now_str
        })

        # 最多保留 15 条
        self.recent_data = self.recent_data[:15]

        self.save_to_file()
        self.refresh_ui()

    def refresh_ui(self):
        """刷新列表显示"""
        self.list_widget.clear()
        for data in self.recent_data:
            path = data["path"]
            if not os.path.exists(path):
                continue  # 文件被删了就跳过

            # 将路径转换得对编剧友好：只显示文件名，不要后缀，不要全路径
            filename = os.path.basename(path)
            name_without_ext = os.path.splitext(filename)[0]

            # 加上小图标（你可以换成自己的图标路径）
            icon = "📜" if path.endswith(".json") else "🐍" if path.endswith(".py") else "🎬" if path.endswith(
                ".anim") else "📄"

            item_text = f"{icon} {name_without_ext}\n     {data['time']}"

            item = QListWidgetItem(item_text)
            item.setData(Qt.UserRole, path)  # 把完整路径藏在 Item 里
            item.setToolTip(path)  # 鼠标悬停显示完整路径
            self.list_widget.addItem(item)

    def on_item_double_clicked(self, item):
        """双击打开文件"""
        path = item.data(Qt.UserRole)
        if path and os.path.exists(path):
            self.file_double_clicked.emit(path)

    def show_context_menu(self, pos):
        """右键菜单：从列表中移除"""
        item = self.list_widget.itemAt(pos)
        if not item:
            return
        path = item.data(Qt.UserRole)

        menu = QMenu(self)
        act_remove = QAction("从最近列表中移除", self)
        act_remove.triggered.connect(lambda: self.remove_item(path))
        menu.addAction(act_remove)

        act_open_dir = QAction("在文件夹中打开", self)
        act_open_dir.triggered.connect(lambda: os.startfile(os.path.dirname(path)))
        menu.addAction(act_open_dir)

        menu.exec(self.list_widget.mapToGlobal(pos))

    def remove_item(self, path):
        self.recent_data = [d for d in self.recent_data if d.get("path") != path]
        self.save_to_file()
        self.refresh_ui()