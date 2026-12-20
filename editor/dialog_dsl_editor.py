# editor/editor_vn_dsl.py
"""
AoiStudio 内嵌 VN DSL 编辑器页（QWidget）

与独立版 vn_ide.py 的差异：
  - 去掉 QMainWindow / menuBar / statusBar，改为 QWidget 内嵌
  - 顶部小工具栏（打开 / 保存 / 解析）代替菜单
  - 解析器可注入：外部传 parse_fn/compile_fn 就用外部的，
    否则用内嵌副本（与 sty_paser.py 行为一致，已含 id: 前缀和 condition 修复）
  - set_theme() 跟随主编辑器主题；can_switch_out() 防止未保存误关
"""

import os
import re
import json
import traceback

from PySide6.QtCore import (Qt, QRect, QSize, QTimer, QStringListModel,
                            QRegularExpression)
from PySide6.QtGui import (QColor, QFont, QFontDatabase, QTextCharFormat,
                           QSyntaxHighlighter, QTextCursor, QPainter,
                           QTextFormat)
from PySide6.QtWidgets import (QPlainTextEdit, QWidget, QSplitter,
                               QFileDialog, QMessageBox, QCompleter,
                               QTextEdit, QLabel, QVBoxLayout, QHBoxLayout,
                               QPushButton, QFrame)


# =============================================================
# 内嵌解析器（兜底用，与 sty_paser.py 对齐）
# =============================================================
from engine_src.engine.core.sty_paser import ScriptParser


def _parse_dsl(source):
    return ScriptParser(source).parse()


def _ref(value, default="", prefer=("file", "cmd", "id")):
    if isinstance(value, dict):
        for k in prefer:
            if k in value:
                return f"{k}:{value[k]}"
        return default
    if isinstance(value, str):
        return value if value else default
    return default


def _file_ref(value, default="None"):
    if isinstance(value, dict) and "file" in value:
        return "file:" + value["file"]
    return default


def _compile_dsl(ic_source=None, dialogue_id=""):
    if ic_source is None:
        ic_source = []
    dialogue = {"id": str(dialogue_id), "dialogs": []}
    for i in ic_source:
        options = []
        if i["type"] == "options":
            for opt in i.get("options", []):
                body = opt.get("body", {}) or {}
                options.append({
                    "text": opt.get("label", ""),
                    "next_dialog": _ref(body.get("goto"), prefer=("file", "id", "cmd")),
                    "script": _ref(body.get("script"), prefer=("cmd", "file", "id")),
                    "condition": opt.get("condition", None),
                })
            if not dialogue["dialogs"]:
                raise SyntaxError("options 块之前没有 say 块，无法挂载选项")
            dialogue["dialogs"][-1]["options"] = options
        else:
            dialogue["dialogs"].append({
                "speaker": i.get("name", ""),
                "text": i.get("text", ""),
                "voice": _file_ref(i.get("voice")),
                "script": _file_ref(i.get("script")),
                "options": options,
            })
    return dialogue


# =============================================================
# 配色：两套，跟随主编辑器 light/dark
# =============================================================
COLORS = {
    "light": dict(
        bg="#eff1f5", fg="#4c4f69", sel="#bcc0cc",
        lineno_bg="#e6e9ef", lineno_fg="#9ca0b0",
        error_fg="#d20f39", error_bg="#ffe1e1",
        header="#1e66f5", key="#8839ef", prefix="#179299",
        keyword="#d20f39", op="#d20f39", num="#df8e1d",
        string="#40a02b", comment="#9ca0b0", out_bg="#f7f8fa",
    ),
    "dark": dict(
        bg="#1e1e2e", fg="#cdd6f4", sel="#585b70",
        lineno_bg="#181825", lineno_fg="#6c7086",
        error_fg="#f38ba8", error_bg="#4a1e2a",
        header="#89b4fa", key="#cba6f7", prefix="#94e2d5",
        keyword="#f38ba8", op="#f38ba8", num="#fab387",
        string="#a6e3a1", comment="#6c7086", out_bg="#181825",
    ),
}


def make_editor_font():
    for name in ("Sarasa Mono SC", "JetBrains Mono",
                 "Cascadia Code", "Consolas", "Courier New"):
        if name in QFontDatabase.families():
            f = QFont(name)
            break
    else:
        f = QFontDatabase.systemFont(QFontDatabase.FixedFont)
    f.setPointSize(11)
    f.setStyleHint(QFont.Monospace)
    return f


