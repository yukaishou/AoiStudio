"""
AoiStudio 插件管理面板（编辑器侧）

管理当前项目 project/plugins/ 下已安装的 .aoi 插件包：
- 列出：名称 / 版本 / 最低引擎版本 / 兼容状态 / 启用状态 / 描述
- 安装：选择 .aoi 复制到 plugins/
- 启用 / 禁用：在 {name}.aoi 与 {name}.aoi.disabled 之间重命名
  （引擎启动只扫描 *.aoi，因此 .disabled 后缀即可安全禁用，无需改动引擎）
- 卸载：删除插件文件（二次确认）
- 打开插件目录

启用/禁用/卸载后需要重启游戏或预览才会生效（不做运行时热重载）。
本模块只依赖 PySide6，不导入引擎，保持编辑器轻量。
"""

import os
import re
import json
import shutil
import zipfile
import traceback

from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QSplitter,
    QTableWidget, QTableWidgetItem, QPlainTextEdit, QPushButton, QLabel,
    QHeaderView, QMessageBox, QFileDialog, QAbstractItemView, QMenu,
)
from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QColor


ENABLE_SUFFIX = ".aoi"
DISABLE_SUFFIX = ".aoi.disabled"


def read_aoi_meta(aoi_path: str) -> dict:
    """读取 .aoi / .aoi.disabled 插件包的元数据。"""
    meta = {
        "path": aoi_path,
        "name": "", "version": "", "description": "",
        "rely_ons": [], "require_engine_version": None,
        "type": "", "error": None,
    }
    try:
        with zipfile.ZipFile(aoi_path) as zf:
            try:
                meta["type"] = json.loads(zf.read("info.json")).get("type", "")
            except Exception:
                pass
            try:
                pi = json.loads(zf.read("plugin_info.json"))
                meta["name"] = pi.get("name", "")
                meta["version"] = pi.get("version", "")
                meta["description"] = pi.get("description", "")
                meta["rely_ons"] = pi.get("rely_ons", []) or []
                meta["require_engine_version"] = pi.get("require_engine_version")
            except Exception as e:
                meta["error"] = f"plugin_info.json 读取失败：{e}"
    except Exception as e:
        meta["error"] = f"包损坏或不是合法 .aoi：{e}"
    return meta


def read_engine_version(project_path: str):
    """从项目 config/game.json 读取 engine_version（可能为 'source'）。"""
    try:
        cfg = os.path.join(project_path, "config", "game.json")
        if os.path.isfile(cfg):
            with open(cfg, "r", encoding="utf-8") as f:
                return json.load(f).get("engine_version")
    except Exception:
        pass
    return None


def _parse_ver(s):
    if not s:
        return None
    m = re.search(r"(\d+(?:\.\d+){0,3})", str(s))
    return tuple(int(x) for x in m.group(1).split(".")) if m else None


def compat_label(require, current):
    """返回 (是否兼容布尔或 None, 说明文本)。None 表示无法判定。"""
    if not require:
        return True, "无版本要求"
    req_op = ">="
    m = re.match(r"\s*(>=|>|==|\^|~)?\s*v?\d", str(require))
    if m and m.group(1):
        req_op = m.group(1)
    req = _parse_ver(require)
    cur = _parse_ver(current)
    if cur is None:
        return None, f"引擎版本未知({current or '?'})，无法校验 {require}"
    if req is None:
        return None, f"要求版本无法解析：{require}"
    n = max(len(cur), len(req))
    a = cur + (0,) * (n - len(cur))
    b = req + (0,) * (n - len(req))
    ok = {">=": a >= b, ">": a > b, "==": a == b, "^": a >= b and a[0] == b[0],
          "~": a >= b and a[0] == b[0]}.get(req_op, a >= b)
    return ok, ("兼容" if ok else f"不兼容（需 {req_op}{'.'.join(map(str,req))}，当前 {'.'.join(map(str,cur))}）")


