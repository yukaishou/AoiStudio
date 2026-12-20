# sty_paser.py
"""
视觉小说脚本解析器（修复版）

支持语法：
    say:
        name: "名字"
        text: "台词"
        voice: file:xxx/语音.mp3
        script: file:xxx/演出脚本.cfg
    options:
        "动作A": if affection char_name <= 60:
            script: cmd:affection char_name add 1
            goto: file:xxx/xxx.sty
        "动作B":
            goto: id:example1

值的解析规则：
    "..."         -> 字符串（支持 \\n \\t \\r \\" \\\\ 转义）
    file:path     -> {"file": "path"}
    cmd:command   -> {"cmd": "command"}
    id:xxx        -> {"id": "xxx"}
    其他          -> 原样字符串

condition 字段：
    只剥掉语法性的结尾冒号（如果有），其余内容原样保留，不做任何语义解析。
"""

import re


class ScriptParser:
    def __init__(self, source: str):
        self.lines = self._tokenize(source)
        self.pos = 0

    # ---------- 词法 ----------
    def _tokenize(self, source):
        """把源码变成 [(indent, content, lineno), ...]"""
        lines = []
        for lineno, raw in enumerate(source.splitlines(), 1):
            stripped = raw.strip()
            if not stripped or stripped.startswith('#'):
                continue
            indent = len(raw) - len(raw.lstrip(' '))
            lines.append((indent, stripped, lineno))
        return lines

    # ---------- 顶层 ----------
    def parse(self):
        result = []
        while self.pos < len(self.lines):
            indent, content, lineno = self.lines[self.pos]
            if indent != 0:
                raise SyntaxError(f"第 {lineno} 行：顶层语句不能缩进")
            result.append(self._parse_top_statement())
        return result

    def _parse_top_statement(self):
        indent, content, lineno = self.lines[self.pos]
        self.pos += 1
        if not content.endswith(':'):
            raise SyntaxError(f"第 {lineno} 行：期望块头（以 ':' 结尾）：{content}")
        head = content[:-1].strip()
        if head == 'say':
            return self._parse_say(lineno)
        if head == 'options':
            return self._parse_options(lineno)
        raise SyntaxError(f"第 {lineno} 行：未知块 '{head}'")

    # ---------- say ----------
    def _parse_say(self, lineno):
        node = {"type": "say", "lineno": lineno}
        for key, val, ln in self._iter_kv_block(self.lines[self.pos - 1][0]):
            node[key] = self._parse_value(val, ln)
        return node

    # ---------- options ----------
    def _parse_options(self, lineno):
        node = {"type": "options", "lineno": lineno, "options": []}
        parent_indent = self.lines[self.pos - 1][0]

        if self.pos >= len(self.lines):
            return node
        child_indent = self.lines[self.pos][0]
        if child_indent <= parent_indent:
            return node

        while self.pos < len(self.lines):
            indent, content, ln = self.lines[self.pos]
            if indent < child_indent:
                break
            if indent > child_indent:
                raise SyntaxError(f"第 {ln} 行：缩进不一致")
            self.pos += 1
            node["options"].append(self._parse_option(content, child_indent, ln))
        return node

    def _parse_option(self, content, indent, lineno):
        # 标签可用引号也可裸写： "A选项":  /  A选项:
        if content.startswith('"'):
            label, rest = self._read_quoted(content, lineno)
            rest = rest.lstrip()
            if not rest.startswith(':'):
                raise SyntaxError(f"第 {lineno} 行：标签后缺少 ':'")
            rest = rest[1:].strip()
        else:
            label, sep, rest = content.partition(':')
            if not sep:
                raise SyntaxError(f"第 {lineno} 行：选项必须以标签开头并以 ':' 分隔：{content}")
            label = label.strip()
            rest = rest.strip()
            if not label:
                raise SyntaxError(f"第 {lineno} 行：选项标签不能为空")

        option = {"label": label, "lineno": lineno}
        if rest:
            if not rest.startswith('if '):
                raise SyntaxError(f"第 {lineno} 行：标签后只能跟 'if <条件>:'：{rest}")
            cond = rest[3:].strip()
            if cond.endswith(':'):
                cond = cond[:-1].rstrip()
            option["condition"] = cond

        option["body"] = self._parse_kv_body(indent)
        return option

    def _parse_kv_body(self, parent_indent):
        body = {}
        for key, val, ln in self._iter_kv_block(parent_indent):
            body[key] = self._parse_value(val, ln)
        return body

    # ---------- 通用块迭代 ----------
    def _iter_kv_block(self, parent_indent):
        """迭代缩进大于 parent_indent 的 'key: value' 子行"""
        if self.pos >= len(self.lines):
            return
        child_indent = self.lines[self.pos][0]
        if child_indent <= parent_indent:
            return

        while self.pos < len(self.lines):
            indent, content, lineno = self.lines[self.pos]
            if indent < child_indent:
                break
            if indent > child_indent:
                raise SyntaxError(f"第 {lineno} 行：缩进不一致")
            self.pos += 1
            if ':' not in content:
                raise SyntaxError(f"第 {lineno} 行：期望 'key: value'：{content}")
            key, _, val = content.partition(':')
            yield key.strip(), val.strip(), lineno

    # ---------- 值解析 ----------
    def _parse_value(self, val, lineno):
        if val == '':
            return None
        if val.startswith('"'):
            text, rest = self._read_quoted(val, lineno)
            if rest.strip():
                raise SyntaxError(f"第 {lineno} 行：字符串后有多余内容：{rest}")
            return text
        # 关键修复：新增 id 前缀，与 compile_to_json 的约定对齐
        m = re.match(r'^(file|cmd|id):(.*)$', val)
        if m:
            return {m.group(1): m.group(2)}
        return val

    def _read_quoted(self, s, lineno):
        """读取 s 开头的带引号字符串，返回 (内容, 剩余串)"""
        assert s.startswith('"')
        out, i = [], 1
        while i < len(s):
            c = s[i]
            if c == '\\' and i + 1 < len(s):
                nxt = s[i + 1]
                out.append({'n': '\n', 't': '\t', 'r': '\r',
                            '"': '"', '\\': '\\'}.get(nxt, nxt))
                i += 2
            elif c == '"':
                return ''.join(out), s[i + 1:]
            else:
                out.append(c)
                i += 1
        raise SyntaxError(f"第 {lineno} 行：字符串未闭合")