# =============================================================
# 语法高亮（可换主题）
# =============================================================
class VNSyntaxHighlighter(QSyntaxHighlighter):
    def __init__(self, document, theme="light"):
        super().__init__(document)
        self.set_theme(theme, initial=True)

    def _fmt(self, color, bold=False, italic=False):
        f = QTextCharFormat()
        f.setForeground(QColor(color))
        if bold:
            f.setFontWeight(QFont.Bold)
        if italic:
            f.setFontItalic(True)
        return f

    def set_theme(self, theme, initial=False):
        c = COLORS.get(theme, COLORS["light"])
        self.rules = [
            (QRegularExpression(r'^(say|options)(?=\s*:)'), self._fmt(c["header"], bold=True)),
            (QRegularExpression(r'^\s*(name|text|voice|script|goto)(?=\s*:)'), self._fmt(c["key"])),
            (QRegularExpression(r'\b(file|cmd|id):'), self._fmt(c["prefix"], bold=True)),
            (QRegularExpression(r'\bif\b'), self._fmt(c["keyword"], bold=True)),
            (QRegularExpression(r'(==|!=|<=|>=|<>|<|>)'), self._fmt(c["op"])),
            (QRegularExpression(r'\b\d+(?:\.\d+)?\b'), self._fmt(c["num"])),
        ]
        self.string_fmt = self._fmt(c["string"])
        self.string_re = QRegularExpression(r'"(?:\\.|[^"\\])*"')
        self.comment_fmt = self._fmt(c["comment"], italic=True)
        self.comment_re = QRegularExpression(r'#.*$')
        if not initial:
            self.rehighlight()

    def highlightBlock(self, text):
        for pattern, f in self.rules:
            it = pattern.globalMatch(text)
            while it.hasNext():
                m = it.next()
                self.setFormat(m.capturedStart(), m.capturedLength(), f)
        it = self.string_re.globalMatch(text)
        while it.hasNext():
            m = it.next()
            self.setFormat(m.capturedStart(), m.capturedLength(), self.string_fmt)
        it = self.comment_re.globalMatch(text)
        while it.hasNext():
            m = it.next()
            self.setFormat(m.capturedStart(), m.capturedLength(), self.comment_fmt)


# =============================================================
# 行号区
# =============================================================
class LineNumberArea(QWidget):
    def __init__(self, editor):
        super().__init__(editor)
        self.editor = editor

    def sizeHint(self):
        return QSize(self.editor.line_number_area_width(), 0)

    def paintEvent(self, event):
        self.editor.line_number_area_paint_event(event)