def list_plugins(plugins_dir: str):
    """返回 [(aoi_path, enabled_bool), ...]，含启用与禁用。"""
    items = []
    if not os.path.isdir(plugins_dir):
        return items
    for fn in sorted(os.listdir(plugins_dir)):
        full = os.path.join(plugins_dir, fn)
        if not os.path.isfile(full):
            continue
        if fn.endswith(DISABLE_SUFFIX):
            items.append((full, False))
        elif fn.endswith(ENABLE_SUFFIX):
            items.append((full, True))
    return items


class PluginManagerWindow(QMainWindow):
    """项目插件管理窗口。"""

    def __init__(self, parent=None, project_path: str = ""):
        super().__init__(parent)
        self.setWindowTitle("AoiStudio 插件管理")
        self.resize(900, 560)
        self.project_path = project_path
        self.plugins_dir = os.path.join(project_path, "plugins") if project_path else ""
        self.engine_version = read_engine_version(project_path) if project_path else None
        self._rows = []  # [(path, enabled, meta)]

        self._build_ui()
        if not project_path:
            self.status_label.setText("⚠ 未打开项目，无法管理插件")
        else:
            self.status_label.setText(
                f"插件目录：{self.plugins_dir}    引擎版本：{self.engine_version or '未知'}"
                "    （启用/禁用/卸载需重启游戏或预览后生效）")
        self.reload()

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        bar = QHBoxLayout()
        for text, fn in [("刷新", self.reload), ("安装插件…", self.install_plugin),
                         ("启用", self.enable_selected), ("禁用", self.disable_selected),
                         ("卸载", self.uninstall_selected), ("打开插件目录", self.open_folder)]:
            b = QPushButton(text)
            b.clicked.connect(fn)
            bar.addWidget(b)
        bar.addStretch()
        root.addLayout(bar)

        self.status_label = QLabel("")
        self.status_label.setStyleSheet("color:#8ab4f8;padding:4px;")
        self.status_label.setWordWrap(True)
        root.addWidget(self.status_label)

        splitter = QSplitter(Qt.Vertical)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["状态", "名称", "版本", "最低引擎", "兼容", "文件名"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.verticalHeader().setVisible(False)
        self.table.itemSelectionChanged.connect(self.show_detail)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._table_menu)
        splitter.addWidget(self.table)

        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMaximumHeight(160)
        splitter.addWidget(self.detail)

        root.addWidget(splitter, 1)

    # ------------------------------------------------------------------ data
    def reload(self):
        self.table.setRowCount(0)
        self._rows = []
        if not self.plugins_dir:
            return
        for path, enabled in list_plugins(self.plugins_dir):
            meta = read_aoi_meta(path)
            self._rows.append((path, enabled, meta))
            ok, ctext = compat_label(meta.get("require_engine_version"), self.engine_version)
            row = self.table.rowCount()
            self.table.insertRow(row)
            cells = [
                "启用" if enabled else "禁用",
                meta.get("name") or os.path.basename(path),
                meta.get("version", ""),
                meta.get("require_engine_version") or "-",
                ctext,
                os.path.basename(path),
            ]
            for col, text in enumerate(cells):
                it = QTableWidgetItem(str(text))
                if col == 0:
                    it.setForeground(QColor("#3aa655" if enabled else "#c0c0c0"))
                if col == 4:
                    if ok is False:
                        it.setForeground(QColor("#e08080"))
                    elif ok is None:
                        it.setForeground(QColor("#e0c060"))
                    else:
                        it.setForeground(QColor("#3aa655"))
                self.table.setItem(row, col, it)

    def _current_row(self):
        r = self.table.currentRow()
        if 0 <= r < len(self._rows):
            return self._rows[r]
        return None

    def show_detail(self):
        cur = self._current_row()
        if not cur:
            self.detail.setPlainText("")
            return
        path, enabled, meta = cur
        lines = [
            f"名称：{meta.get('name') or '(未知)'}",
            f"版本：{meta.get('version') or '-'}",
            f"状态：{'启用' if enabled else '禁用'}",
            f"类型：{meta.get('type') or '-'}",
            f"最低引擎版本：{meta.get('require_engine_version') or '不限'}",
            f"依赖插件：{', '.join(meta.get('rely_ons') or []) or '无'}",
            f"描述：{meta.get('description') or '-'}",
            f"文件：{path}",
        ]
        if meta.get("error"):
            lines.append(f"⚠ {meta['error']}")
        self.detail.setPlainText("\n".join(lines))

    # ------------------------------------------------------------------ ops
    def install_plugin(self):
        if not self.project_path:
            QMessageBox.warning(self, "错误", "请先打开项目")
            return
        fp, _ = QFileDialog.getOpenFileName(self, "选择插件包 (.aoi)", "", "AoiStudio插件包 (*.aoi)")
        if not fp:
            return
        meta = read_aoi_meta(fp)
        if meta.get("type") != "plugin":
            QMessageBox.warning(self, "错误", "这不是合法的插件包（info.json type != plugin）")
            return
        name = meta.get("name") or os.path.splitext(os.path.basename(fp))[0]
        os.makedirs(self.plugins_dir, exist_ok=True)
        dst = os.path.join(self.plugins_dir, f"{name}{ENABLE_SUFFIX}")
        try:
            if os.path.abspath(fp) != os.path.abspath(dst):
                shutil.copyfile(fp, dst)
            QMessageBox.information(self, "成功",
                                    f"插件 {name} 已安装。\n重启游戏或预览后生效。")
        except Exception as e:
            traceback.print_exc()
            QMessageBox.warning(self, "安装失败", str(e))
        self.reload()

    def _set_enabled(self, enabled: bool):
        cur = self._current_row()
        if not cur:
            return
        path, was_enabled, meta = cur
        if was_enabled == enabled:
            return
        name = meta.get("name") or os.path.splitext(os.path.basename(path))[0]
        target = os.path.join(
            self.plugins_dir, f"{name}{DISABLE_SUFFIX if not enabled else ENABLE_SUFFIX}")
        try:
            os.rename(path, target)
        except Exception as e:
            QMessageBox.warning(self, "操作失败", str(e))
        self.reload()

    def enable_selected(self):
        self._set_enabled(True)

    def disable_selected(self):
        self._set_enabled(False)

    def uninstall_selected(self):
        cur = self._current_row()
        if not cur:
            return
        path, _, meta = cur
        name = meta.get("name") or os.path.basename(path)
        ret = QMessageBox.question(
            self, "卸载插件", f"确定要卸载插件「{name}」并删除文件吗？\n{path}",
            QMessageBox.Yes | QMessageBox.No)
        if ret != QMessageBox.Yes:
            return
        try:
            os.remove(path)
            QMessageBox.information(self, "成功", f"插件 {name} 已卸载。\n重启游戏或预览后生效。")
        except Exception as e:
            QMessageBox.warning(self, "卸载失败", str(e))
        self.reload()

    def open_folder(self):
        if self.plugins_dir and os.path.isdir(self.plugins_dir):
            try:
                os.startfile(self.plugins_dir)  # Windows
            except Exception as e:
                QMessageBox.warning(self, "打开失败", str(e))
        else:
            QMessageBox.information(self, "提示", "插件目录还不存在")

    def _table_menu(self, pos):
        if self._current_row() is None:
            return
        menu = QMenu(self)
        cur = self._current_row()
        enabled = cur[1]
        a_en = QAction("启用", self)
        a_en.triggered.connect(self.enable_selected)
        a_dis = QAction("禁用", self)
        a_dis.triggered.connect(self.disable_selected)
        a_un = QAction("卸载", self)
        a_un.triggered.connect(self.uninstall_selected)
        if enabled:
            menu.addAction(a_dis)
        else:
            menu.addAction(a_en)
        menu.addSeparator()
        menu.addAction(a_un)
        menu.exec(self.table.viewport().mapToGlobal(pos))
