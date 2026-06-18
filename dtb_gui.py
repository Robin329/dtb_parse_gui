# -*- coding: utf-8 -*-
"""
DTB / DTBO 解析与对比工具 (tkinter GUI)

功能:
  * 解析 .dtb / .dtbo 文件的头部 (FDT header) 与内容
  * 树形视图 + DTS 文本 双视图展示
  * 解析内容搜索 (节点 / 属性 / DTS 文本, 支持上一个 / 下一个跳转)
  * 两个文件对比: DTS 文本并排 diff + 节点结构差异树

依赖: 仅标准库 (tkinter)。
"""

from __future__ import annotations

import difflib
import os
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, font
from typing import Dict, List, Optional, Tuple

import dtb_parser as dp
from dtb_parser import Fdt, Node


MONO = ("Consolas", 10)

# diff / 状态颜色
COL_ADD = "#d6f5d6"      # 新增 (绿)
COL_DEL = "#f9d6d6"      # 删除 (红)
COL_CHG = "#fff0c2"      # 修改 (橙)
COL_FILL = "#f0f0f0"     # 占位
COL_MATCH = "#ffe9a8"    # 搜索命中
COL_CURRENT = "#ff9f43"  # 当前命中


# --------------------------------------------------------------------------
# 带行号映射的 DTS 渲染 (用于树 <-> 文本联动)
# --------------------------------------------------------------------------

def render_dts_indexed(fdt: Fdt, indent: str = "    ") -> Tuple[List[str], Dict[str, int]]:
    """渲染 DTS 文本行, 并返回 {node.path: 起始行号(0-based)} 映射。"""
    lines: List[str] = ["/dts-v1/;", ""]
    for address, size in fdt.reservations:
        lines.append("/memreserve/ 0x%x 0x%x;" % (address, size))
    if fdt.reservations:
        lines.append("")
    line_map: Dict[str, int] = {}

    def walk(node: Node, depth: int, is_root: bool):
        pad = indent * depth
        line_map[node.path] = len(lines)
        label = "/" if is_root else node.name
        lines.append(f"{pad}{label} {{")
        inner = indent * (depth + 1)
        for prop in node.props:
            if prop.is_empty:
                lines.append(f"{inner}{prop.name};")
            else:
                lines.append(f"{inner}{prop.name} = {dp.format_value(prop)};")
        for i, child in enumerate(node.children):
            if node.props or i > 0:
                lines.append("")
            walk(child, depth + 1, False)
        lines.append(f"{pad}}};")

    walk(fdt.root, 0, True)
    return lines, line_map


# --------------------------------------------------------------------------
# 单文件解析视图: 头部 + 树 + DTS 文本 + 搜索
# --------------------------------------------------------------------------