# =============================================================
# 编辑器本体（同 vn_ide，主题化）
# =============================================================
class VNCodeEditor(QPlainTextEdit):
    INDENT = 4

    def __init__(self, parent=None):
        super().__init__(parent)
        self.font = make_editor_font()
        self.setFont(self.font)
        self.document().setDefaultFont(self.font)
        self.setTabStopDistance(self.font.pointSizeF() * 0.6 * self.INDENT * 2)
        self.setLineWrapMode(QPlainTextEdit.WidgetWidth)
        self._error_lines = set()
        self._theme = "light"

        self.line_number_area = LineNumberArea(self)
        self.blockCountChanged.connect(self.update_line_number_area_width)
        self.updateRequest.connect(self.update_line_number_area)
        self._highlighter = VNSyntaxHighlighter(self.document(), self._theme)
        self.update_line_number_area_width()

        self._completer_model = QStringListModel()
        self.completer = QCompleter(self._completer_model, self)
        self.completer.setWidget(self)
        self.completer.setCompletionMode(QCompleter.PopupCompletion)
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.completer.activated.connect(self._insert_completion)
        self._last_words = []

        self.apply_editor_theme()

    # ---------- 主题 ----------
    def apply_editor_theme(self):
        c = COLORS[self._theme]
        self.setStyleSheet(f"""
            QPlainTextEdit {{
                background-color: {c['bg']};
                color: {c['fg']};
                selection-background-color: {c['sel']};
                border: none;
            }}
        """)
        self._highlighter.set_theme(self._theme)
        self.line_number_area.update()

    def set_theme(self, theme):
        if theme not in COLORS:
            theme = "light"
        self._theme = theme
        self.apply_editor_theme()
        self.set_error_lines(self._error_lines)  # 重刷错误高亮

    # ---------- 行号 ----------
    def line_number_area_width(self):
        digits = max(2, len(str(max(1, self.blockCount()))))
        return 12 + self.fontMetrics().horizontalAdvance('9') * digits

    def update_line_number_area_width(self):
        self.setViewportMargins(self.line_number_area_width(), 0, 0, 0)

    def update_line_number_area(self, rect, dy):
        if dy:
            self.line_number_area.scroll(0, dy)
        else:
            self.line_number_area.update(0, rect.y(),
                                         self.line_number_area.width(), rect.height())
        if rect.contains(self.viewport().rect()):
            self.update_line_number_area_width()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cr = self.contentsRect()
        self.line_number_area.setGeometry(
            QRect(cr.left(), cr.top(), self.line_number_area_width(), cr.height()))

    def line_number_area_paint_event(self, event):
        c = COLORS[self._theme]
        painter = QPainter(self.line_number_area)
        painter.fillRect(event.rect(), QColor(c["lineno_bg"]))

        block = self.firstVisibleBlock()
        block_number = block.blockNumber()
        top = int(self.blockBoundingGeometry(block).translated(self.contentOffset()).top())
        bottom = top + int(self.blockBoundingRect(block).height())

        while block.isValid() and top <= event.rect().bottom():
            if block.isVisible() and bottom >= event.rect().top():
                number = block_number + 1
                if number in self._error_lines:
                    painter.setPen(QColor(c["error_fg"]))
                else:
                    painter.setPen(QColor(c["lineno_fg"]))
                painter.drawText(0, top,
                                 self.line_number_area.width() - 6,
                                 self.fontMetrics().height(),
                                 Qt.AlignRight, str(number))
            block = block.next()
            top = bottom
            bottom = top + int(self.blockBoundingRect(block).height())
            block_number += 1

    # ---------- 错误行 ----------
    def set_error_lines(self, lines):
        self._error_lines = set(lines)
        c = COLORS[self._theme]
        selections = []
        for ln in self._error_lines:
            block = self.document().findBlockByNumber(ln - 1)
            if not block.isValid():
                continue
            sel = QTextEdit.ExtraSelection()
            sel.format.setBackground(QColor(c["error_bg"]))
            sel.format.setProperty(QTextFormat.FullWidthSelection, True)
            sel.cursor = QTextCursor(block)
            selections.append(sel)
        self.setExtraSelections(selections)
        self.line_number_area.update()

    # ---------- 补全 ----------
    def _word_prefix(self):
        text = self.textCursor().block().text()
        pos = self.textCursor().positionInBlock()
        m = re.search(r'[A-Za-z_][A-Za-z0-9_]*$', text[:pos])
        return m.group(0) if m else ""

    def _current_block_kind(self):
        block = self.textCursor().block()
        while block.isValid():
            text = block.text()
            if text and not text[0].isspace() and text.rstrip().endswith(':'):
                return text.rstrip()[:-1].strip()
            block = block.previous()
        return None

    def _completion_words(self):
        kind = self._current_block_kind()
        if kind == "say":
            words = ["name:", "text:", "voice:", "script:", "file:", "cmd:"]
        elif kind == "options":
            words = ["if", "script:", "goto:", "file:", "cmd:", "id:"]
        elif kind is None:
            words = ["say:", "options:"]
        else:
            words = []
        words += ["affection", "switch bgm", "stop bgm", "set bgm", "add flag"]
        return words

    def _update_completer(self):
        prefix = self._word_prefix()
        words = self._completion_words()
        if words != self._last_words:
            self._completer_model.setStringList(words)
            self._last_words = words
        if not prefix:
            self.completer.popup().hide()
            return
        self.completer.setCompletionPrefix(prefix)
        if self.completer.completionCount() == 0:
            self.completer.popup().hide()
            return
        popup = self.completer.popup()
        popup.setCurrentIndex(self.completer.completionModel().index(0, 0))
        rect = self.cursorRect()
        rect.setWidth(popup.sizeHintForColumn(0)
                      + popup.verticalScrollBar().sizeHint().width() + 8)
        self.completer.complete(rect)

    def _insert_completion(self, completion):
        tc = self.textCursor()
        prefix = self.completer.completionPrefix()
        tc.movePosition(QTextCursor.Left, QTextCursor.KeepAnchor, len(prefix))
        tc.insertText(completion)
        self.setTextCursor(tc)

    # ---------- 键盘 ----------
    def keyPressEvent(self, event):
        popup = self.completer.popup()
        if popup.isVisible() and event.key() in (
                Qt.Key_Enter, Qt.Key_Return, Qt.Key_Escape,
                Qt.Key_Tab, Qt.Key_Backtab):
            event.ignore()
            return
        key = event.key()
        if key == Qt.Key_Tab:
            self.insertPlainText(' ' * self.INDENT)
            return
        if key == Qt.Key_Backtab:
            self._unindent_current_line()
            return
        if key in (Qt.Key_Return, Qt.Key_Enter):
            cursor = self.textCursor()
            line = cursor.block().text()
            indent = len(line) - len(line.lstrip(' '))
            extra = self.INDENT if line.rstrip().endswith(':') else 0
            super().keyPressEvent(event)
            self.insertPlainText(' ' * (indent + extra))
            self._update_completer()
            return
        if event.text() == '"':
            cursor = self.textCursor()
            if cursor.hasSelection():
                text = cursor.selectedText()
                cursor.insertText(f'"{text}"')
                self.setTextCursor(cursor)
                self._update_completer()
                return
            line = cursor.block().text()
            count, i = 0, 0
            while i < len(line):
                if line[i] == '\\':
                    i += 2
                    continue
                if line[i] == '"':
                    count += 1
                i += 1
            if count % 2 == 1:
                pos = cursor.positionInBlock()
                nxt = line[pos] if pos < len(line) else ''
                if nxt == '"':
                    cursor.movePosition(QTextCursor.Right)
                    self.setTextCursor(cursor)
                else:
                    self.insertPlainText('"')
            else:
                self.insertPlainText('""')
                cursor = self.textCursor()
                cursor.movePosition(QTextCursor.Left)
                self.setTextCursor(cursor)
            self._update_completer()
            return
        super().keyPressEvent(event)
        self._update_completer()

    def _unindent_current_line(self):
        cursor = self.textCursor()
        text = cursor.block().text()
        n = 0
        while n < self.INDENT and n < len(text) and text[n] == ' ':
            n += 1
        if n == 0:
            return
        cursor.movePosition(QTextCursor.StartOfBlock)
        cursor.movePosition(QTextCursor.Right, QTextCursor.KeepAnchor, n)
        cursor.removeSelectedText()


