# -*- coding: utf-8 -*-
"""
editor_scene_graph.py
剧本总览图（DAG 可视化视图）【修复版：环安全、消除文字残影、鼠标锚点缩放、搜索联动边高亮】
  - 将项目所有剧本 JSON 文件画为 DAG（节点=剧本、边=跳转）
  - 数据源：
      1) config/dialog.json 的 startFrom 字段 -> 入口引用
      2) config/dialog_index.json             -> id -> 相对 res/ 路径
      3) res/dialogs/ 下所有 .json            -> 全部剧本节点（含孤岛）
  - 路径规范（与 tool_id_builder / 剧本编辑器一致）：
      "file:xxx/yyy.json" -> 相对 project/res/ 的剧本路径
      "id:xxx"            -> 查 dialog_index.json
  - 右键菜单：打开剧本 / 在资源管理器定位 / 复制路径 / 跳转
  - 顶部搜索：按文件名 / 台词 / 说话人过滤
  - 不引入任何第三方 graph 库，全部使用 PySide6 内置 QPainter
"""
import hashlib
import heapq
import json
import os
import subprocess
import sys
import traceback
from collections import deque

from PySide6.QtCore import QRectF, Qt, QPoint, QPointF
from PySide6.QtGui import (
    QBrush, QColor, QFont, QPen, QPainterPath, QAction
)
from PySide6.QtWidgets import (
    QApplication,
    QMenu, QMessageBox, QWidget, QHBoxLayout, QVBoxLayout, QLineEdit,
    QLabel, QPushButton,
    QGraphicsView, QGraphicsScene,
)


# ============================== 样式常量 ==============================
NODE_W = 220.0
NODE_H = 56.0
NODE_GAP_Y = 40.0
LAYER_GAP_X = 380.0

FG_COLOR_DARK = QColor(20, 20, 20)

NODE_NORMAL      = QColor(110, 145, 195)
NODE_NORMAL_BD   = QColor(60, 95, 150)
NODE_ROOT        = QColor(80, 175, 110)
NODE_ROOT_BD     = QColor(40, 130, 70)
NODE_ISLAND      = QColor(200, 200, 205)
NODE_ISLAND_BD   = QColor(140, 140, 145)
NODE_HL          = QColor(255, 205, 90)
NODE_HL_BD       = QColor(220, 160, 30)
NODE_CYCLE       = QColor(220, 110, 110)
NODE_CYCLE_BD    = QColor(170, 60, 60)

EDGE_CHOICE      = QColor(95, 130, 200)
EDGE_AUTO        = QColor(175, 175, 180)
EDGE_ORPHAN      = QColor(210, 90, 90)
EDGE_HL          = QColor(80, 160, 100)
EDGE_CYCLE       = QColor(230, 100, 100)


# ============================== 图数据模型 ==============================
class DialogNode:
    """节点 = 一个剧本 JSON 文件"""
    __slots__ = ("node_id", "rel_path", "label", "is_root", "is_orphan", "in_cycle",
                 "graph_item", "tooltip", "island_refs", "x", "y",
                 "_title_item", "_sub_item", "_warn_item")

    def __init__(self, node_id, rel_path, label, is_root=False, is_orphan=False):
        self.node_id = node_id
        self.rel_path = rel_path        # 相对 project/res/ 的正斜杠路径
        self.label = label              # 显示名称（文件名）
        self.is_root = is_root
        self.is_orphan = is_orphan
        self.in_cycle = False
        self.x = 0.0
        self.y = 0.0
        self.graph_item = None
        self.tooltip = ""
        self.island_refs = []           # 该节点上不可解析的 next_dialog 引用
        self._title_item = None
        self._sub_item = None
        self._warn_item = None


class DialogEdge:
    """边 = 一个 option.next_dialog 跳转"""
    __slots__ = ("edge_id", "src", "dst", "is_choice", "label",
                 "raw_ref", "graph_item", "text_item", "bg_item",
                 "out_ord", "in_ord", "out_total", "in_total")

    def __init__(self, edge_id, src, dst, is_choice=False, label="", raw_ref=""):
        self.edge_id = edge_id
        self.src = src
        self.dst = dst                  # 可能 None（断链）
        self.is_choice = is_choice
        self.label = label
        self.raw_ref = raw_ref
        self.graph_item = None
        self.text_item = None
        self.bg_item = None
        # 锚点排序（布局时填充）：
        #   out_ord : 在 src 节点所有出边里的序号（断链放最后），1 起
        #   in_ord  : 在 dst 节点所有入边里的序号，1 起
        #   out_total : src 出边总数（含断链）
        #   in_total  : dst 入边总数
        self.out_ord = 1
        self.in_ord = 1
        self.out_total = 1
        self.in_total = 1


# ============================== 路径小工具 ==============================
def _node_id_for(rel_path):
    return hashlib.md5(rel_path.encode("utf-8")).hexdigest()[:12]


def _edge_id_for(src_id, raw_ref, idx):
    return hashlib.md5(
        ("{}|{}|{}".format(src_id, raw_ref, idx)).encode("utf-8")
    ).hexdigest()[:12]


def _strip_prefix(p):
    """去 file:/id: 前缀、反斜杠转正斜杠、trim、None/空 -> None"""
    if not p:
        return None
    s = str(p).strip()
    if s in ("None", "null", ""):
        return None
    s = s.replace("\\", "/")
    if s.startswith("file:"):
        s = s[len("file:"):]
    return s.strip()


def _abs_to_rel_res(abs_path, base_res):
    """abs -> 相对 base_res 的正斜杠路径，越界返回 None"""
    if not abs_path:
        return None
    base = os.path.abspath(base_res)
    ap = os.path.abspath(abs_path)
    if ap != base and not ap.startswith(base + os.sep):
        return None
    rel = os.path.relpath(ap, base).replace("\\", "/")
    if rel.lower() in ("", "res", "./"):
        return None
    return rel