class FileView(ttk.Frame):
    def __init__(self, master):
        super().__init__(master)
        self.fdt: Optional[Fdt] = None
        self.line_map: Dict[str, int] = {}
        self.item_to_path: Dict[str, str] = {}
        self.path_to_item: Dict[str, str] = {}
        self._matches: List[str] = []   # text index positions ("line.col")
        self._match_idx = -1

        self._build_search_bar()
        self._build_body()

    # -- UI 构建 -----------------------------------------------------------
    def _build_search_bar(self):
        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=4, pady=4)
        ttk.Label(bar, text="搜索:").pack(side="left")
        self.search_var = tk.StringVar()
        ent = ttk.Entry(bar, textvariable=self.search_var, width=28)
        ent.pack(side="left", padx=4)
        ent.bind("<Return>", lambda e: self.do_search())
        ent.bind("<KP_Enter>", lambda e: self.do_search())
        ttk.Button(bar, text="查找", command=self.do_search).pack(side="left")
        ttk.Button(bar, text="上一个", command=lambda: self.step_match(-1)).pack(side="left", padx=2)
        ttk.Button(bar, text="下一个", command=lambda: self.step_match(1)).pack(side="left")
        self.match_label = ttk.Label(bar, text="")
        self.match_label.pack(side="left", padx=8)
        self.case_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="区分大小写", variable=self.case_var).pack(side="left")

    def _build_body(self):
        paned = ttk.Panedwindow(self, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=4, pady=(0, 4))

        # 左: 头部信息 + 节点树
        left = ttk.Panedwindow(paned, orient="vertical")
        paned.add(left, weight=2)

        hdr_frame = ttk.Labelframe(left, text="FDT 头部")
        self.hdr_tree = ttk.Treeview(hdr_frame, columns=("v",), show="tree headings", height=6)
        self.hdr_tree.heading("#0", text="字段")
        self.hdr_tree.heading("v", text="值")
        self.hdr_tree.column("#0", width=160, anchor="w")
        self.hdr_tree.column("v", width=180, anchor="w")
        self.hdr_tree.pack(fill="both", expand=True)
        left.add(hdr_frame, weight=1)

        tree_frame = ttk.Labelframe(left, text="节点树")
        self.tree = ttk.Treeview(tree_frame, show="tree")
        ysb = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ysb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        ysb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.tag_configure("match", background=COL_MATCH)
        left.add(tree_frame, weight=3)

        # 右: DTS 文本
        right = ttk.Labelframe(paned, text="DTS 文本")
        self.text = tk.Text(right, wrap="none", font=MONO, undo=False)
        tysb = ttk.Scrollbar(right, orient="vertical", command=self.text.yview)
        txsb = ttk.Scrollbar(right, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=tysb.set, xscrollcommand=txsb.set, state="disabled")
        tysb.pack(side="right", fill="y")
        txsb.pack(side="bottom", fill="x")
        self.text.pack(side="left", fill="both", expand=True)
        self.text.tag_configure("match", background=COL_MATCH)
        self.text.tag_configure("current", background=COL_CURRENT)
        paned.add(right, weight=3)

    # -- 加载 --------------------------------------------------------------
    def load(self, fdt: Fdt):
        self.fdt = fdt
        # 头部
        self.hdr_tree.delete(*self.hdr_tree.get_children())
        for k, v in fdt.header.as_items():
            self.hdr_tree.insert("", "end", text=k, values=(v,))
        extra = "覆盖层 (overlay)" if fdt.is_overlay else "基础设备树"
        self.hdr_tree.insert("", "end", text="类型(推断)", values=(extra,))
        if fdt.reservations:
            rsv = "; ".join("0x%x/0x%x" % (a, s) for a, s in fdt.reservations)
        else:
            rsv = "(无)"
        self.hdr_tree.insert("", "end", text="内存保留", values=(rsv,))

        # 节点树
        self.tree.delete(*self.tree.get_children())
        self.item_to_path.clear()
        self.path_to_item.clear()
        self._insert_node(fdt.root, "", is_root=True)

        # DTS 文本
        lines, self.line_map = render_dts_indexed(fdt)
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", "\n".join(lines))
        self.text.configure(state="disabled")

        # 重置搜索
        self._matches = []
        self._match_idx = -1
        self.match_label.config(text="")

    def _insert_node(self, node: Node, parent_item: str, is_root: bool = False):
        label = "/" if is_root else node.name
        item = self.tree.insert(parent_item, "end", text="📁 " + label, open=is_root)
        self.item_to_path[item] = node.path
        self.path_to_item[node.path] = item
        for prop in node.props:
            if prop.is_empty:
                ptext = f"• {prop.name};"
            else:
                val = dp.format_value(prop)
                if len(val) > 80:
                    val = val[:77] + "..."
                ptext = f"• {prop.name} = {val}"
            self.tree.insert(item, "end", text=ptext)
        for child in node.children:
            self._insert_node(child, item)

    # -- 树 <-> 文本联动 ----------------------------------------------------
    def _on_tree_select(self, _event):
        sel = self.tree.selection()
        if not sel:
            return
        item = sel[0]
        # 属性行没有 path, 取其父节点
        path = self.item_to_path.get(item)
        if path is None:
            parent = self.tree.parent(item)
            path = self.item_to_path.get(parent)
        if path is None:
            return
        line = self.line_map.get(path)
        if line is None:
            return
        idx = f"{line + 1}.0"
        self.text.see(idx)
        self.text.tag_remove("current", "1.0", "end")
        self.text.tag_add("current", idx, f"{line + 1}.end")

    # -- 搜索 --------------------------------------------------------------
    def do_search(self):
        term = self.search_var.get()
        self.text.tag_remove("match", "1.0", "end")
        self.text.tag_remove("current", "1.0", "end")
        for it in self.tree.tag_has("match"):
            self.tree.item(it, tags=())
        self._matches = []
        self._match_idx = -1
        if not term:
            self.match_label.config(text="")
            return

        nocase = not self.case_var.get()
        # 文本搜索
        start = "1.0"
        count_var = tk.IntVar()
        while True:
            pos = self.text.search(term, start, stopindex="end",
                                   nocase=nocase, count=count_var)
            if not pos:
                break
            length = count_var.get() or len(term)
            endpos = f"{pos}+{length}c"
            self.text.tag_add("match", pos, endpos)
            self._matches.append(pos)
            start = endpos

        # 树高亮 (节点名 / 属性文本命中)
        needle = term if not nocase else term.lower()
        hit_items = 0
        for item, txt in self._iter_tree_items():
            hay = txt if not nocase else txt.lower()
            if needle in hay:
                self.tree.item(item, tags=("match",))
                self._reveal(item)
                hit_items += 1

        if self._matches:
            self._match_idx = 0
            self._goto_match()
        self.match_label.config(
            text=f"文本 {len(self._matches)} 处 / 树 {hit_items} 项"
        )

    def _iter_tree_items(self, parent=""):
        for item in self.tree.get_children(parent):
            yield item, self.tree.item(item, "text")
            yield from self._iter_tree_items(item)

    def _reveal(self, item):
        p = self.tree.parent(item)
        while p:
            self.tree.item(p, open=True)
            p = self.tree.parent(p)

    def step_match(self, direction: int):
        if not self._matches:
            return
        self._match_idx = (self._match_idx + direction) % len(self._matches)
        self._goto_match()

    def _goto_match(self):
        self.text.tag_remove("current", "1.0", "end")
        pos = self._matches[self._match_idx]
        term = self.search_var.get()
        self.text.tag_add("current", pos, f"{pos}+{len(term)}c")
        self.text.see(pos)
        self.match_label.config(
            text=f"文本 {self._match_idx + 1}/{len(self._matches)}"
        )