# =============================================================
# 嵌入用的页面组件
# =============================================================
class VNDslEditorPage(QWidget):
    def __init__(self, file_path=None, main_win=None,
                 parse_fn=None, compile_fn=None, parser_name="内嵌解析器"):
        super().__init__()
        self.main_win = main_win
        self.current_path = file_path
        self._parse_fn = parse_fn or _parse_dsl
        self._compile_fn = compile_fn or _compile_dsl
        self._parser_name = parser_name
        self._theme = "light"
        self._modified = False

        self._build_ui()
        self._build_toolbar()

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(400)
        self._timer.timeout.connect(self._realtime_parse)
        self.editor.textChanged.connect(self._on_text_changed)

        if file_path and os.path.isfile(file_path):
            self._load_file(file_path)
        self._realtime_parse()

    # ---------- UI ----------
    def _build_ui(self):
        self.editor = VNCodeEditor()
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setFont(make_editor_font())

        splitter = QSplitter(Qt.Horizontal)
        splitter.addWidget(self.editor)
        splitter.addWidget(self.output)
        splitter.setSizes([700, 450])
        splitter.setChildrenCollapsible(False)

        self.status_label = QLabel("就绪")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        self.toolbar = QWidget()
        root.addWidget(self.toolbar)
        line = QFrame()
        line.setFrameShape(QFrame.HLine)
        line.setFrameShadow(QFrame.Sunken)
        root.addWidget(line)
        root.addWidget(splitter, 1)
        root.addWidget(self.status_label)

    def _build_toolbar(self):
        h = QHBoxLayout(self.toolbar)
        h.setContentsMargins(6, 4, 6, 4)
        h.setSpacing(6)

        self.btn_open = QPushButton("打开")
        self.btn_save = QPushButton("保存")
        self.btn_save_as = QPushButton("另存为")
        self.btn_parse = QPushButton("解析 (F5)")

        self.btn_open.clicked.connect(self.open_file)
        self.btn_save.clicked.connect(self.save_file)
        self.btn_save_as.clicked.connect(self.save_file_as)
        self.btn_parse.clicked.connect(self._manual_parse)

        for b in (self.btn_open, self.btn_save, self.btn_save_as, self.btn_parse):
            b.setCursor(Qt.PointingHandCursor)
            b.setFixedHeight(26)
            h.addWidget(b)

        h.addStretch()
        self.parser_label = QLabel(f"解析器：{self._parser_name}")
        h.addWidget(self.parser_label)

        from PySide6.QtGui import QShortcut, QKeySequence
        QShortcut(QKeySequence("F5"), self, activated=self._manual_parse)
        QShortcut(QKeySequence.Save, self, activated=self.save_file)

    # ---------- 主题 ----------
    def set_theme(self, theme):
        if theme not in COLORS:
            theme = "light"
        self._theme = theme
        c = COLORS[theme]
        self.editor.set_theme(theme)
        self.output.setStyleSheet(f"""
            QPlainTextEdit {{
                background-color: {c['out_bg']};
                color: {c['fg']};
                border: none;
            }}
        """)

    # ---------- 文件 ----------
    def _load_file(self, path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                self.editor.setPlainText(f.read())
            self.editor.document().setModified(False)
            self._modified = False
            self.current_path = path
            self._set_status(f"已打开 {os.path.basename(path)}")
        except Exception as e:
            QMessageBox.critical(self, "打开失败", str(e))

    def open_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "打开 VN 脚本", "",
            "VN 脚本 (*.sty);;所有文件 (*)")
        if path:
            self._load_file(path)

    def save_file(self):
        if not self.current_path:
            self.save_file_as()
            return
        try:
            with open(self.current_path, "w", encoding="utf-8") as f:
                f.write(self.editor.toPlainText())
            self.editor.document().setModified(False)
            self._modified = False
            self._set_status(f"已保存 {os.path.basename(self.current_path)}")
        except Exception as e:
            QMessageBox.critical(self, "保存失败", str(e))

    def save_file_as(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "另存为", self.current_path or "untitled.sty",
            "VN 脚本 (*.sty);;所有文件 (*)")
        if not path:
            return
        self.current_path = path
        self.save_file()

    # ---------- 解析 ----------
    def _on_text_changed(self):
        if not self.editor.document().isModified():
            self.editor.document().setModified(True)
        self._modified = True
        self._timer.start()

    def _manual_parse(self):
        self._parse(show_ok=True)

    def _realtime_parse(self):
        self._parse(show_ok=False)

    def _parse(self, show_ok=False):
        src = self.editor.toPlainText()
        try:
            parsed = self._parse_fn(src)
            result = self._compile_fn(parsed)
            self.output.setPlainText(json.dumps(result, ensure_ascii=False, indent=2))
            self.editor.set_error_lines([])
            if show_ok:
                self._set_status("解析成功")
        except SyntaxError as e:
            msg = str(e)
            m = re.search(r'第\s*(\d+)\s*行', msg)
            self.editor.set_error_lines([int(m.group(1))] if m else [])
            self.output.setPlainText(f"解析错误：\n{msg}")
            self._set_status("解析错误")
        except Exception:
            self.editor.set_error_lines([])
            self.output.setPlainText("运行时错误：\n\n" + traceback.format_exc())
            self._set_status("运行时错误")

    def _set_status(self, text, timeout_ms=0):
        self.status_label.setText(text)

    # ---------- 给 MainEditorWindow.on_tab_close 用 ----------
    def can_switch_out(self):
        if not self._modified:
            return True
        ret = QMessageBox.question(
            self, "未保存",
            f"{os.path.basename(self.current_path or '未命名')} 有未保存修改，是否保存？",
            QMessageBox.Save | QMessageBox.Discard | QMessageBox.Cancel,
        )
        if ret == QMessageBox.Save:
            self.save_file()
            return not self._modified
        if ret == QMessageBox.Discard:
            return True
        return False