# ============================== 图构建器 ==============================
class SceneGraphBuilder:
    """扫项目文件 + 解析跳转关系生成 DAG"""

    def __init__(self, project_path):
        self.project_path = os.path.abspath(project_path)
        self.res_dir = os.path.join(self.project_path, "res")
        self.index = self._load_index()
        self.nodes = {}          # node_id -> DialogNode
        self.edges = []          # List[DialogEdge]
        self.rel2id = {}         # rel -> node_id

    # ---------- 基础 ----------
    def _load_index(self):
        ip = os.path.join(self.project_path, "config", "dialog_index.json")
        if not os.path.exists(ip):
            return {}
        try:
            with open(ip, "r", encoding="utf-8") as f:
                raw = json.load(f)
            return {str(k): str(v).replace("\\", "/") for k, v in raw.items()}
        except Exception as e:
            print("[SceneGraph] 不能读 dialog_index.json:", e)
            return {}

    def _abs_for(self, rel):
        return os.path.join(self.res_dir, rel.replace("/", os.sep))

    def _safe_json(self, abs_path):
        """多编码容错读取 JSON"""
        try:
            with open(abs_path, "rb") as fp:
                raw = fp.read()
        except Exception:
            return None
        for enc in ("utf-8-sig", "utf-8", "gbk"):
            try:
                return json.loads(raw.decode(enc))
            except Exception:
                continue
        try:
            return json.loads(raw.decode("utf-8", errors="replace"))
        except Exception as e:
            print("[SceneGraph] JSON 解析失败 {}: {}".format(abs_path, e))
            return None

    def _ensure_node(self, rel, is_root=False):
        if rel in self.rel2id:
            nid = self.rel2id[rel]
            n = self.nodes.get(nid)
            if n is None:
                n = DialogNode(nid, rel, rel.split("/")[-1], is_root=is_root)
                self.nodes[nid] = n
            if is_root:
                n.is_root = True
            return n
        nid = _node_id_for(rel)
        n = DialogNode(nid, rel, rel.split("/")[-1], is_root=is_root)
        self.nodes[nid] = n
        self.rel2id[rel] = nid
        self._fill_tooltip(n)
        return n

    def _fill_tooltip(self, node):
        ap = self._abs_for(node.rel_path)
        data = self._safe_json(ap)
        if not isinstance(data, dict):
            node.tooltip = "剧本: " + node.label + "\n（外部未能解析）"
            return
        ds = data.get("dialogs", [])
        if not isinstance(ds, list):
            ds = []
        speakers = set()
        for d in ds:
            if not isinstance(d, dict):
                continue
            sp = d.get("speaker") or ""
            if sp and sp not in ("None", "null"):
                speakers.add(sp)
        preview = ""
        if ds and isinstance(ds[0], dict):
            d0 = ds[0]
            preview = (d0.get("speaker") or "") + ": " + (d0.get("text") or "")[:30]
        head = "剧本 ID: {}\n文件: {}\n".format(data.get("id") or "", node.rel_path)
        if speakers:
            head += "出场: " + ", ".join(sorted(speakers)) + "\n"
        if preview:
            head += "开场: " + preview
        node.tooltip = head

    def _scan_all_dialogs(self):
        """扫 res/ 下所有 dialogs/... 有效剧本 JSON，全部注册为节点"""
        base = self.res_dir
        if not os.path.isdir(base):
            return
        for dirpath, _, filenames in os.walk(base):
            for fn in filenames:
                if not fn.lower().endswith(".json"):
                    continue
                ap = os.path.join(dirpath, fn)
                rel = _abs_to_rel_res(ap, self.res_dir)
                if not rel:
                    continue
                if not rel.lower().startswith("dialogs"):
                    continue
                data = self._safe_json(ap)
                if not isinstance(data, dict) or "dialogs" not in data:
                    continue
                if rel not in self.rel2id:
                    self._ensure_node(rel)

    def _resolve_ref(self, ref):
        """解一个 next_dialog/startFrom 引用 -> 相对 res/ 路径，失败返 None"""
        if not ref:
            return None
        s = str(ref).strip()
        if s in ("None", "null", ""):
            return None
        s = s.replace("\\", "/")
        if s.startswith("id:"):
            sid = s[len("id:"):].strip()
            r = self.index.get(sid)
            if not r:
                return None
            r = r.strip()
            if r.lower().startswith("res/"):
                r = r[len("res/"):]
            return r or None
        if s.startswith("file:"):
            p = s[len("file:"):].strip()
            if p.lower().startswith("res/"):
                p = p[len("res/"):]
            return p or None
        # 裸路径
        p = s.strip()
        if p.lower().startswith("res/"):
            p = p[len("res/"):]
        return p or None

    # ---------- 主流程 ----------
    def build(self, root_ref=None):
        """构建 DAG。返回 (nodes, edges)"""
        self._scan_all_dialogs()

        # 1) 解析根
        root_rel = None
        if root_ref:
            root_rel = self._resolve_ref(root_ref)
            if root_rel is None:
                ap = os.path.abspath(root_ref)
                if os.path.exists(ap):
                    root_rel = _abs_to_rel_res(ap, self.res_dir)
        if not root_rel:
            dj = os.path.join(self.project_path, "config", "dialog.json")
            d = self._safe_json(dj)
            if isinstance(d, dict) and d.get("startFrom"):
                root_rel = self._resolve_ref(d["startFrom"])
        if not root_rel and self.nodes:
            root_rel = next(iter(self.nodes.values())).rel_path

        if not root_rel:
            return self.nodes, self.edges

        # 2) BFS 从根可达
        visited = set()
        queue = [root_rel]
        self._ensure_node(root_rel, is_root=True)
        while queue:
            cur = queue.pop(0)
            if cur in visited:
                continue
            visited.add(cur)
            self._visit(cur, queue)

        # 3) 标记孤岛
        for nid, n in self.nodes.items():
            if n.rel_path not in visited and not n.is_root:
                n.is_orphan = True
        # 4) 边锚点排序：每个 src 的出边（断链统一放最后），每个 dst 的入边按 src 路径序
        self._compute_edge_ords()
        return self.nodes, self.edges

    def _compute_edge_ords(self):
        """给每条边分配 out_ord/in_ord/out_total/in_total。
        断链（dst=None）在该 src 的"非断链出边"之后统一放在一起。
        入边按 (src.rel_path) 稳定排序，避免同 dst 多边重叠。
        """
        from collections import defaultdict
        out_groups = defaultdict(list)
        in_groups = defaultdict(list)
        for e in self.edges:
            out_groups[e.src.node_id].append(e)
            if e.dst is not None:
                in_groups[e.dst.node_id].append(e)
        # 出边：非断链按 edges 自然顺序（= dialog 顺序），断链放最后
        for snid, lst in out_groups.items():
            normal = [e for e in lst if e.dst is not None]
            broken = [e for e in lst if e.dst is None]
            ordered = normal + broken
            total = len(ordered)
            for i, e in enumerate(ordered):
                e.out_ord = i + 1
                e.out_total = total
        # 入边：按 (src.rel_path, edge创建序) 稳定排序，保证同 dst 的多 incoming 不分乱
        for dnode, lst in in_groups.items():
            lst_sorted = sorted(
                lst,
                key=lambda e: (e.src.rel_path.lower(), e.edge_id),
            )
            total = len(lst_sorted)
            for i, e in enumerate(lst_sorted):
                e.in_ord = i + 1
                e.in_total = total

    def _visit(self, cur_rel, queue):
        ap = self._abs_for(cur_rel)
        data = self._safe_json(ap)
        if not isinstance(data, dict):
            return
        src = self._ensure_node(cur_rel)
        ds = data.get("dialogs", [])
        if not isinstance(ds, list):
            return
        for di, d in enumerate(ds):
            if not isinstance(d, dict):
                continue
            opts = d.get("options") or []
            if not isinstance(opts, list):
                opts = []
            for oi, opt in enumerate(opts):
                if not isinstance(opt, dict):
                    continue
                nd = opt.get("next_dialog") or ""
                if not nd or nd in ("None", "null"):
                    continue
                nd = str(nd).strip()
                eid = _edge_id_for(src.node_id, nd, di * 100 + oi)
                # 避免重复边
                for e in self.edges:
                    if e.edge_id == eid:
                        break
                else:
                    label = (opt.get("text") or "").strip()
                    cond = opt.get("condition")
                    if cond and str(cond) not in ("None", "null", ""):
                        cond_s = str(cond).strip()
                        if cond_s:
                            label = (label + "  [" + cond_s + "]") if label else "[" + cond_s + "]"
                    dst_rel = self._resolve_ref(nd)
                    if dst_rel is not None:
                        dst = self._ensure_node(dst_rel)
                        e = DialogEdge(eid, src, dst, True, label, nd)
                    else:
                        e = DialogEdge(eid, src, None, True, label, nd)
                        src.island_refs.append(nd)
                    self.edges.append(e)
                    if dst_rel is not None:
                        queue.append(dst_rel)


