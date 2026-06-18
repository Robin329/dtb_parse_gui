# -*- coding: utf-8 -*-
"""
Flattened Device Tree (FDT / DTB / DTBO) parser.

Pure-Python, zero-dependency parser for the binary device tree format used by
.dtb and .dtbo files. Device tree overlays (.dtbo) share the exact same FDT
container format, so the same parser handles both.

Reference: Devicetree Specification, "Flattened Devicetree (DTB) Format".
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import List, Tuple, Optional, Dict

# FDT magic and tokens
FDT_MAGIC = 0xD00DFEED

FDT_BEGIN_NODE = 0x00000001
FDT_END_NODE = 0x00000002
FDT_PROP = 0x00000003
FDT_NOP = 0x00000004
FDT_END = 0x00000009

# Property names that are conventionally string / stringlist typed. Used as a
# hint when the value heuristic is ambiguous (e.g. very short values).
KNOWN_STRING_PROPS = {
    "compatible", "model", "status", "device_type", "bootargs",
    "stdout-path", "stdin-path", "name", "label", "clock-names",
    "interrupt-names", "reg-names", "dma-names", "reset-names",
    "pinctrl-names", "phy-mode", "phy-connection-type",
}


class FdtError(Exception):
    """Raised when a buffer is not a valid FDT/DTB blob."""


@dataclass
class Property:
    name: str
    value: bytes  # raw value bytes (big-endian as stored)

    @property
    def is_empty(self) -> bool:
        return len(self.value) == 0


@dataclass
class Node:
    name: str
    path: str = "/"
    props: List[Property] = field(default_factory=list)
    children: List["Node"] = field(default_factory=list)

    def get_prop(self, name: str) -> Optional[Property]:
        for p in self.props:
            if p.name == name:
                return p
        return None


@dataclass
class FdtHeader:
    magic: int
    totalsize: int
    off_dt_struct: int
    off_dt_strings: int
    off_mem_rsvmap: int
    version: int
    last_comp_version: int
    boot_cpuid_phys: int
    size_dt_strings: int
    size_dt_struct: int

    def as_items(self) -> List[Tuple[str, str]]:
        """Return human readable (field, value) rows for display."""
        return [
            ("magic", f"0x{self.magic:08x}"),
            ("totalsize", f"{self.totalsize} (0x{self.totalsize:x})"),
            ("off_dt_struct", f"{self.off_dt_struct} (0x{self.off_dt_struct:x})"),
            ("off_dt_strings", f"{self.off_dt_strings} (0x{self.off_dt_strings:x})"),
            ("off_mem_rsvmap", f"{self.off_mem_rsvmap} (0x{self.off_mem_rsvmap:x})"),
            ("version", str(self.version)),
            ("last_comp_version", str(self.last_comp_version)),
            ("boot_cpuid_phys", str(self.boot_cpuid_phys)),
            ("size_dt_strings", f"{self.size_dt_strings} (0x{self.size_dt_strings:x})"),
            ("size_dt_struct", f"{self.size_dt_struct} (0x{self.size_dt_struct:x})"),
        ]


@dataclass
class Fdt:
    header: FdtHeader
    reservations: List[Tuple[int, int]]  # (address, size) pairs
    root: Node
    path: str = ""  # source file path

    @property
    def is_overlay(self) -> bool:
        """Heuristic: overlays carry __overlay__ / fragment / target nodes."""
        for child in self.root.children:
            if child.name.startswith("fragment"):
                return True
        return False


def _align4(n: int) -> int:
    return (n + 3) & ~3


def _read_u32(data: bytes, pos: int) -> int:
    return struct.unpack_from(">I", data, pos)[0]


def _read_cstr(data: bytes, pos: int) -> str:
    end = data.index(b"\x00", pos)
    return data[pos:end].decode("utf-8", "replace")


def parse_header(data: bytes) -> FdtHeader:
    if len(data) < 40:
        raise FdtError("file too small to be a DTB (need >= 40 bytes header)")
    fields = struct.unpack_from(">10I", data, 0)
    header = FdtHeader(*fields)
    if header.magic != FDT_MAGIC:
        raise FdtError(
            f"bad magic 0x{header.magic:08x} (expected 0x{FDT_MAGIC:08x}); "
            "not a DTB/DTBO file"
        )
    if header.totalsize > len(data):
        raise FdtError(
            f"header totalsize {header.totalsize} exceeds file size {len(data)}"
        )
    return header


def _parse_reservations(data: bytes, off: int) -> List[Tuple[int, int]]:
    res = []
    pos = off
    while pos + 16 <= len(data):
        address, size = struct.unpack_from(">QQ", data, pos)
        pos += 16
        if address == 0 and size == 0:
            break
        res.append((address, size))
    return res


def _parse_struct(data: bytes, header: FdtHeader) -> Node:
    pos = header.off_dt_struct
    end = pos + header.size_dt_struct
    strings_base = header.off_dt_strings

    root: Optional[Node] = None
    stack: List[Node] = []

    while pos < end:
        token = _read_u32(data, pos)
        pos += 4

        if token == FDT_BEGIN_NODE:
            name = _read_cstr(data, pos)
            pos = _align4(pos + len(name.encode("utf-8", "replace")) + 1)
            parent_path = stack[-1].path if stack else ""
            if not stack:
                path = "/"
            elif parent_path == "/":
                path = "/" + name
            else:
                path = parent_path + "/" + name
            node = Node(name=name or "/", path=path)
            if stack:
                stack[-1].children.append(node)
            else:
                root = node
            stack.append(node)

        elif token == FDT_END_NODE:
            if not stack:
                raise FdtError("unbalanced END_NODE token in structure block")
            stack.pop()

        elif token == FDT_PROP:
            plen, noff = struct.unpack_from(">II", data, pos)
            pos += 8
            value = data[pos:pos + plen]
            pos = _align4(pos + plen)
            pname = _read_cstr(data, strings_base + noff)
            if not stack:
                raise FdtError("PROP token outside of any node")
            stack[-1].props.append(Property(name=pname, value=value))

        elif token == FDT_NOP:
            continue

        elif token == FDT_END:
            break

        else:
            raise FdtError(
                f"unknown token 0x{token:08x} at offset {pos - 4}"
            )

    if root is None:
        raise FdtError("no root node found in structure block")
    return root


def parse_file(path: str) -> Fdt:
    with open(path, "rb") as fh:
        data = fh.read()
    fdt = parse_bytes(data)
    fdt.path = path
    return fdt


def parse_bytes(data: bytes) -> Fdt:
    header = parse_header(data)
    reservations = _parse_reservations(data, header.off_mem_rsvmap)
    root = _parse_struct(data, header)
    return Fdt(header=header, reservations=reservations, root=root)


# --------------------------------------------------------------------------
# Property value formatting (DTS-style)
# --------------------------------------------------------------------------

def _is_printable_string(data: bytes) -> bool:
    """Port of dtc's is_printable_string heuristic (handles stringlists)."""
    if not data:
        return False
    if data[-1] != 0:
        return False
    i = 0
    n = len(data)
    while i < n:
        start = i
        while i < n and data[i] != 0 and 0x20 <= data[i] <= 0x7E:
            i += 1
        if i == start:          # empty component -> not a clean string
            return False
        if i >= n or data[i] != 0:
            return False        # stopped on a non-printable, non-nul byte
        i += 1                  # skip the terminating nul
    return True