# --------------------------------------------------------------------------
# 文本对比 (并排 DTS diff)
# --------------------------------------------------------------------------

class TextDiffView(ttk.Frame):
    def __init__(self, master):
        super().__init__(master)
        self.summary = ttk.Label(self, text="加载文件 A 和 B 后点击「对比」")
        self.summary.pack(anchor="w", padx=6, pady=4)

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)

        self.left = self._make_text(body, "文件 A")
        self.right = self._make_text(body, "文件 B")

        sb = ttk.Scrollbar(body, orient="vertical", command=self._yview)
        sb.pack(side="right", fill="y")
        self._scrollbar = sb
        self.left.configure(yscrollcommand=self._on_scroll)
        self.right.configure(yscrollcommand=lambda *a: None)
        for w in (self.left, self.right):
            w.bind("<MouseWheel>", self._on_wheel)
            for tag, col in (("add", COL_ADD), ("del", COL_DEL),
                             ("chg", COL_CHG), ("fill", COL_FILL)):
                w.tag_configure(tag, background=col)

    def _make_text(self, parent, title) -> tk.Text:
        frame = ttk.Labelframe(parent, text=title)
        frame.pack(side="left", fill="both", expand=True)
        t = tk.Text(frame, wrap="none", font=MONO, state="disabled")
        xsb = ttk.Scrollbar(frame, orient="horizontal", command=t.xview)
        t.configure(xscrollcommand=xsb.set)
        xsb.pack(side="bottom", fill="x")
        t.pack(side="left", fill="both", expand=True)
        return t

    # 同步滚动 (一个滚动条 / 滚轮驱动左右两个文本框)
    def _yview(self, *args):
        self.left.yview(*args)
        self.right.yview(*args)

    def _on_scroll(self, first, last):
        self._scrollbar.set(first, last)
        self.right.yview_moveto(first)

    def _on_wheel(self, event):
        delta = -1 * (event.delta // 120)
        self.left.yview_scroll(delta, "units")
        self.right.yview_scroll(delta, "units")
        return "break"

    def compare(self, fdt_a: Fdt, fdt_b: Fdt):
        a_lines = dp.render_dts_lines(fdt_a)
        b_lines = dp.render_dts_lines(fdt_b)
        sm = difflib.SequenceMatcher(None, a_lines, b_lines)

        left_rows: List[Tuple[str, str]] = []   # (text, tag)
        right_rows: List[Tuple[str, str]] = []
        n_add = n_del = n_chg = 0

        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op == "equal":
                for k in range(i2 - i1):
                    left_rows.append((a_lines[i1 + k], ""))
                    right_rows.append((b_lines[j1 + k], ""))
            elif op == "replace":
                la = i2 - i1
                lb = j2 - j1
                n_chg += max(la, lb)
                for k in range(max(la, lb)):
                    if k < la:
                        left_rows.append((a_lines[i1 + k], "chg"))
                    else:
                        left_rows.append(("", "fill"))
                    if k < lb:
                        right_rows.append((b_lines[j1 + k], "chg"))
                    else:
                        right_rows.append(("", "fill"))
            elif op == "delete":
                for k in range(i2 - i1):
                    left_rows.append((a_lines[i1 + k], "del"))
                    right_rows.append(("", "fill"))
                    n_del += 1
            elif op == "insert":
                for k in range(j2 - j1):
                    left_rows.append(("", "fill"))
                    right_rows.append((b_lines[j1 + k], "add"))
                    n_add += 1

        self._fill(self.left, left_rows)
        self._fill(self.right, right_rows)
        self.summary.config(
            text=f"差异: 新增 {n_add} 行  删除 {n_del} 行  修改 {n_chg} 行"
            + ("   (两文件内容一致)" if not (n_add or n_del or n_chg) else "")
        )

    def _fill(self, widget: tk.Text, rows: List[Tuple[str, str]]):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        for i, (text, tag) in enumerate(rows):
            line_no = i + 1
            widget.insert("end", text + "\n")
            if tag:
                widget.tag_add(tag, f"{line_no}.0", f"{line_no}.end+1c")
        widget.configure(state="disabled")


# --------------------------------------------------------------------------
# 结构对比 (节点 / 属性差异树)
# --------------------------------------------------------------------------

class StructDiffView(ttk.Frame):
    def __init__(self, master):
        super().__init__(master)
        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=6, pady=4)
        self.summary = ttk.Label(bar, text="加载文件 A 和 B 后点击「对比」")
        self.summary.pack(side="left")
        self.only_diff = tk.BooleanVar(value=True)
        ttk.Checkbutton(bar, text="仅显示差异", variable=self.only_diff,
                        command=self._rebuild).pack(side="right")

        cols = ("status", "detail")
        self.tree = ttk.Treeview(self, columns=cols, show="tree headings")
        self.tree.heading("#0", text="节点 / 属性")
        self.tree.heading("status", text="状态")
        self.tree.heading("detail", text="详情")
        self.tree.column("#0", width=360, anchor="w")
        self.tree.column("status", width=80, anchor="center")
        self.tree.column("detail", width=400, anchor="w")
        ysb = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=ysb.set)
        ysb.pack(side="right", fill="y")
        self.tree.pack(side="left", fill="both", expand=True)
        self.tree.tag_configure("added", background=COL_ADD)
        self.tree.tag_configure("removed", background=COL_DEL)
        self.tree.tag_configure("changed", background=COL_CHG)

        self._a: Optional[Fdt] = None
        self._b: Optional[Fdt] = None

    def compare(self, fdt_a: Fdt, fdt_b: Fdt):
        self._a, self._b = fdt_a, fdt_b
        self._rebuild()

    def _rebuild(self):
        self.tree.delete(*self.tree.get_children())
        if not (self._a and self._b):
            return
        a_nodes = dp.flatten_nodes(self._a)
        b_nodes = dp.flatten_nodes(self._b)
        stats = {"added": 0, "removed": 0, "changed": 0}
        self._add_node("/", a_nodes, b_nodes, "", stats)
        self.summary.config(
            text=f"结构差异: 新增节点 {stats['added']}  删除节点 {stats['removed']}  "
                 f"修改节点 {stats['changed']}"
        )

    def _node_status(self, path, a_nodes, b_nodes) -> str:
        in_a = path in a_nodes
        in_b = path in b_nodes
        if in_a and not in_b:
            return "removed"
        if in_b and not in_a:
            return "added"
        # 都存在: 比较自身属性 (不含子节点)
        if dp.prop_map(a_nodes[path]) != dp.prop_map(b_nodes[path]):
            return "changed"
        return "same"

    def _add_node(self, path, a_nodes, b_nodes, parent_item, stats) -> bool:
        status = self._node_status(path, a_nodes, b_nodes)

        # 子节点路径并集 (保持顺序: A 优先, 再补 B 独有)
        children = self._child_paths(path, a_nodes, b_nodes)

        # 先把自身行建好 (可能稍后删除)
        name = path if path == "/" else path.rsplit("/", 1)[-1]
        tag = status if status != "same" else ""
        label = {"added": "[+] ", "removed": "[-] ", "changed": "[~] "}.get(status, "")
        item = self.tree.insert(parent_item, "end", text=label + name,
                                values=(self._status_cn(status), ""),
                                open=True, tags=(tag,) if tag else ())

        self_has_diff = status != "same"
        if status in stats:
            stats[status] += 1

        # 属性级差异
        if status in ("changed", "added", "removed"):
            self._add_prop_diffs(item, path, a_nodes, b_nodes, status)

        # 递归子节点
        child_has_diff = False
        for cpath in children:
            if self._add_node(cpath, a_nodes, b_nodes, item, stats):
                child_has_diff = True

        keep = self_has_diff or child_has_diff or not self.only_diff.get()
        if not keep:
            self.tree.delete(item)
        return self_has_diff or child_has_diff

    def _add_prop_diffs(self, item, path, a_nodes, b_nodes, node_status):
        a_props = dp.prop_map(a_nodes[path]) if path in a_nodes else {}
        b_props = dp.prop_map(b_nodes[path]) if path in b_nodes else {}
        for name in sorted(set(a_props) | set(b_props)):
            in_a = name in a_props
            in_b = name in b_props
            if in_a and in_b and a_props[name] == b_props[name]:
                if self.only_diff.get():
                    continue
                self.tree.insert(item, "end", text="  " + name,
                                 values=("一致", self._fmt(a_props[name], name)))
                continue
            if in_a and not in_b:
                st, tag, det = "仅A", "removed", self._fmt(a_props[name], name)
            elif in_b and not in_a:
                st, tag, det = "仅B", "added", self._fmt(b_props[name], name)
            else:
                st, tag = "修改", "changed"
                det = f"A: {self._fmt(a_props[name], name)}  →  B: {self._fmt(b_props[name], name)}"
            self.tree.insert(item, "end", text="  " + name,
                             values=(st, det), tags=(tag,))

    @staticmethod
    def _fmt(value: bytes, name: str) -> str:
        s = dp.format_value(dp.Property(name, value)) or "(空)"
        return s if len(s) <= 120 else s[:117] + "..."

    @staticmethod
    def _child_paths(path, a_nodes, b_nodes):
        def direct_children(nodes):
            out = []
            for p in nodes:
                if p == path:
                    continue
                parent = "/" if p.count("/") == 1 else p.rsplit("/", 1)[0]
                if parent == path:
                    out.append(p)
            return out
        seen = []
        for p in direct_children(a_nodes):
            seen.append(p)
        for p in direct_children(b_nodes):
            if p not in seen:
                seen.append(p)
        return seen

    @staticmethod
    def _status_cn(status: str) -> str:
        return {"added": "新增", "removed": "删除",
                "changed": "修改", "same": "一致"}.get(status, status)