# ============================== 布局【Kahn拓扑分层，支持环】 ==============================
class SceneGraphLayout:
    """
    Kahn拓扑分层布局，解决原DFS递归爆栈（剧本环）
    - 环内节点标记 in_cycle
    - 同层节点按流程到达顺序（拓扑序）排序
    - 孤岛独立层
    """
    def __init__(self, nodes, edges):
        self.nodes = nodes
        self.edges = edges

    def compute(self):
        adj = {nid: set() for nid in self.nodes}
        reverse_adj = {nid: set() for nid in self.nodes}
        in_deg = {nid: 0 for nid in self.nodes}
        for e in self.edges:
            if e.dst is not None:
                sn = e.src.node_id
                dn = e.dst.node_id
                adj[sn].add(dn)
                reverse_adj[dn].add(sn)
                in_deg[dn] += 1

        root = None
        for n in self.nodes.values():
            if n.is_root:
                root = n.node_id
                break
        if root is None and self.nodes:
            root = min(self.nodes.keys())

        # Kahn 拓扑排序：优先从 root 展开，其次按 rel_path 稳定排序，保证流程到达顺序确定
        in_path_rank = {
            nid: (
                self.nodes[nid].rel_path.lower().count("/"),
                self.nodes[nid].rel_path.lower(),
            )
            for nid in self.nodes
        }

        def _base_rank(nid):
            return in_path_rank[nid]

        has_real_root = False
        for n in self.nodes.values():
            if n.is_root:
                has_real_root = True
                break

        zero_ready = []
        if root is not None and in_deg.get(root, 0) == 0:
            heapq.heappush(zero_ready, (root, (0, in_path_rank[root], 0)))
        for nid, deg in in_deg.items():
            if deg == 0 and nid != root:
                # 有实际 root 时，先把非 root 的零入度节点推后；无 root 保持路径稳定序
                rank_level = 1 if (has_real_root and in_deg.get(root, 0) == 0) else 0
                heapq.heappush(zero_ready, (nid, (rank_level, in_path_rank[nid], 1)))

        deg_copy = in_deg.copy()
        topo_order = []
        while zero_ready:
            u, _ = heapq.heappop(zero_ready)
            topo_order.append(u)
            for v in sorted(adj[u], key=_base_rank):
                deg_copy[v] -= 1
                if deg_copy[v] == 0:
                    heapq.heappush(zero_ready, (v, (0, in_path_rank[v], 2)))
        # 剩余节点 = 环内节点
        cycle_nodes = set(self.nodes.keys()) - set(topo_order)
        for cid in cycle_nodes:
            self.nodes[cid].in_cycle = True

        # 流程到达顺序映射（用于同层排序）
        topo_index = {nid: i for i, nid in enumerate(topo_order)}
        _cycle_sort_index = 0

        def _topo_sort_key(nid):
            if nid in topo_index:
                return (0, topo_index[nid])
            nonlocal _cycle_sort_index
            _cycle_sort_index += 1
            return (1, _cycle_sort_index)

        # 分配layer：BFS从root
        layer = {}
        for nid in self.nodes:
            layer[nid] = 0
        visited = set()
        q = deque([root])
        visited.add(root)
        while q:
            u = q.popleft()
            for v in adj[u]:
                if v not in visited:
                    layer[v] = layer[u] + 1
                    visited.add(v)
                    q.append(v)
        # 环节点统一放到最大layer+1
        max_l = max(layer.values()) if layer else 0
        for cid in cycle_nodes:
            layer[cid] = max_l + 1

        by_layer = {}
        for nid, d in layer.items():
            by_layer.setdefault(d, []).append(nid)
        for d in by_layer:
            by_layer[d].sort(key=_topo_sort_key)

        for d in sorted(by_layer):
            nids = by_layer[d]
            total_h = len(nids) * NODE_H + (len(nids) - 1) * NODE_GAP_Y
            y0 = -total_h / 2.0
            x = d * LAYER_GAP_X
            for i, nid in enumerate(nids):
                n = self.nodes[nid]
                n.x = x
                n.y = y0 + i * (NODE_H + NODE_GAP_Y)

        # 孤岛追加
        islands = [nid for nid, n in self.nodes.items() if n.is_orphan]
        if islands:
            islands.sort(key=_topo_sort_key)
            isl_layer = max(by_layer.keys()) + 2 if by_layer else 1
            max_y = max((n.y + NODE_H for n in self.nodes.values()), default=0)
            y_cursor = max_y + 120.0
            total_h = len(islands) * NODE_H + (len(islands) - 1) * NODE_GAP_Y
            y0 = -total_h / 2.0
            x = isl_layer * LAYER_GAP_X
            for i, nid in enumerate(islands):
                n = self.nodes[nid]
                n.x = x
                n.y = y_cursor + y0 + i * (NODE_H + NODE_GAP_Y)

        xs = [n.x for n in self.nodes.values()]
        ys = [n.y for n in self.nodes.values()]
        if xs:
            return QRectF(min(xs) - 40, min(ys) - 40,
                          max(xs) - min(xs) + NODE_W + 80,
                          max(ys) - min(ys) + NODE_H + 80)
        return QRectF(0, 0, 100, 100)