# ---------- 便捷入口 ----------
def parse(source: str):
    return ScriptParser(source).parse()


def _ref(value, default="", prefer=("file", "cmd", "id")):
    """把 parse 出的值统一成带前缀的字符串，永不抛 AttributeError。
    dict -> 按 prefer 顺序取第一个存在的键，拼成 'key:value'
    str  -> 原样返回（没有已知前缀的用户值）
    其他 -> default
    """
    if isinstance(value, dict):
        for key in prefer:
            if key in value:
                return f"{key}:{value[key]}"
        return default
    if isinstance(value, str):
        return value if value else default
    return default


def _file_ref(value, default="None"):
    """say 块的 voice/script：只认 file，兼容旧的 'None' 占位。"""
    if isinstance(value, dict) and "file" in value:
        return "file:" + value["file"]
    return default


def compile_to_json(ic_source=None, dialogue_id=""):
    if ic_source is None:
        ic_source = []
    dialogue = {
        "id": f"{dialogue_id}",
        "dialogs": []
    }

    for i in ic_source:
        line_is_on_options = (i["type"] == "options")
        options = []

        name = i.get("name", "")
        text = i.get("text", "")
        voice = _file_ref(i.get("voice"))
        script = _file_ref(i.get("script"))

        if line_is_on_options:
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
                "speaker": name,
                "text": text,
                "voice": voice,
                "script": script,
                "options": options,
            })

    return dialogue


if __name__ == '__main__':
    import json

    sample = '''
say:
    name: ""
    text: "测试DSL是否可以奏效"
options:
    "A选项": if affection: Mario == 0
        goto: id:example1
        script: cmd:switch bgm file:bgms/LevelOver3.wav 0.01
    "B选项":
        goto: file:dialogs/Yukimura_Chieri/001.json
        script: cmd:add flag yes
'''

    parsed = parse(sample)
    print(json.dumps(parsed, ensure_ascii=False, indent=4))
    print()
    print(json.dumps(compile_to_json(parsed), ensure_ascii=False, indent=4))