def format_strings(data: bytes) -> str:
    parts = data[:-1].split(b"\x00") if data.endswith(b"\x00") else data.split(b"\x00")
    rendered = ['"%s"' % p.decode("utf-8", "replace") for p in parts]
    return ", ".join(rendered)


def format_cells(data: bytes) -> str:
    cells = struct.unpack(">%dI" % (len(data) // 4), data)
    return "<" + " ".join("0x%x" % c for c in cells) + ">"


def format_bytes(data: bytes) -> str:
    return "[" + " ".join("%02x" % b for b in data) + "]"


def format_value(prop: Property) -> str:
    """Render a property value the way `dtc` would in a .dts file."""
    data = prop.value
    if len(data) == 0:
        return ""  # caller renders boolean prop as `name;`

    if _is_printable_string(data):
        return format_strings(data)

    if prop.name in KNOWN_STRING_PROPS and data[-1:] == b"\x00":
        # forced string interpretation for known textual props
        try:
            return format_strings(data)
        except Exception:
            pass

    if len(data) % 4 == 0:
        return format_cells(data)

    return format_bytes(data)


# --------------------------------------------------------------------------
# DTS text rendering
# --------------------------------------------------------------------------

def render_dts(fdt: Fdt, indent: str = "\t") -> str:
    lines: List[str] = ["/dts-v1/;", ""]
    for address, size in fdt.reservations:
        lines.append("/memreserve/ 0x%x 0x%x;" % (address, size))
    if fdt.reservations:
        lines.append("")
    _render_node(fdt.root, lines, 0, indent, is_root=True)
    return "\n".join(lines) + "\n"


def _render_node(node: Node, lines: List[str], depth: int, indent: str,
                 is_root: bool = False) -> None:
    pad = indent * depth
    label = "/" if is_root else node.name
    lines.append(f"{pad}{label} {{")
    inner = indent * (depth + 1)
    for prop in node.props:
        if prop.is_empty:
            lines.append(f"{inner}{prop.name};")
        else:
            lines.append(f"{inner}{prop.name} = {format_value(prop)};")
    for child in node.children:
        if node.props or child is not node.children[0]:
            lines.append("")
        _render_node(child, lines, depth + 1, indent)
    lines.append(f"{pad}}};")


def render_dts_lines(fdt: Fdt, indent: str = "    ") -> List[str]:
    return render_dts(fdt, indent=indent).splitlines()


# --------------------------------------------------------------------------
# Structural comparison
# --------------------------------------------------------------------------

def flatten_nodes(fdt: Fdt) -> Dict[str, Node]:
    """Return {path: Node} for every node in the tree."""
    out: Dict[str, Node] = {}

    def walk(node: Node):
        out[node.path] = node
        for child in node.children:
            walk(child)

    walk(fdt.root)
    return out


def prop_map(node: Node) -> Dict[str, bytes]:
    return {p.name: p.value for p in node.props}


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        print("usage: python dtb_parser.py <file.dtb>")
        raise SystemExit(2)
    f = parse_file(sys.argv[1])
    print("# header")
    for k, v in f.header.as_items():
        print(f"  {k}: {v}")
    print(f"# overlay: {f.is_overlay}")
    print(render_dts(f))