# ============================== 视图 ==============================
class _SceneGraphGraphicsView(QGraphicsView):
    """
    QGraphicsView 子类：
      - 滚轮缩放【鼠标锚点】/ 右键菜单 hook / 中键平移
      - 左键选中节点后可拖动（拖动时 live 重画所有边）
      - 双击边标签文本 -> 弹出输入框修改 option 文字
    """
    _SCALE_STEP = 1.15

    def __init__(self, scene, owner):
        super().__init__(scene)
        self.owner = owner
        self._dragging_node = None     # 当前拖动的 DialogNode
        self._drag_last_pos = None     # 上次 scene 坐标
        self._panning = False
        self._pan_last_view = None
        self.setDragMode(QGraphicsView.NoDrag)

    # ---------- 缩放【鼠标位置为锚点】 ----------
    def wheelEvent(self, ev):
        step = self._SCALE_STEP
        factor = step if ev.angleDelta().y() > 0 else 1.0 / step
        mouse_scene_pos = self.mapToScene(ev.position().toPoint())
        self.scale(factor, factor)
        new_mouse_scene_pos = self.mapToScene(ev.position().toPoint())
        delta = new_mouse_scene_pos - mouse_scene_pos
        self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() + delta.x())
        self.verticalScrollBar().setValue(self.verticalScrollBar().value() + delta.y())

    def contextMenuEvent(self, ev):
        hook = getattr(self.owner, "_on_view_rmb", None)
        if callable(hook):
            hook(ev)
            return
        super().contextMenuEvent(ev)

    # ---------- 节点拖拽 / 中键平移 ----------
    def mousePressEvent(self, ev):
        if ev.button() == Qt.MiddleButton:
            self._panning = True
            self._pan_last_view = ev.position().toPoint()
            self.viewport().setCursor(Qt.OpenHandCursor)
            ev.accept()
            return
        if ev.button() == Qt.LeftButton:
            gp = self.mapToScene(ev.pos())
            scene = self.scene()
            item = scene.itemAt(gp, self.transform()) if scene else None
            item = self._find_node_item(item)
            if item is not None:
                d = item.data(0) or {}
                n = d.get("node")
                if n is not None:
                    self._dragging_node = n
                    self._drag_last_pos = QPointF(gp.x(), gp.y())
                    # QGraphicsItem 没有 grab() 之类的 QWidget API，
                    # 纯靠 _dragging_node + ClosedHandCursor 跟踪（mouseMove 已闭环）
                    self.viewport().setCursor(Qt.ClosedHandCursor)
                    ev.accept()
                    return
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._panning:
            cur = ev.position().toPoint()
            delta = cur - self._pan_last_view
            self._pan_last_view = cur
            h = self.verticalScrollBar()
            v = self.horizontalScrollBar()
            v.setValue(v.value() - delta.x())
            h.setValue(h.value() - delta.y())
            ev.accept()
            return
        if self._dragging_node is not None and ev.buttons() & Qt.LeftButton:
            gp = self.mapToScene(ev.pos())
            n = self._dragging_node
            dx = gp.x() - self._drag_last_pos.x()
            dy = gp.y() - self._drag_last_pos.y()
            n.x += dx
            n.y += dy
            self._drag_last_pos = QPointF(gp.x(), gp.y())
            owner = self.owner
            if owner is not None:
                owner._move_node_contents(n)
                owner._rasterize_edges()
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if ev.button() == Qt.MiddleButton and self._panning:
            self._panning = False
            self._pan_last_view = None
            self.viewport().unsetCursor()
            ev.accept()
            return
        if ev.button() == Qt.LeftButton and self._dragging_node is not None:
            self._dragging_node = None
            self._drag_last_pos = None
            self.viewport().unsetCursor()
            ev.accept()
            return
        super().mouseReleaseEvent(ev)

    def mouseDoubleClickEvent(self, ev):
        gp = self.mapToScene(ev.pos())
        scene = self.scene()
        item = scene.itemAt(gp, self.transform()) if scene else None
        d = item.data(0) if item is not None else None
        if d and d.get("kind") == "edge_label":
            owner = self.owner
            if owner is not None:
                owner._edit_edge_label(d.get("edge"))
            ev.accept()
            return
        super().mouseDoubleClickEvent(ev)

    @staticmethod
    def _find_node_item(item):
        """向上递归找到 kind=node 的 item（因为 addText 会覆盖在 path 上面）"""
        while item is not None:
            d = item.data(0) or {}
            if d.get("kind") == "node":
                return item
            item = item.parentItem()
        return None