# --------------------------------------------------------------------------
# 主窗口
# --------------------------------------------------------------------------

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("DTB / DTBO 解析与对比工具")
        self.geometry("1200x760")
        self.fdt_a: Optional[Fdt] = None
        self.fdt_b: Optional[Fdt] = None

        self._build_toolbar()
        self._build_tabs()
        self.status = ttk.Label(self, text="就绪", relief="sunken", anchor="w")
        self.status.pack(side="bottom", fill="x")

    def _build_toolbar(self):
        bar = ttk.Frame(self)
        bar.pack(fill="x", padx=6, pady=6)
        ttk.Button(bar, text="打开文件 A...", command=lambda: self.open_file("a")).pack(side="left")
        self.lbl_a = ttk.Label(bar, text="(未加载)", width=40)
        self.lbl_a.pack(side="left", padx=(4, 16))
        ttk.Button(bar, text="打开文件 B...", command=lambda: self.open_file("b")).pack(side="left")
        self.lbl_b = ttk.Label(bar, text="(未加载)", width=40)
        self.lbl_b.pack(side="left", padx=4)
        ttk.Button(bar, text="⇄ 对比 A / B", command=self.do_compare).pack(side="right")

    def _build_tabs(self):
        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True, padx=6, pady=(0, 6))
        self.view_a = FileView(nb)
        self.view_b = FileView(nb)
        self.text_diff = TextDiffView(nb)
        self.struct_diff = StructDiffView(nb)
        nb.add(self.view_a, text="文件 A 解析")
        nb.add(self.view_b, text="文件 B 解析")
        nb.add(self.text_diff, text="文本对比")
        nb.add(self.struct_diff, text="结构对比")
        self.nb = nb

    def open_file(self, slot: str):
        path = filedialog.askopenfilename(
            title=f"选择 DTB/DTBO 文件 ({slot.upper()})",
            filetypes=[("Device Tree Blob", "*.dtb *.dtbo"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            fdt = dp.parse_file(path)
        except dp.FdtError as e:
            messagebox.showerror("解析失败", f"{os.path.basename(path)}:\n{e}")
            return
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("错误", f"读取文件出错:\n{e}")
            return

        name = os.path.basename(path)
        if slot == "a":
            self.fdt_a = fdt
            self.view_a.load(fdt)
            self.lbl_a.config(text=name)
            self.nb.select(self.view_a)
        else:
            self.fdt_b = fdt
            self.view_b.load(fdt)
            self.lbl_b.config(text=name)
            self.nb.select(self.view_b)
        self.status.config(
            text=f"已加载 {name}  ({'overlay' if fdt.is_overlay else 'base'}, "
                 f"version {fdt.header.version})"
        )

    def do_compare(self):
        if not (self.fdt_a and self.fdt_b):
            messagebox.showwarning("无法对比", "请先分别加载文件 A 和文件 B。")
            return
        self.text_diff.compare(self.fdt_a, self.fdt_b)
        self.struct_diff.compare(self.fdt_a, self.fdt_b)
        self.nb.select(self.text_diff)
        self.status.config(text="对比完成")


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