class SceneGraphView(QWidget):
    """剧本总览图 tab。参数：
    project_path: 项目根目录
    owner: 主编辑器实例（用于右键中跳回剧本编辑器，可为 None）
    root_ref: 入口引用（可为 None 时回退 startFrom）
    """

    def __init__(self, project_path, owner=None, root_ref=None):
        super().__init__()
        self.project_path = os.path.abspath(project_path)
        self.owner = owner
        self.root_ref = root_ref
        self.nodes = {}
        self.edges = []
        self.bounding = None
        self._init_ui()
        self.reload_graph()

    def _res_dir(self):
        return os.path.join(self.project_path, "res")

    def _init_ui(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)
        outer.setSpacing(4)

        # 顶栏
        top = QHBoxLayout()
        top.setSpacing(6)

        lbl_title = QLabel("剧本总览图")
        fnt = lbl_title.font()
        fnt.setBold(True)
        lbl_title.setFont(fnt)

        self.lbl_stats = QLabel("节点:0 边:0")
        self.lbl_stats.setStyleSheet("color:#888;")

        self.edit_search = QLineEdit()
        self.edit_search.setPlaceholderText("按 文件名 / 台词 / 说话人 搜索（回车跳到第1个匹配）")
        self.edit_search.setClearButtonEnabled(True)
        self.edit_search.returnPressed.connect(self._search_jump)

        btn_reload = QPushButton("刷新")
        btn_reload.clicked.connect(self.reload_graph)
        btn_fit = QPushButton("适配视图")
        btn_fit.clicked.connect(self._fit_view)
        btn_clear = QPushButton("清空搜索")
        btn_clear.clicked.connect(self.edit_search.clear)

        lbl_help = QLabel("  左键拖节点 / 中键平移 / 滚轮缩放(鼠标锚点) / 双击边标签改文字 / 右键菜单")
        lbl_help.setStyleSheet("color:#999; font-size:10pt;")

        btn_search = QPushButton("查找")
        btn_search.clicked.connect(self._search_jump)
        btn_search.setStyleSheet("font-weight:bold;")

        top.addWidget(lbl_title)
        top.addSpacing(10)
        top.addWidget(self.lbl_stats)
        top.addSpacing(12)
        top.addWidget(btn_search)
        top.addWidget(self.edit_search, stretch=1)
        top.addSpacing(8)
        top.addWidget(btn_clear)
        top.addWidget(btn_reload)
        top.addWidget(btn_fit)
        top.addWidget(lbl_help)
        outer.addLayout(top)

        # 中央 view
        self.scene = QGraphicsScene(self)
        self.view = _SceneGraphGraphicsView(self.scene, self)
        outer.addWidget(self.view, stretch=1)

    # ---------- 构建 ----------
    def reload_graph(self):
        self.scene.clear()
        try:
            b = SceneGraphBuilder(self.project_path)
            self.nodes, self.edges = b.build(self.root_ref)
            layout = SceneGraphLayout(self.nodes, self.edges)
            self.bounding = layout.compute()
            self._render_edges()
            self._render_nodes()
            self._update_stats()
            self._fit_view()
        except Exception:
            traceback.print_exc()
            QMessageBox.warning(self, "剧本总览图", "构建失败，请查看控制台详细日志")

    def _fit_view(self):
        if self.bounding is None:
            return
        self.view.fitInView(self.bounding, Qt.KeepAspectRatio)

    # ---------- 边渲染（可重绘以支持拖拽） ----------
    def _rasterize_edges(self):
        """清掉已有 graph_item/text_item/bg_item，按节点当前 x/y 重画。【修复残影】"""
        import math
        for e in self.edges:
            if e.graph_item is not None:
                self.scene.removeItem(e.graph_item)
                e.graph_item = None
            if e.text_item is not None:
                self.scene.removeItem(e.text_item)
                e.text_item = None
            if e.bg_item is not None:
                self.scene.removeItem(e.bg_item)
                e.bg_item = None
            if e.dst is None:
                # 断链：从 src 节点 下方 垂直下行（单独挂在该选项的下方）
                if e.src is None:
                    continue
                cx = e.src.x + NODE_W / 2.0 + (e.out_ord - 0.5) * (NODE_W / max(e.out_total, 1))
                # 起点在节点底部
                sy_bot = e.src.y + NODE_H
                path = QPainterPath()
                path.moveTo(cx, sy_bot)
                path.lineTo(cx, sy_bot + 28)
                path.lineTo(cx - 18, sy_bot + 42)
                path.moveTo(cx, sy_bot + 28)
                path.lineTo(cx + 18, sy_bot + 42)
                item = self.scene.addPath(path)
                item.setPen(QPen(EDGE_ORPHAN, 1.6, Qt.DashLine))
                item.setAcceptHoverEvents(True)
                item.setToolTip("引用指向空:\n{} \n  选项: {}".format(e.raw_ref, e.label or "(无)"))
                item.setData(0, {"kind": "edge", "edge": e})
                e.graph_item = item
                # 断链标签：挂在该竖线下方
                if e.label:
                    t = e.label if len(e.label) <= 20 else e.label[:19] + "…"
                    fnt = QFont("微软雅黑", 10, QFont.DemiBold)
                    _p0 = self.scene.addText(t)
                    _p0.setFont(fnt)
                    pw = _p0.boundingRect().width() + 12.0
                    ph = _p0.boundingRect().height() + 6.0
                    self.scene.removeItem(_p0)
                    bg_path = QPainterPath()
                    bg_path.addRoundedRect(QRectF(cx - pw / 2.0, sy_bot + 46, pw, ph), 5.0, 5.0)
                    bg = self.scene.addPath(bg_path)
                    bg.setBrush(QBrush(QColor(100, 60, 60, 200)))
                    bg.setPen(Qt.NoPen)
                    bg.setZValue(-1)
                    tx = self.scene.addText(t)
                    tx.setFont(fnt)
                    tx.setDefaultTextColor(QColor(255, 255, 255))
                    tw = tx.boundingRect().width()
                    th = tx.boundingRect().height()
                    tx.setPos(cx - tw / 2.0, sy_bot + 46 + (ph - th) / 2.0)
                    tx.setAcceptHoverEvents(True)
                    tx.setData(0, {"kind": "edge_label", "edge": e})
                    tx.setToolTip("源: {}\n断链引用: {}\n选项: {}".format(
                        e.src.rel_path, e.raw_ref, e.label or "(无)"))
                    e.text_item = tx
                    e.bg_item = bg
                continue
            # 正常边：src 右边界 第 out_ord 槽位 → dst 左边界 第 in_ord 槽位
            p0x = e.src.x + NODE_W
            p0y = e.src.y + (e.out_ord - 0.5) * (NODE_H / max(e.out_total, 1))
            p1x = e.dst.x - 10.0
            p1y = e.dst.y + (e.in_ord - 0.5) * (NODE_H / max(e.in_total, 1))
            # 贝塞尔控制点：左右各拉 40% 横向距离
            dx_half = (p1x - p0x) * 0.4
            c1x, c1y = p0x + dx_half, p0y
            c2x, c2y = p1x - dx_half, p1y
            # 边中段取贝塞尔 t=0.5 的精确位置
            mid_x = (p0x + 3 * c1x + 3 * c2x + p1x) / 8.0
            mid_y = (p0y + 3 * c1y + 3 * c2y + p1y) / 8.0
            path = QPainterPath()
            path.moveTo(p0x, p0y)
            path.cubicTo(QPointF(c1x, c1y), QPointF(c2x, c2y), QPointF(p1x, p1y))
            # 箭头尖端
            ang = math.atan2(p1y - c2y, p1x - c2x)
            Ah = 10.0
            aL = ang + math.pi + 0.35
            aR = ang + math.pi - 0.35
            path.moveTo(p1x, p1y)
            path.lineTo(p1x + Ah * math.cos(aL), p1y + Ah * math.sin(aL))
            path.moveTo(p1x, p1y)
            path.lineTo(p1x + Ah * math.cos(aR), p1y + Ah * math.sin(aR))
            item = self.scene.addPath(path)
            pen = QPen(EDGE_CYCLE if e.src.in_cycle and e.dst.in_cycle else EDGE_CHOICE, 2.0)
            item.setPen(pen)
            item.setAcceptHoverEvents(True)
            tip = "  选项: {}\n  关键: {}\n  src: {}\n  dst: {}".format(
                e.label or "(无)", e.raw_ref or "",
                e.src.rel_path, e.dst.rel_path if e.dst else "(断链)")
            item.setToolTip(tip)
            item.setData(0, {"kind": "edge", "edge": e})
            e.graph_item = item
            if e.label:
                t = e.label if len(e.label) <= 20 else e.label[:19] + "…"
                # QGraphicsTextItem 不支持 background；用"底层 rounded rect 背景 + 上层文字"组合
                fnt = QFont("微软雅黑", 10, QFont.DemiBold)
                _probe = self.scene.addText(t)
                _probe.setFont(fnt)
                w = _probe.boundingRect().width() + 12.0
                h = _probe.boundingRect().height() + 6.0
                self.scene.removeItem(_probe)
                _probe = None
                # QGraphicsScene 无 addRoundedRect API；手动 QPainterPath.addRoundedRect + addPath
                bg_path = QPainterPath()
                bg_path.addRoundedRect(QRectF(mid_x - w / 2.0, mid_y - h / 2.0, w, h), 5.0, 5.0)
                bg = self.scene.addPath(bg_path)
                bg.setBrush(QBrush(QColor(40, 40, 60, 200)))
                bg.setPen(Qt.NoPen)
                bg.setZValue(-1)
                tx = self.scene.addText(t)
                tx.setFont(fnt)
                tx.setDefaultTextColor(QColor(255, 255, 255))
                # 居中到边中段
                tw = tx.boundingRect().width()
                th = tx.boundingRect().height()
                tx.setPos(mid_x - tw / 2.0, mid_y - th / 2.0)
                tx.setAcceptHoverEvents(True)
                tx.setData(0, {"kind": "edge_label", "edge": e})
                e.text_item = tx
                e.bg_item = bg

    def _move_node_contents(self, n):
        """节点拖动：path 重画 + 文字 setPos 跟随。"""
        x, y = n.x, n.y
        if n.graph_item is not None:
            p = QPainterPath()
            p.addRoundedRect(QRectF(x, y, NODE_W, NODE_H), 8, 8)
            n.graph_item.setPath(p)
        if hasattr(n, "_title_item") and n._title_item is not None:
            n._title_item.setPos(x + 10, y + 6)
        if hasattr(n, "_sub_item") and n._sub_item is not None:
            n._sub_item.setPos(x + 10, y + 32)
        if hasattr(n, "_warn_item") and n._warn_item is not None:
            n._warn_item.setPos(x + NODE_W - 115, y + 6)

    def _render_edges(self):
        self._rasterize_edges()

    def _render_nodes(self):
        for nid, n in self.nodes.items():
            self._add_node(n)

    def _add_node(self, n):
        x, y = n.x, n.y
        path = QPainterPath()
        path.addRoundedRect(QRectF(x, y, NODE_W, NODE_H), 8, 8)
        item = self.scene.addPath(path)
        if n.in_cycle:
            item.setBrush(QBrush(NODE_CYCLE))
            item.setPen(QPen(NODE_CYCLE_BD, 2))
        elif n.is_root:
            item.setBrush(QBrush(NODE_ROOT))
            item.setPen(QPen(NODE_ROOT_BD, 2))
        elif n.is_orphan:
            item.setBrush(QBrush(NODE_ISLAND))
            item.setPen(QPen(NODE_ISLAND_BD, 1, Qt.DashLine))
        else:
            item.setBrush(QBrush(NODE_NORMAL))
            item.setPen(QPen(NODE_NORMAL_BD, 1.5))
        item.setAcceptHoverEvents(True)
        item.setToolTip(n.tooltip or ("剧本: " + n.label))
        item.setData(0, {"kind": "node", "nid": n.node_id, "node": n,
                         "abs": os.path.join(self._res_dir(), n.rel_path.replace("/", os.sep))})
        n.graph_item = item

        tf_title = self.scene.addText(n.label)
        tf_title.setPos(x + 10, y + 6)
        tf_title.setFont(QFont("微软雅黑", 9, QFont.Bold))
        tf_title.setDefaultTextColor(QColor(255, 255, 255))
        tf_title.setData(0, {"kind": "node", "nid": n.node_id, "node": n})
        tf_title.setAcceptHoverEvents(True)

        rel = n.rel_path
        if len(rel) > 32:
            rel = "..." + rel[-29:]
        tf_sub = self.scene.addText(rel)
        tf_sub.setPos(x + 10, y + 32)
        tf_sub.setFont(QFont("Consolas", 7))
        tf_sub.setDefaultTextColor(QColor(255, 255, 255, 210))
        tf_sub.setData(0, {"kind": "node", "nid": n.node_id, "node": n})
        tf_sub.setAcceptHoverEvents(True)

        n._title_item = tf_title
        n._sub_item = tf_sub
        n._warn_item = None

        # 断链标记
        if n.island_refs:
            warn = self.scene.addText("已有N条未解析引用")
            warn.setFont(QFont("Consolas", 6))
            warn.setDefaultTextColor(QColor(255, 230, 160))
            warn.setPos(x + NODE_W - 115, y + 6)
            warn.setData(0, {"kind": "node", "nid": n.node_id, "node": n})
            warn.setAcceptHoverEvents(True)
            n._warn_item = warn
            lines = ["剧本: " + n.label,
                     "相对路径: " + n.rel_path,
                     "--",
                     "未能解析的跳转引用:"]
            for r in n.island_refs:
                lines.append("  - " + r)
            item.setToolTip(item.toolTip() + "\n\n" + "\n".join(lines))

    # ---------- 交互 ----------
    def _edit_edge_label(self, e):
        """双击边标签：弹输入框修改选项文字（memory only，F5 还原）"""
        if e is None:
            return
        from PySide6.QtWidgets import QInputDialog
        ok, val = QInputDialog.getText(
            self, "修改选项文字",
            "⚠仅视图临时显示，刷新/重启会丢失，不会修改源JSON\n选项文字：",
            text=e.label or "")
        if ok and val != e.label:
            e.label = val.strip()
            if e.text_item is not None:
                t = val if len(val) <= 16 else val[:15] + "..."
                e.text_item.setPlainText(t)
            if e.graph_item is not None:
                e.graph_item.setToolTip("  选项: {}\n  关键: {}\n  src: {}\n  dst: {}".format(
                    e.label or "(无)", e.raw_ref or "",
                    e.src.rel_path, e.dst.rel_path if e.dst else "(断链)"))

    # ---------- 交互 ----------
    def _on_view_rmb(self, ev):
        gp = self.view.mapToScene(ev.pos())
        item = self.scene.itemAt(gp, self.view.transform())
        d = item.data(0) if item is not None else None
        if not d:
            return
        kind = d.get("kind")
        if kind == "node":
            self._menu_for_node(d.get("node"), ev.globalPos())
        elif kind == "edge":
            self._menu_for_edge(d.get("edge"), ev.globalPos())

    def _menu_for_node(self, n, gpos):
        if not n:
            return
        m = QMenu(self)
        a_open = m.addAction("在剧本编辑器中打开")
        a_open.triggered.connect(lambda _c=False, n=n: self._open_in_dialog_editor(n))
        m.addSeparator()
        a_loc = m.addAction("在资源管理器中定位")
        a_loc.triggered.connect(lambda _c=False, n=n: self._reveal_in_explorer(n))
        a_copy = m.addAction("复制相对路径 (res/...)")
        a_copy.triggered.connect(lambda _c=False, n=n: self._copy_text(n.rel_path))
        a_fit = m.addAction("聚焦当前选")
        a_fit.triggered.connect(lambda _c=False, n=n: self._focus_on(n))
        m.exec_(gpos)

    def _menu_for_edge(self, e, gpos,):
        if not e:
            return
        m = QMenu(self)
        if e.dst is not None:
            a_dst = m.addAction("打开目标剧本 -> " + e.dst.label)
            a_dst.triggered.connect(lambda _c=False, e=e: self._open_in_dialog_editor(e.dst))
        a_src = m.addAction("打开源剧本")
        a_src.triggered.connect(lambda _c=False, e=e: self._open_in_dialog_editor(e.src))
        m.addSeparator()
        a_cp = m.addAction("复制关键引用")
        a_cp.triggered.connect(lambda _c=False, e=e: self._copy_text(e.raw_ref or ""))
        m.exec_(gpos)

    def _open_in_dialog_editor(self, n):
        owner = self.owner
        if owner is None or not hasattr(owner, "dialogue_editor_tab"):
            QMessageBox.information(self, "提示", "未找到主编辑器实例")
            return
        ap = os.path.join(self._res_dir(), n.rel_path.replace("/", os.sep))
        if not os.path.exists(ap):
            QMessageBox.warning(self, "打开剧本", "文件不存在: " + ap)
            return
        try:
            owner.dialogue_editor_tab(ap, owner)
        except Exception as e:
            traceback.print_exc()
            QMessageBox.warning(self, "打开剧本", str(e))

    def _reveal_in_explorer(self, n):
        ap = os.path.join(self._res_dir(), n.rel_path.replace("/", os.sep))
        if not os.path.exists(ap):
            QMessageBox.warning(self, "定位失败", "文件不存在: " + ap)
            return
        try:
            subprocess.Popen(["explorer", "/select,", ap])
        except Exception as e:
            print("[SceneGraph] explorer 打开失败:", e)

    def _copy_text(self, s):
        from PySide6.QtWidgets import QApplication
        QApplication.clipboard().setText(s or "")

    def _focus_on(self, n):
        # 收集相连边
        linked_edges = []
        for e in self.edges:
            if e.src is n or e.dst is n:
                linked_edges.append(e)
        self._highlight([n], linked_edges)
        self.view.fitInView(
            QRectF(n.x - 160, n.y - 160, NODE_W + 320, NODE_H + 640),
            Qt.KeepAspectRatio
        )

    # ---------- 搜索 ----------
    def _search_jump(self, *_):
        kw = (self.edit_search.text() or "").strip()
        if not kw:
            return
        kw_l = kw.lower()
        hits = []
        for n in self.nodes.values():
            hay = [n.label.lower(), n.rel_path.lower(), (n.tooltip or "").lower()]
            for h in hay:
                if kw_l in h:
                    hits.append(n)
                    break
        if not hits:
            QMessageBox.information(self, "搜索", "未找到匹配节点\n关键词: " + kw)
            return
        # 收集所有关联边
        hit_edges = []
        for hn in hits:
            for e in self.edges:
                if e.src is hn or e.dst is hn:
                    hit_edges.append(e)
        self._highlight(hits, hit_edges)
        n0 = hits[0]
        self.view.fitInView(
            QRectF(n0.x - 160, n0.y - 160, NODE_W + 320, NODE_H + 640),
            Qt.KeepAspectRatio
        )
        if len(hits) > 1:
            self.lbl_stats.setText("搜索: 匹配 {} 个节点 (高亮显示)".format(len(hits)))
            return
        self.lbl_stats.setText("搜索: 匹配 1 个节点")

    def _highlight(self, nodes, edges):
        """重置全部高亮后画给定集合【支持边高亮】"""
        for n in self.nodes.values():
            if n.graph_item is None:
                continue
            if n.in_cycle:
                n.graph_item.setBrush(QBrush(NODE_CYCLE))
                n.graph_item.setPen(QPen(NODE_CYCLE_BD, 2))
            elif n.is_root:
                n.graph_item.setBrush(QBrush(NODE_ROOT))
                n.graph_item.setPen(QPen(NODE_ROOT_BD, 2))
            elif n.is_orphan:
                n.graph_item.setBrush(QBrush(NODE_ISLAND))
                n.graph_item.setPen(QPen(NODE_ISLAND_BD, 1, Qt.DashLine))
            else:
                n.graph_item.setBrush(QBrush(NODE_NORMAL))
                n.graph_item.setPen(QPen(NODE_NORMAL_BD, 1.5))
        for n in nodes:
            if n.graph_item is not None:
                n.graph_item.setBrush(QBrush(NODE_HL))
                n.graph_item.setPen(QPen(NODE_HL_BD, 2))
        for e in self.edges:
            if e.graph_item is None:
                continue
            if e.dst is None:
                e.graph_item.setPen(QPen(EDGE_ORPHAN, 1.5, Qt.DashLine))
            elif e.src.in_cycle and e.dst.in_cycle:
                e.graph_item.setPen(QPen(EDGE_CYCLE, 2.0))
            else:
                e.graph_item.setPen(QPen(EDGE_CHOICE, 2.0))
        for e in edges:
            if e.graph_item is not None:
                e.graph_item.setPen(QPen(EDGE_HL, 3.0))

    def _update_stats(self):
        reachable = sum(1 for n in self.nodes.values() if not n.is_orphan)
        islands = sum(1 for n in self.nodes.values() if n.is_orphan)
        cycle_cnt = sum(1 for n in self.nodes.values() if n.in_cycle)
        e_choice = sum(1 for e in self.edges if e.is_choice and e.dst is not None)
        e_orphan = sum(1 for e in self.edges if e.dst is None)
        self.lbl_stats.setText(
            "节点:{} (可达:{} 孤岛:{} 环内:{})  边:{} (选项:{} 断链:{})".format(
                len(self.nodes), reachable, islands, cycle_cnt,
                len(self.edges), e_choice, e_orphan))

    # ---------- 键事件（F5 刷新 / F1 适配） ----------
    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_F5:
            self.reload_graph()
        elif ev.key() == Qt.Key_F1:
            self._fit_view()
        else:
            super().keyPressEvent(ev)

    def closeEvent(self, ev):
        self.scene.clear()
        ev.accept()


# ============================== 测试入口 ==============================
if __name__ == "__main__":
    app = QApplication(sys.argv)
    if len(sys.argv) >= 2:
        p = sys.argv[1]
    else:
        p = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "engine_src"))
    w = SceneGraphView(p, owner=None, root_ref=None)
    w.resize(1100, 720)
    w.show()
    sys.exit(app.exec())