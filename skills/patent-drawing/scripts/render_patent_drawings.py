#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Render CNIPA-compliant black-and-white Chinese patent drawings (SVG + 300dpi PNG).

Supported figure types:
- flowchart : Method flowcharts (process, decision diamond, terminal, side-routed loops)
- block     : Module / data-flow / apparatus / device diagrams (optional container & refs)
- layered   : Layered system architecture with dashed layer boxes and cross-layer routing
- sequence  : Black-and-white sequence diagrams (lifelines, sync/async/return, alt/loop/opt)
- state     : State machine diagrams (start dot, end bullseye, rounded states, loop routing)

Pure Python + Pillow (for PNG). Zero browser / Node / Mermaid CLI dependency.
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

sys.path.insert(0, str(Path(__file__).resolve().parent))
from draw_common import (  # noqa: E402
    FIGURE_NO_RE,
    eprint,
    load_cjk_font,
    normalize_figures,
    read_json,
    text_units,
    wrap_text,
    write_json,
)

FONT = 22
LINE_H = 30
PAD_X = 22
PAD_Y = 16
H_GAP = 56
DUMMY_GAP = 26
V_GAP_BASE = 56
CHANNEL_STEP = 16
MARGIN = 22
STROKE = 2
PNG_SCALE = 2
ARROW_LEN = 13
ARROW_HALF = 5.5
MAX_UNITS = {"flowchart": 18, "block": 12, "state": 12, "layered": 11}
MIN_NODE_W = 160
PRINT_MAX_W_CM = 15.0
PRINT_MAX_H_CM = 20.0
MIN_TEXT_MM = 2.2
MAX_NODES_HINT = 15

SVG_FONT_FAMILY = "SimSun, 'Songti SC', 'Noto Serif CJK SC', 'Source Han Serif SC', 'Noto Sans CJK SC', serif"


class FigureLayoutError(ValueError):
    pass


# ---------------------------------------------------------------------------
# Graph Node / Segment (flowchart, block, state)
# ---------------------------------------------------------------------------

class Node:
    def __init__(
        self,
        nid: str,
        label: str = "",
        shape: str = "process",
        ref: str | None = None,
        dummy: bool = False,
        order_hint: int = 0,
        group: str | None = None,
    ) -> None:
        self.id = nid
        self.label = label
        self.shape = shape
        self.ref = ref
        self.dummy = dummy
        self.order_hint = order_hint
        self.group = group
        self.lines: list[str] = []
        self.w = 0.0
        self.h = 0.0
        self.layer = 0
        self.x = 0.0
        self.y = 0.0

    @property
    def ref_space(self) -> float:
        if not self.ref:
            return 0.0
        return 34 + text_units(self.ref) * FONT

    def half_left(self) -> float:
        return 6.0 if self.dummy else self.w / 2

    def half_right(self) -> float:
        return 6.0 if self.dummy else self.w / 2 + self.ref_space

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


class Segment:
    def __init__(self, upper: str, lower: str, edge_index: int) -> None:
        self.upper = upper
        self.lower = lower
        self.edge_index = edge_index
        self.x_out = 0.0
        self.y_out = 0.0
        self.x_in = 0.0
        self.y_in = 0.0
        self.channel_y: float | None = None


def size_graph_nodes(nodes: list[Node], fig_type: str) -> None:
    max_units = MAX_UNITS.get(fig_type, 16)
    for node in nodes:
        if node.dummy:
            node.w, node.h = 0.0, 0.0
            continue
        if node.shape in {"start", "end"}:
            node.lines = []
            node.w = 34.0
            node.h = 34.0
            continue
        units = max_units * (0.62 if node.shape == "decision" else 1.0)
        node.lines = wrap_text(node.label, units)

    regular_nodes = [n for n in nodes if not n.dummy and n.shape not in {"start", "end", "decision"}]
    text_w = max((max(text_units(l) for l in n.lines) * FONT for n in regular_nodes), default=0)
    uniform_w = max(MIN_NODE_W, text_w + 2 * PAD_X)

    for node in nodes:
        if node.dummy or node.shape in {"start", "end"}:
            continue
        text_h = len(node.lines) * LINE_H
        if node.shape == "decision":
            own_w = max(text_units(l) for l in node.lines) * FONT
            node.w = max(own_w * 1.9 + 24, 220)
            node.h = max(text_h * 2.0 + 20, 110)
        else:
            node.w = uniform_w
            node.h = max(text_h + 2 * PAD_Y, 64)


def find_back_edges(order: list[str], edges: list[tuple[str, str]]) -> set[int]:
    adj: dict[str, list[tuple[int, str]]] = {nid: [] for nid in order}
    for idx, (src, dst) in enumerate(edges):
        adj[src].append((idx, dst))
    state: dict[str, int] = {}
    back: set[int] = set()
    sys.setrecursionlimit(max(1000, len(order) * 4 + 100))

    def dfs(u: str) -> None:
        state[u] = 1
        for idx, v in adj[u]:
            if state.get(v) == 1:
                back.add(idx)
            elif not state.get(v):
                dfs(v)
        state[u] = 2

    for nid in order:
        if not state.get(nid):
            dfs(nid)
    return back


def longest_path_layers(order: list[str], dag: list[tuple[str, str]]) -> dict[str, int]:
    indeg = {nid: 0 for nid in order}
    succ: dict[str, list[str]] = {nid: [] for nid in order}
    for s, t in dag:
        indeg[t] += 1
        succ[s].append(t)
    layer = {nid: 0 for nid in order}
    sources = [nid for nid in order if indeg[nid] == 0]
    ready = list(sources)
    pos = {nid: i for i, nid in enumerate(order)}
    while ready:
        ready.sort(key=lambda n: pos[n])
        u = ready.pop(0)
        for v in succ[u]:
            layer[v] = max(layer[v], layer[u] + 1)
            indeg[v] -= 1
            if indeg[v] == 0:
                ready.append(v)
    for nid in sources:
        if succ[nid]:
            layer[nid] = max(layer[nid], min(layer[v] for v in succ[nid]) - 1)
    return layer


def isotonic_place(desired: list[float], seps: list[float], weights: list[float]) -> list[float]:
    n = len(desired)
    if n == 0:
        return []
    offsets = [0.0] * n
    for i in range(1, n):
        offsets[i] = offsets[i - 1] + seps[i - 1]
    values = [desired[i] - offsets[i] for i in range(n)]
    blocks: list[list[float]] = []
    for v, w in zip(values, weights):
        blocks.append([v, w, 1])
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            v2, w2, c2 = blocks.pop()
            v1, w1, c1 = blocks.pop()
            total = w1 + w2
            blocks.append([(v1 * w1 + v2 * w2) / total, total, c1 + c2])
    fitted: list[float] = []
    for v, _, c in blocks:
        fitted.extend([v] * c)
    return [fitted[i] + offsets[i] for i in range(n)]


def boundary_y(node: Node, x: float, bottom: bool) -> float:
    if node.dummy:
        return node.y + (node.h if bottom else 0.0)
    if node.shape == "decision":
        half_w = node.w / 2
        frac = min(1.0, abs(x - node.x) / half_w) if half_w else 0.0
        dy = node.h / 2 * (1 - frac)
        return node.cy + dy if bottom else node.cy - dy
    if node.shape in {"start", "end"}:
        r = node.w / 2
        dx = min(r, abs(x - node.x))
        dy = math.sqrt(max(0.0, r * r - dx * dx))
        return node.cy + dy if bottom else node.cy - dy
    return node.y + node.h if bottom else node.y


def simplify(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    cleaned: list[tuple[float, float]] = []
    for p in points:
        if cleaned and abs(cleaned[-1][0] - p[0]) < 0.5 and abs(cleaned[-1][1] - p[1]) < 0.5:
            continue
        cleaned.append(p)
    result: list[tuple[float, float]] = []
    for p in cleaned:
        if len(result) >= 2:
            a, b = result[-2], result[-1]
            collinear_x = abs(a[0] - b[0]) < 0.5 and abs(b[0] - p[0]) < 0.5
            collinear_y = abs(a[1] - b[1]) < 0.5 and abs(b[1] - p[1]) < 0.5
            if collinear_x or collinear_y:
                result[-1] = p
                continue
        result.append(p)
    return result


# ---------------------------------------------------------------------------
# Engine 1: Sugiyama Graph Layout (flowchart, block, state)
# ---------------------------------------------------------------------------

def layout_graph_figure(fig: dict[str, Any]) -> dict[str, Any]:
    raw_type = fig["type"]
    if raw_type == "state":
        fig_type = "state"
    elif raw_type in {"block", "system_block", "module", "device", "data_flow"}:
        fig_type = "block"
    else:
        fig_type = "flowchart"

    raw_nodes = fig.get("nodes") or []
    if not raw_nodes:
        raise FigureLayoutError(f"图{fig['figure_no']}: 缺少节点（nodes）。")

    nodes: dict[str, Node] = {}
    order: list[str] = []
    for i, raw in enumerate(raw_nodes):
        nid = raw["id"]
        if nid in nodes:
            raise FigureLayoutError(f"图{fig['figure_no']}: 节点 ID 重复：{nid}。")
        shape = raw.get("shape", "rounded" if fig_type == "state" else "process")
        if fig_type == "state" and shape == "process":
            shape = "rounded"
        label = str(raw.get("label") or "").strip()
        if not label and shape not in {"start", "end"}:
            raise FigureLayoutError(f"图{fig['figure_no']}: 节点 {nid} 缺少文字（label）。")
        nodes[nid] = Node(nid, label, shape, raw.get("ref"), order_hint=i)
        order.append(nid)

    edges: list[dict[str, Any]] = []
    warnings: list[str] = []
    for edge in fig.get("edges") or []:
        if edge["from"] not in nodes or edge["to"] not in nodes:
            raise FigureLayoutError(
                f"图{fig['figure_no']}: 连线 {edge['from']}->{edge['to']} 引用了不存在的节点。"
            )
        if edge["from"] == edge["to"]:
            warnings.append(f"忽略自环 {edge['from']}")
            continue
        edges.append(edge)

    pairs = [(e["from"], e["to"]) for e in edges]
    back = find_back_edges(order, pairs)
    dag = [(t, s) if i in back else (s, t) for i, (s, t) in enumerate(pairs)]
    layers_of = longest_path_layers(order, dag)
    for nid, lyr in layers_of.items():
        nodes[nid].layer = lyr

    chains: dict[int, list[str]] = {}
    dummy_count = 0
    for idx, (s, t) in enumerate(dag):
        if idx in back:
            continue
        chain = [s]
        for lyr in range(nodes[s].layer + 1, nodes[t].layer):
            dummy_count += 1
            did = f"__d{dummy_count}"
            dummy = Node(did, dummy=True, order_hint=nodes[s].order_hint)
            dummy.layer = lyr
            nodes[did] = dummy
            chain.append(did)
        chain.append(t)
        chains[idx] = chain

    size_graph_nodes(list(nodes.values()), fig_type)

    max_layer = max(n.layer for n in nodes.values())
    layers: list[list[str]] = [[] for _ in range(max_layer + 1)]
    for nid in order:
        layers[nodes[nid].layer].append(nid)
    for nid, node in nodes.items():
        if node.dummy:
            layers[node.layer].append(nid)

    preds: dict[str, list[str]] = {nid: [] for nid in nodes}
    succs: dict[str, list[str]] = {nid: [] for nid in nodes}
    segments: list[Segment] = []
    for idx, chain in chains.items():
        for upper, lower in zip(chain, chain[1:]):
            succs[upper].append(lower)
            preds[lower].append(upper)
            segments.append(Segment(upper, lower, idx))

    def reorder(layer_ids: list[str], neighbours: dict[str, list[str]], ref_pos: dict[str, int]) -> list[str]:
        keyed = []
        for i, nid in enumerate(layer_ids):
            ns = [ref_pos[m] for m in neighbours[nid] if m in ref_pos]
            key = sum(ns) / len(ns) if ns else float(i)
            keyed.append((key, i, nid))
        keyed.sort(key=lambda item: (item[0], item[1]))
        return [nid for _, _, nid in keyed]

    for _ in range(4):
        for li in range(1, len(layers)):
            pos = {nid: i for i, nid in enumerate(layers[li - 1])}
            layers[li] = reorder(layers[li], preds, pos)
        for li in range(len(layers) - 2, -1, -1):
            pos = {nid: i for i, nid in enumerate(layers[li + 1])}
            layers[li] = reorder(layers[li], succs, pos)

    def separation(a: Node, b: Node) -> float:
        gap = DUMMY_GAP if (a.dummy or b.dummy) else H_GAP
        return a.half_right() + gap + b.half_left()

    for layer_ids in layers:
        seps = [separation(nodes[a], nodes[b]) for a, b in zip(layer_ids, layer_ids[1:])]
        x = -sum(seps) / 2
        for i, nid in enumerate(layer_ids):
            nodes[nid].x = x
            if i < len(seps):
                x += seps[i]

    def place(layer_ids: list[str], neighbours: dict[str, list[str]]) -> None:
        desired, weights = [], []
        for nid in layer_ids:
            node = nodes[nid]
            ns = neighbours[nid]
            real = [m for m in ns if not nodes[m].dummy]
            ns = real or ns
            desired.append(sum(nodes[m].x for m in ns) / len(ns) if ns else node.x)
            weights.append(1e-4 if node.dummy else (1.0 if ns else 0.5))
        seps = [separation(nodes[a], nodes[b]) for a, b in zip(layer_ids, layer_ids[1:])]
        for nid, x in zip(layer_ids, isotonic_place(desired, seps, weights)):
            nodes[nid].x = x

    for _ in range(3):
        for li in range(1, len(layers)):
            place(layers[li], preds)
        for li in range(len(layers) - 2, -1, -1):
            place(layers[li], succs)
    for li in range(1, len(layers)):
        place(layers[li], preds)

    out_ports: dict[str, list[Segment]] = {nid: [] for nid in nodes}
    in_ports: dict[str, list[Segment]] = {nid: [] for nid in nodes}
    for seg in segments:
        out_ports[seg.upper].append(seg)
        in_ports[seg.lower].append(seg)

    def assign_ports(node: Node, segs: list[Segment], other_of, setter) -> None:
        if node.dummy or len(segs) <= 1 or node.shape in {"start", "end"}:
            for seg in segs:
                setter(seg, node.x)
            return
        segs.sort(key=lambda sg: nodes[other_of(sg)].x)
        others = [nodes[other_of(sg)] for sg in segs]
        aligned = [i for i, o in enumerate(others) if abs(o.x - node.x) < 1.0 and not o.dummy]
        limit = node.w * (0.17 if node.shape == "decision" else 0.32)
        if aligned:
            centre = aligned[0]
            left = list(range(centre - 1, -1, -1))
            right = list(range(centre + 1, len(segs)))
            step = min(48.0, limit / max(len(left), len(right), 1))
            setter(segs[centre], node.x)
            for k, i in enumerate(left):
                setter(segs[i], node.x - step * (k + 1))
            for k, i in enumerate(right):
                setter(segs[i], node.x + step * (k + 1))
        else:
            span = min(2 * limit, 56.0 * (len(segs) - 1))
            for i, seg in enumerate(segs):
                setter(seg, node.x - span / 2 + span * i / (len(segs) - 1))

    for nid, segs in out_ports.items():
        assign_ports(nodes[nid], segs, lambda sg: sg.lower, lambda sg, v: setattr(sg, "x_out", v))
    for nid, segs in in_ports.items():
        assign_ports(nodes[nid], segs, lambda sg: sg.upper, lambda sg, v: setattr(sg, "x_in", v))

    def span_ok(node: Node, x: float) -> bool:
        if node.dummy or node.shape in {"start", "end"}:
            return abs(x - node.x) < 0.5
        half = node.w * (0.25 if node.shape == "decision" else 0.42)
        return abs(x - node.x) <= half

    for seg in segments:
        if abs(seg.x_out - seg.x_in) <= 0.5:
            continue
        upper, lower = nodes[seg.upper], nodes[seg.lower]
        if len(in_ports[seg.lower]) == 1 and span_ok(lower, seg.x_out):
            seg.x_in = seg.x_out
        elif len(out_ports[seg.upper]) == 1 and span_ok(upper, seg.x_in):
            seg.x_out = seg.x_in

    layer_heights = [max((nodes[n].h for n in ids if not nodes[n].dummy), default=0.0) for ids in layers]
    gap_segments: list[list[Segment]] = [[] for _ in range(len(layers))]
    for seg in segments:
        if abs(seg.x_out - seg.x_in) > 0.5:
            gap_segments[nodes[seg.upper].layer].append(seg)

    y = 0.0
    layer_tops: list[float] = []
    for li, ids in enumerate(layers):
        layer_tops.append(y)
        for nid in ids:
            node = nodes[nid]
            node.y = y + (layer_heights[li] - node.h) / 2 if not node.dummy else y
            if node.dummy:
                node.h = layer_heights[li]
        channels = len(gap_segments[li])
        gap = V_GAP_BASE + CHANNEL_STEP * max(0, channels - 1)
        layer_out = [sg for nid in ids for sg in out_ports[nid]]
        if any("label" in edges[sg.edge_index] for sg in layer_out):
            gap += 12
        y += layer_heights[li] + gap

    for li, segs in enumerate(gap_segments):
        if not segs or li + 1 >= len(layers):
            continue
        gap_top = layer_tops[li] + layer_heights[li]
        gap_bottom = layer_tops[li + 1]
        rightward = sorted((sg for sg in segs if sg.x_in > sg.x_out), key=lambda sg: (-sg.x_out, -sg.x_in))
        leftward = sorted((sg for sg in segs if sg.x_in < sg.x_out), key=lambda sg: (sg.x_out, sg.x_in))
        ordered = rightward + leftward
        # Group non-overlapping horizontal spans onto the same channel so sibling branches align
        lanes: list[list[tuple[float, float]]] = []
        seg_lane: list[int] = []
        pad_overlap = 12.0
        for sg in ordered:
            lo_x, hi_x = min(sg.x_out, sg.x_in) - pad_overlap, max(sg.x_out, sg.x_in) + pad_overlap
            assigned = -1
            for lane_idx, intervals in enumerate(lanes):
                if all(hi_x <= a or lo_x >= b for a, b in intervals):
                    intervals.append((lo_x, hi_x))
                    assigned = lane_idx
                    break
            if assigned == -1:
                assigned = len(lanes)
                lanes.append([(lo_x, hi_x)])
            seg_lane.append(assigned)
        num_lanes = len(lanes)
        for sg, lane_idx in zip(ordered, seg_lane):
            sg.channel_y = gap_top + (gap_bottom - gap_top) * (lane_idx + 1) / (num_lanes + 1)

    for seg in segments:
        seg.y_out = boundary_y(nodes[seg.upper], seg.x_out, bottom=True)
        seg.y_in = boundary_y(nodes[seg.lower], seg.x_in, bottom=False)

    edge_paths: list[dict[str, Any] | None] = [None] * len(edges)
    for idx, chain in chains.items():
        points: list[tuple[float, float]] = []
        chain_segs = sorted((sg for sg in segments if sg.edge_index == idx), key=lambda sg: nodes[sg.upper].layer)
        for seg in chain_segs:
            points.append((seg.x_out, seg.y_out))
            if seg.channel_y is not None:
                points += [(seg.x_out, seg.channel_y), (seg.x_in, seg.channel_y)]
            points.append((seg.x_in, seg.y_in))
        edge = edges[idx]
        edge_paths[idx] = {
            "points": simplify(points),
            "label": edge.get("label"),
            "both": bool(edge.get("both")),
            "dashed": bool(edge.get("dashed")),
        }

    # Back edges routed outside spanned layers
    back_sorted = sorted(back, key=lambda i: nodes[edges[i]["from"]].layer - nodes[edges[i]["to"]].layer)
    lane_count = {"right": 0, "left": 0}
    from_total: dict[str, int] = {}
    to_total: dict[str, int] = {}
    for idx in back_sorted:
        from_total[edges[idx]["from"]] = from_total.get(edges[idx]["from"], 0) + 1
        to_total[edges[idx]["to"]] = to_total.get(edges[idx]["to"], 0) + 1
    from_seen: dict[str, int] = {}
    to_seen: dict[str, int] = {}

    def stub_y(node: Node, index: int, total: int, default: float) -> float:
        if total <= 1:
            return default
        span = min(node.h * (0.5 if node.shape == "decision" else 0.6), 16.0 * (total - 1))
        return node.cy - span / 2 + span * index / (total - 1)

    def side_x(node: Node, y_val: float, side: str) -> float:
        half = node.w / 2
        if node.shape == "decision":
            half = node.w / 2 * max(0.0, 1 - abs(y_val - node.cy) / (node.h / 2))
        return node.x + half if side == "right" else node.x - half

    for idx in back_sorted:
        src, dst = nodes[edges[idx]["from"]], nodes[edges[idx]["to"]]
        lo, hi = dst.layer, src.layer
        spanned = [nodes[n] for li in range(lo, hi + 1) for n in layers[li]]

        def blockers(node: Node, side: str) -> int:
            row = [nodes[n] for n in layers[node.layer] if not nodes[n].dummy and n != node.id]
            return sum(1 for o in row if (o.x > node.x if side == "right" else o.x < node.x))

        cost = {s: blockers(src, s) + blockers(dst, s) for s in ("right", "left")}
        # If any node in the spanned layers has a right-side ref, prefer routing back-edges on the left
        has_right_ref = any(n.ref for n in spanned if not n.dummy)
        if cost["left"] < cost["right"]:
            side = "left"
        elif cost["right"] < cost["left"]:
            side = "right"
        else:
            side = "left" if has_right_ref else "right"
        if cost[side]:
            warnings.append(
                f"回环 {edges[idx]['from']}->{edges[idx]['to']} 穿过 {cost[side]} 个节点；请调整 nodes 顺序将端点放到外侧"
            )
        k = lane_count[side]
        lane_count[side] += 1
        if side == "right":
            lane_x = max(n.x + n.half_right() for n in spanned) + 32 + 24 * k
        else:
            lane_x = min(n.x - n.half_left() for n in spanned) - 32 - 24 * k
        fi = from_seen.get(src.id, 0)
        from_seen[src.id] = fi + 1
        ti = to_seen.get(dst.id, 0)
        to_seen[dst.id] = ti + 1
        default_sy = src.cy if src.shape == "decision" else src.cy + min(10.0, src.h / 4)
        default_dy = dst.cy if dst.shape == "decision" else dst.cy - min(10.0, dst.h / 4)
        sy = stub_y(src, fi, from_total[src.id], default_sy)
        dy = stub_y(dst, ti, to_total[dst.id], default_dy)
        sx, dx = side_x(src, sy, side), side_x(dst, dy, side)
        edge = edges[idx]
        edge_paths[idx] = {
            "points": [(sx, sy), (lane_x, sy), (lane_x, dy), (dx, dy)],
            "label": edge.get("label"),
            "both": bool(edge.get("both")),
            "dashed": bool(edge.get("dashed")),
            "back": True,
        }

    return {
        "type": fig_type,
        "nodes": [n for n in nodes.values() if not n.dummy],
        "edges": [p for p in edge_paths if p],
        "container": fig.get("container") if isinstance(fig.get("container"), dict) else None,
        "back_edges": len(back),
        "warnings": warnings,
    }


def make_s_leader(rx: float, ry: float, dx: float = 28.0, dy: float = -12.0) -> tuple[dict[str, Any], tuple[float, float]]:
    """Build a smooth S-shaped cubic Bezier leader line starting strictly on the outer border."""
    p0 = (rx, ry)
    c1 = (rx + dx * 0.46, ry + 8.0)
    c2 = (rx + dx * 0.54, ry + dy - 8.0)
    p3 = (rx + dx, ry + dy)
    return {"kind": "cubic", "points": [p0, c1, c2, p3]}, p3


def build_graph_primitives(layout: dict[str, Any]) -> tuple[list[dict[str, Any]], tuple[float, float, float, float]]:
    prims: list[dict[str, Any]] = []
    xs: list[float] = []
    ys: list[float] = []

    def track(x: float, y: float) -> None:
        xs.append(x)
        ys.append(y)

    pending_labels: list[tuple[str, list[tuple[float, float]], bool]] = []
    node_rects = [(n.x - n.w / 2, n.y, n.x + n.w / 2, n.y + n.h) for n in layout["nodes"]]

    for edge in layout["edges"]:
        pts = edge["points"]
        if len(pts) < 2:
            continue
        prims.append({"kind": "polyline", "points": pts, "dashed": bool(edge.get("dashed"))})
        prims.append({"kind": "arrow", "tip": pts[-1], "from": pts[-2]})
        if edge.get("both"):
            prims.append({"kind": "arrow", "tip": pts[0], "from": pts[1]})
        for p in pts:
            track(*p)
        if edge.get("label"):
            pending_labels.append((edge["label"], pts, bool(edge.get("back"))))

    for node in layout["nodes"]:
        left, top = node.x - node.w / 2, node.y
        prims.append({"kind": "shape", "shape": node.shape, "x": left, "y": top, "w": node.w, "h": node.h})
        if node.lines:
            prims.append({"kind": "text", "x": node.x, "y": node.cy, "lines": node.lines, "anchor": "middle", "size": FONT})
        track(left, top)
        track(left + node.w, top + node.h)
        if node.ref:
            if node.shape == "decision":
                t_edge = 0.65
                rx = node.x + (node.w / 2) * t_edge
                ry = top + (node.h / 2) * t_edge
            else:
                rx = left + node.w
                ry = top + min(node.h * 0.34, 22)
            leader, end = make_s_leader(rx, ry, dx=28.0, dy=-12.0)
            prims.append(leader)
            prims.append({"kind": "text", "x": end[0] + 4, "y": end[1] - 1, "lines": [node.ref], "anchor": "start", "size": FONT})
            rw = text_units(node.ref) * FONT
            node_rects.append((end[0], end[1] - FONT * 0.7, end[0] + 4 + rw, end[1] + FONT * 0.6))
            track(end[0] + 4 + rw, end[1] - 1 - FONT * 0.6)

    for label, pts, is_back in pending_labels:
        lx, ly = place_label(label, pts, node_rects, prefer_last=is_back and text_units(label) > 2)
        size = FONT - 4
        lw = text_units(label) * size
        prims.append({"kind": "bgrect", "x": lx - 2, "y": ly - size * 0.6, "w": lw + 4, "h": size * 1.2})
        prims.append({"kind": "text", "x": lx, "y": ly, "lines": [label], "anchor": "start", "size": size})
        track(lx + lw, ly - size * 0.6)
        track(lx, ly + size * 0.6)

    container = layout.get("container")
    if container and xs:
        pad = 26
        label = str(container.get("label") or "").strip()
        top_extra = LINE_H + 6 if label else 0
        left, top = min(xs) - pad, min(ys) - pad - top_extra
        right, bottom = max(xs) + pad, max(ys) + pad
        prims.insert(0, {"kind": "shape", "shape": "process", "x": left, "y": top, "w": right - left, "h": bottom - top})
        if label:
            prims.append({"kind": "text", "x": left + 14, "y": top + 6 + LINE_H / 2, "lines": [label], "anchor": "start", "size": FONT})
        if container.get("ref"):
            ref = str(container["ref"])
            leader, end = make_s_leader(right, top + 8, dx=28.0, dy=-12.0)
            prims.append(leader)
            prims.append({"kind": "text", "x": end[0] + 4, "y": end[1] - 1, "lines": [ref], "anchor": "start", "size": FONT})
            track(end[0] + 4 + text_units(ref) * FONT, end[1] - 1 - FONT * 0.6)
        track(left, top)
        track(right, bottom)

    bbox = (min(xs), min(ys), max(xs), max(ys)) if xs else (0.0, 0.0, 1.0, 1.0)
    return prims, bbox


def place_label(
    label: str,
    pts: list[tuple[float, float]],
    node_rects: list[tuple[float, float, float, float]],
    prefer_last: bool = False,
) -> tuple[float, float]:
    size = FONT - 4
    lw, lh = text_units(label) * size, size * 1.2

    def clear(x: float, y: float) -> bool:
        box = (x - 3, y - lh / 2 - 3, x + lw + 3, y + lh / 2 + 3)
        return not any(box[0] < r[2] and box[2] > r[0] and box[1] < r[3] and box[3] > r[1] for r in node_rects)

    legs = list(zip(pts, pts[1:]))
    if prefer_last:
        legs = [legs[-1]] + legs[:-1]
    elif text_units(label) > 2:
        legs.sort(key=lambda ab: -math.hypot(ab[1][0] - ab[0][0], ab[1][1] - ab[0][1]))
    candidates: list[tuple[float, float]] = []
    for (x0, y0), (x1, y1) in legs:
        if abs(x0 - x1) < 0.5:
            for t in ((0.25, 0.5, 0.75) if text_units(label) > 2 else (0.0, 0.3, 0.6)):
                yy = y0 + (y1 - y0) * t + (lh / 2 + 4 if t == 0.0 and y1 > y0 else 0) - (lh / 2 + 4 if t == 0.0 and y1 < y0 else 0)
                candidates += [(x0 + 7, yy), (x0 - 7 - lw, yy)]
        else:
            xm = min(x0, x1) + abs(x1 - x0) * 0.5 - lw / 2
            candidates += [(xm, y0 - lh / 2 - 4), (xm, y0 + lh / 2 + 4)]
    for x, y in candidates:
        if clear(x, y):
            return x, y
    return candidates[0] if candidates else (pts[0][0] + 7, pts[0][1])


# ---------------------------------------------------------------------------
# Engine 2: Layered Architecture Layout (`layered`)
# ---------------------------------------------------------------------------

def build_layered_primitives(fig: dict[str, Any]) -> tuple[list[dict[str, Any]], tuple[float, float, float, float], dict[str, Any]]:
    groups = fig.get("groups") or []
    raw_nodes = fig.get("nodes") or []
    edges = fig.get("edges") or []
    if not groups:
        raise FigureLayoutError(f"图{fig['figure_no']}: layered 图缺少 groups 定义。")
    if not raw_nodes:
        raise FigureLayoutError(f"图{fig['figure_no']}: layered 图缺少 nodes 定义。")

    nodes: dict[str, Node] = {}
    group_nodes: dict[str, list[Node]] = {g["id"]: [] for g in groups}
    for i, raw in enumerate(raw_nodes):
        nid = raw["id"]
        gid = raw.get("group")
        if gid not in group_nodes:
            raise FigureLayoutError(f"图{fig['figure_no']}: 节点 {nid} 的分组 {gid} 不存在。")
        nd = Node(nid, raw["label"], raw.get("shape", "process"), raw.get("ref"), order_hint=i, group=gid)
        nodes[nid] = nd
        group_nodes[gid].append(nd)

    size_graph_nodes(list(nodes.values()), "layered")
    # Make uniform box width per figure reasonable
    max_w = max(n.w for n in nodes.values())
    for n in nodes.values():
        n.w = max_w

    group_pad_x = 42.0
    group_pad_top = 30.0
    group_pad_bottom = 22.0
    layer_gap = 64.0
    node_h_gap = 44.0

    # Calculate each group width so all groups share the same outer width
    group_widths = []
    for g in groups:
        gns = group_nodes[g["id"]]
        row_w = sum(n.w + n.ref_space for n in gns) + max(0, len(gns) - 1) * node_h_gap
        title_w = text_units(str(g.get("label", ""))) * FONT + 40
        group_widths.append(max(row_w + 2 * group_pad_x, title_w + 2 * group_pad_x, 320.0))
    total_w = max(group_widths)

    prims: list[dict[str, Any]] = []
    xs: list[float] = []
    ys: list[float] = []

    def track(x: float, y: float) -> None:
        xs.append(x)
        ys.append(y)

    group_rects: dict[str, tuple[float, float, float, float]] = {}
    group_index = {g["id"]: idx for idx, g in enumerate(groups)}
    y = 0.0

    for g in groups:
        gid = g["id"]
        gns = group_nodes[gid]
        row_h = max((n.h for n in gns), default=64.0)
        box_h = group_pad_top + row_h + group_pad_bottom
        left = -total_w / 2
        right = total_w / 2
        group_rects[gid] = (left, y, right, y + box_h)

        # Dashed outer box for layer; place layer label cleanly on the top-left border with white bg
        prims.append({"kind": "shape", "shape": "dashed_rect", "x": left, "y": y, "w": total_w, "h": box_h})
        glabel = str(g.get("label") or "").strip()
        if glabel:
            gw = text_units(glabel) * (FONT - 2)
            prims.append({"kind": "bgrect", "x": left + 12, "y": y - (FONT - 2) * 0.65, "w": gw + 12, "h": (FONT - 2) * 1.3})
            prims.append({"kind": "text", "x": left + 18, "y": y, "lines": [glabel], "anchor": "start", "size": FONT - 2})
            track(left + 12, y - (FONT - 2) * 0.65)
        if g.get("ref"):
            ref = str(g["ref"])
            leader, end = make_s_leader(right, y + 6, dx=28.0, dy=-12.0)
            prims.append(leader)
            prims.append({"kind": "text", "x": end[0] + 4, "y": end[1] - 1, "lines": [ref], "anchor": "start", "size": FONT})
            track(end[0] + 4 + text_units(ref) * FONT, end[1] - 1 - FONT * 0.6)
        track(left, y)
        track(right, y + box_h)

        # Place nodes evenly inside layer
        total_nodes_w = sum(n.w + n.ref_space for n in gns) + max(0, len(gns) - 1) * node_h_gap
        cur_x = -total_nodes_w / 2
        for n in gns:
            n.x = cur_x + n.w / 2
            n.y = y + group_pad_top + (row_h - n.h) / 2
            cur_x += n.w + n.ref_space + node_h_gap

        y += box_h + layer_gap

    # Route edges cleanly between layers or within the same layer
    gap_edge_buckets: dict[int, list[dict[str, Any]]] = {}
    side_lane_right = 0
    for edge in edges:
        src = nodes[edge["from"]]
        dst = nodes[edge["to"]]
        gs, gd = group_index[src.group], group_index[dst.group]
        if gs == gd:
            # Horizontal edge inside same layer
            if src.x < dst.x:
                pts = [(src.x + src.w / 2, src.cy), (dst.x - dst.w / 2, dst.cy)]
            else:
                pts = [(src.x - src.w / 2, src.cy), (dst.x + dst.w / 2, dst.cy)]
            edge["_pts"] = pts
        elif gd == gs + 1:
            gap_edge_buckets.setdefault(gs, []).append(edge)
        elif gs == gd + 1:
            gap_edge_buckets.setdefault(gd, []).append(edge)
        else:
            # Multi-layer skip: route cleanly along the right side outside layer boxes
            lane_x = total_w / 2 + 28 + side_lane_right * 20
            side_lane_right += 1
            pts = [(src.x + src.w / 2, src.cy), (lane_x, src.cy), (lane_x, dst.cy), (dst.x + dst.w / 2, dst.cy)]
            edge["_pts"] = pts

    # Assign channels for adjacent-layer edges
    for gap_idx, bucket in gap_edge_buckets.items():
        g_top = group_rects[groups[gap_idx]["id"]][3]
        g_bot = group_rects[groups[gap_idx + 1]["id"]][1]
        for i, edge in enumerate(bucket):
            src, dst = nodes[edge["from"]], nodes[edge["to"]]
            down = group_index[src.group] < group_index[dst.group]
            sy = src.y + src.h if down else src.y
            dy = dst.y if down else dst.y + dst.h
            if abs(src.x - dst.x) < 1.0:
                pts = [(src.x, sy), (dst.x, dy)]
            else:
                cy = g_top + (g_bot - g_top) * (i + 1) / (len(bucket) + 1)
                pts = [(src.x, sy), (src.x, cy), (dst.x, cy), (dst.x, dy)]
            edge["_pts"] = simplify(pts)

    node_rects = [(n.x - n.w / 2, n.y, n.x + n.w / 2, n.y + n.h) for n in nodes.values()]
    pending_labels: list[tuple[str, list[tuple[float, float]]]] = []

    for edge in edges:
        pts = edge.get("_pts") or []
        if len(pts) < 2:
            continue
        prims.append({"kind": "polyline", "points": pts, "dashed": bool(edge.get("dashed"))})
        prims.append({"kind": "arrow", "tip": pts[-1], "from": pts[-2]})
        if edge.get("both"):
            prims.append({"kind": "arrow", "tip": pts[0], "from": pts[1]})
        for p in pts:
            track(*p)
        if edge.get("label"):
            pending_labels.append((edge["label"], pts))

    for node in nodes.values():
        left, top = node.x - node.w / 2, node.y
        prims.append({"kind": "shape", "shape": node.shape, "x": left, "y": top, "w": node.w, "h": node.h})
        prims.append({"kind": "text", "x": node.x, "y": node.cy, "lines": node.lines, "anchor": "middle", "size": FONT})
        if node.ref:
            rx = left + node.w
            ry = top + min(node.h * 0.34, 22)
            leader, end = make_s_leader(rx, ry, dx=28.0, dy=-12.0)
            prims.append(leader)
            prims.append({"kind": "text", "x": end[0] + 4, "y": end[1] - 1, "lines": [node.ref], "anchor": "start", "size": FONT - 2})
            track(end[0] + 4 + text_units(node.ref) * FONT, end[1] - 1 - FONT * 0.6)

    for label, pts in pending_labels:
        lx, ly = place_label(label, pts, node_rects)
        size = FONT - 4
        lw = text_units(label) * size
        prims.append({"kind": "bgrect", "x": lx - 2, "y": ly - size * 0.6, "w": lw + 4, "h": size * 1.2})
        prims.append({"kind": "text", "x": lx, "y": ly, "lines": [label], "anchor": "start", "size": size})
        track(lx + lw, ly - size * 0.6)

    bbox = (min(xs), min(ys), max(xs), max(ys)) if xs else (0.0, 0.0, 1.0, 1.0)
    meta = {"nodes": len(nodes), "edges": len(edges), "back_edges": 0, "warnings": []}
    return prims, bbox, meta


# ---------------------------------------------------------------------------
# Engine 3: Sequence Diagram Layout (`sequence`)
# ---------------------------------------------------------------------------

def build_sequence_primitives(fig: dict[str, Any]) -> tuple[list[dict[str, Any]], tuple[float, float, float, float], dict[str, Any]]:
    participants = fig.get("participants") or []
    messages = fig.get("messages") or []
    if len(participants) < 2:
        raise FigureLayoutError(f"图{fig['figure_no']}: 时序图至少需要 2 个参与者。")

    p_boxes: dict[str, dict[str, Any]] = {}
    p_order: list[str] = []
    for p in participants:
        pid = p["id"]
        lines = wrap_text(p["label"], 9)
        w = max(130.0, max(text_units(l) for l in lines) * FONT + 2 * PAD_X)
        h = max(56.0, len(lines) * LINE_H + 20)
        ref = p.get("ref")
        ref_w = (26 + text_units(ref) * FONT) if ref else 0.0
        p_boxes[pid] = {"id": pid, "lines": lines, "w": w, "h": h, "ref": ref, "ref_w": ref_w, "x": 0.0}
        p_order.append(pid)

    header_h = max(b["h"] for b in p_boxes.values())

    # Determine spacing between adjacent participants based on longest message label
    col_gap = 210.0
    for m in messages:
        if isinstance(m, dict) and m.get("from") in p_boxes and m.get("to") in p_boxes and m["from"] != m["to"]:
            i1, i2 = p_order.index(m["from"]), p_order.index(m["to"])
            span_cols = abs(i2 - i1)
            lbl_w = text_units(str(m.get("label") or "")) * (FONT - 3) + 48
            needed = lbl_w / max(1, span_cols)
            col_gap = max(col_gap, needed)

    cur_x = 0.0
    for idx, pid in enumerate(p_order):
        b = p_boxes[pid]
        if idx == 0:
            b["x"] = 0.0
        else:
            prev = p_boxes[p_order[idx - 1]]
            min_step = prev["w"] / 2 + prev["ref_w"] + 40 + b["w"] / 2
            cur_x += max(col_gap, min_step)
            b["x"] = cur_x

    prims: list[dict[str, Any]] = []
    xs: list[float] = []
    ys: list[float] = []

    def track(x: float, y: float) -> None:
        xs.append(x)
        ys.append(y)

    # First pass: compute vertical positions of messages and frames
    y = header_h + 44.0
    row_step = 56.0
    frame_stack: list[dict[str, Any]] = []
    completed_frames: list[dict[str, Any]] = []
    msg_draws: list[dict[str, Any]] = []

    for m in messages:
        if not isinstance(m, dict):
            continue
        kind = str(m.get("kind") or "msg").lower()
        if kind in {"alt", "loop", "opt"}:
            frame_stack.append({"kind": kind, "label": str(m.get("label") or ""), "top": y - 16, "elses": []})
            y += 38.0
        elif kind == "else":
            if frame_stack:
                frame_stack[-1]["elses"].append({"y": y - 12, "label": str(m.get("label") or "")})
                y += 30.0
        elif kind == "end":
            if frame_stack:
                fr = frame_stack.pop()
                fr["bottom"] = y - 10
                completed_frames.append(fr)
                y += 22.0
        else:
            frm, to = m.get("from"), m.get("to")
            if frm not in p_boxes or to not in p_boxes:
                raise FigureLayoutError(f"图{fig['figure_no']}: 消息引用未知参与者 {frm}->{to}。")
            msg_draws.append({
                "from": frm,
                "to": to,
                "label": str(m.get("label") or ""),
                "dashed": bool(m.get("dashed") or m.get("style") == "dashed"),
                "y": y,
            })
            y += row_step + (18.0 if frm == to else 0.0)

    while frame_stack:
        fr = frame_stack.pop()
        fr["bottom"] = y - 10
        completed_frames.append(fr)

    lifeline_bottom = y + 10.0

    # Draw lifelines first (behind everything)
    for pid in p_order:
        b = p_boxes[pid]
        prims.append({"kind": "line", "points": [(b["x"], header_h), (b["x"], lifeline_bottom)], "dashed": True})
        track(b["x"] - b["w"] / 2, 0.0)
        track(b["x"] + b["w"] / 2 + b["ref_w"], lifeline_bottom)

    # Compute right edge including any self-call on the rightmost participant
    rightmost_pid = p_order[-1]
    extra_right = 0.0
    for md in msg_draws:
        if md["from"] == md["to"] == rightmost_pid:
            lw = text_units(md["label"]) * (FONT - 3)
            extra_right = max(extra_right, 54.0 + 16.0 + lw)

    # Draw alt/loop/opt frames (transparent fill so lifelines remain continuous)
    left_edge = p_boxes[p_order[0]]["x"] - p_boxes[p_order[0]]["w"] / 2 - 14
    right_edge = max(
        p_boxes[rightmost_pid]["x"] + p_boxes[rightmost_pid]["w"] / 2 + 14,
        p_boxes[rightmost_pid]["x"] + extra_right + 16,
    )
    for fr in completed_frames:
        fx, fy = left_edge, fr["top"]
        fw, fh = right_edge - left_edge, fr["bottom"] - fr["top"]
        prims.append({"kind": "shape", "shape": "frame_rect", "x": fx, "y": fy, "w": fw, "h": fh})
        tab_text = fr["kind"]
        tab_w = max(56.0, text_units(tab_text) * (FONT - 4) + 22)
        tab_h = 26.0
        prims.append({"kind": "bgrect", "x": fx + 1, "y": fy + 1, "w": tab_w, "h": tab_h})
        prims.append({
            "kind": "line",
            "points": [(fx, fy + tab_h), (fx + tab_w - 8, fy + tab_h), (fx + tab_w, fy + tab_h - 8), (fx + tab_w, fy)],
            "dashed": False,
        })
        prims.append({"kind": "text", "x": fx + tab_w / 2 - 2, "y": fy + tab_h / 2, "lines": [tab_text], "anchor": "middle", "size": FONT - 4})
        if fr["label"]:
            cond = f"[{fr['label']}]"
            cw = text_units(cond) * (FONT - 4)
            prims.append({"kind": "bgrect", "x": fx + tab_w + 8, "y": fy + 3, "w": cw + 6, "h": 22})
            prims.append({"kind": "text", "x": fx + tab_w + 11, "y": fy + 14, "lines": [cond], "anchor": "start", "size": FONT - 4})
        for el in fr["elses"]:
            prims.append({"kind": "line", "points": [(fx, el["y"]), (fx + fw, el["y"])], "dashed": True})
            if el["label"]:
                cond = f"[{el['label']}]"
                cw = text_units(cond) * (FONT - 4)
                prims.append({"kind": "bgrect", "x": fx + 10, "y": el["y"] + 4, "w": cw + 6, "h": 22})
                prims.append({"kind": "text", "x": fx + 13, "y": el["y"] + 15, "lines": [cond], "anchor": "start", "size": FONT - 4})
        track(fx, fy)
        track(fx + fw, fy + fh)

    # Draw participant header boxes
    for pid in p_order:
        b = p_boxes[pid]
        bx = b["x"] - b["w"] / 2
        by = (header_h - b["h"]) / 2
        prims.append({"kind": "shape", "shape": "process", "x": bx, "y": by, "w": b["w"], "h": b["h"]})
        prims.append({"kind": "text", "x": b["x"], "y": by + b["h"] / 2, "lines": b["lines"], "anchor": "middle", "size": FONT})
        if b["ref"]:
            rx = bx + b["w"]
            ry = by + min(b["h"] * 0.34, 20)
            leader, end = make_s_leader(rx, ry, dx=28.0, dy=-12.0)
            prims.append(leader)
            prims.append({"kind": "text", "x": end[0] + 4, "y": end[1] - 1, "lines": [b["ref"]], "anchor": "start", "size": FONT - 2})
            track(end[0] + 4 + text_units(b["ref"]) * FONT, end[1] - 1 - FONT * 0.6)

    # Draw messages
    msg_font = FONT - 3
    for md in msg_draws:
        x1 = p_boxes[md["from"]]["x"]
        x2 = p_boxes[md["to"]]["x"]
        my = md["y"]
        if md["from"] == md["to"]:
            loop_w = 54.0
            loop_h = 28.0
            pts = [(x1, my), (x1 + loop_w, my), (x1 + loop_w, my + loop_h), (x1, my + loop_h)]
            prims.append({"kind": "polyline", "points": pts, "dashed": md["dashed"]})
            prims.append({"kind": "arrow", "tip": pts[-1], "from": pts[-2]})
            if md["label"]:
                lw = text_units(md["label"]) * msg_font
                lx = x1 + loop_w + 8
                ly = my + loop_h / 2
                prims.append({"kind": "bgrect", "x": lx - 2, "y": ly - msg_font * 0.6, "w": lw + 4, "h": msg_font * 1.2})
                prims.append({"kind": "text", "x": lx, "y": ly, "lines": [md["label"]], "anchor": "start", "size": msg_font})
                track(lx + lw, ly)
        else:
            pts = [(x1, my), (x2, my)]
            prims.append({"kind": "polyline", "points": pts, "dashed": md["dashed"]})
            prims.append({"kind": "arrow", "tip": pts[-1], "from": pts[0]})
            if md["label"]:
                lw = text_units(md["label"]) * msg_font
                xm = (x1 + x2) / 2
                ly = my - msg_font * 0.72
                prims.append({"kind": "bgrect", "x": xm - lw / 2 - 3, "y": ly - msg_font * 0.6, "w": lw + 6, "h": msg_font * 1.2})
                prims.append({"kind": "text", "x": xm, "y": ly, "lines": [md["label"]], "anchor": "middle", "size": msg_font})

    bbox = (min(xs), min(ys), max(xs), max(ys)) if xs else (0.0, 0.0, 1.0, 1.0)
    meta = {"nodes": len(participants), "edges": len(msg_draws), "back_edges": 0, "warnings": []}
    return prims, bbox, meta


# ---------------------------------------------------------------------------
# Shared SVG & PNG Renderers (pure black on white, solid & dashed lines)
# ---------------------------------------------------------------------------

def arrow_polygon(tip: tuple[float, float], frm: tuple[float, float]) -> list[tuple[float, float]]:
    angle = math.atan2(tip[1] - frm[1], tip[0] - frm[0])
    bx = tip[0] - ARROW_LEN * math.cos(angle)
    by = tip[1] - ARROW_LEN * math.sin(angle)
    perp = angle + math.pi / 2
    return [
        tip,
        (bx + ARROW_HALF * math.cos(perp), by + ARROW_HALF * math.sin(perp)),
        (bx - ARROW_HALF * math.cos(perp), by - ARROW_HALF * math.sin(perp)),
    ]


def shorten_for_arrow(points: list[tuple[float, float]], at_end: bool, at_start: bool) -> list[tuple[float, float]]:
    pts = list(points)

    def pull(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
        dx, dy = a[0] - b[0], a[1] - b[1]
        dist = math.hypot(dx, dy) or 1.0
        cut = min(ARROW_LEN - 2, dist)
        return (a[0] - dx / dist * cut, a[1] - dy / dist * cut)

    if at_end and len(pts) >= 2:
        pts[-1] = pull(pts[-1], pts[-2])
    if at_start and len(pts) >= 2:
        pts[0] = pull(pts[0], pts[1])
    return pts


def fmt(v: float) -> str:
    return f"{v:.1f}".rstrip("0").rstrip(".")


def render_svg(prims: list[dict[str, Any]], bbox: tuple[float, float, float, float]) -> tuple[str, int, int]:
    ox, oy = MARGIN - bbox[0], MARGIN - bbox[1]
    width = math.ceil(bbox[2] - bbox[0] + 2 * MARGIN)
    height = math.ceil(bbox[3] - bbox[1] + 2 * MARGIN)
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#ffffff"/>',
    ]
    arrows = [p for p in prims if p["kind"] == "arrow"]
    tips = {tuple(a["tip"]) for a in arrows}

    for prim in prims:
        kind = prim["kind"]
        if kind == "shape":
            x, y, w, h = prim["x"] + ox, prim["y"] + oy, prim["w"], prim["h"]
            sh = prim["shape"]
            if sh == "decision":
                pts = [(x + w / 2, y), (x + w, y + h / 2), (x + w / 2, y + h), (x, y + h / 2)]
                out.append(f'<polygon points="{" ".join(f"{fmt(a)},{fmt(b)}" for a, b in pts)}" fill="#ffffff" stroke="#000000" stroke-width="{STROKE}"/>')
            elif sh == "start":
                r = min(w, h) / 2 * 0.65
                out.append(f'<circle cx="{fmt(x + w / 2)}" cy="{fmt(y + h / 2)}" r="{fmt(r)}" fill="#000000" stroke="#000000" stroke-width="{STROKE}"/>')
            elif sh == "end":
                r_out = min(w, h) / 2 * 0.85
                r_in = r_out * 0.52
                out.append(f'<circle cx="{fmt(x + w / 2)}" cy="{fmt(y + h / 2)}" r="{fmt(r_out)}" fill="#ffffff" stroke="#000000" stroke-width="{STROKE}"/>')
                out.append(f'<circle cx="{fmt(x + w / 2)}" cy="{fmt(y + h / 2)}" r="{fmt(r_in)}" fill="#000000"/>')
            elif sh == "dashed_rect":
                out.append(f'<rect x="{fmt(x)}" y="{fmt(y)}" width="{fmt(w)}" height="{fmt(h)}" fill="#ffffff" stroke="#000000" stroke-width="{STROKE}" stroke-dasharray="8,5"/>')
            elif sh == "frame_rect":
                out.append(f'<rect x="{fmt(x)}" y="{fmt(y)}" width="{fmt(w)}" height="{fmt(h)}" fill="none" stroke="#000000" stroke-width="{STROKE}"/>')
            else:
                rx = h / 2 if sh == "terminal" else (12.0 if sh == "rounded" else 0.0)
                out.append(f'<rect x="{fmt(x)}" y="{fmt(y)}" width="{fmt(w)}" height="{fmt(h)}" rx="{fmt(rx)}" ry="{fmt(rx)}" fill="#ffffff" stroke="#000000" stroke-width="{STROKE}"/>')
        elif kind == "bgrect":
            out.append(f'<rect x="{fmt(prim["x"] + ox)}" y="{fmt(prim["y"] + oy)}" width="{fmt(prim["w"])}" height="{fmt(prim["h"])}" fill="#ffffff" stroke="none"/>')
        elif kind in {"polyline", "line"}:
            pts = prim["points"]
            if kind == "polyline":
                pts = shorten_for_arrow(pts, tuple(pts[-1]) in tips, tuple(pts[0]) in tips)
            sw = STROKE if kind == "polyline" else STROKE - 0.5
            dash = ' stroke-dasharray="7,5"' if prim.get("dashed") else ""
            out.append(f'<polyline points="{" ".join(f"{fmt(a + ox)},{fmt(b + oy)}" for a, b in pts)}" fill="none" stroke="#000000" stroke-width="{sw}"{dash}/>')
        elif kind == "curve":
            p0, ctrl, p1 = prim["points"]
            sw = STROKE - 0.5
            out.append(
                f'<path d="M {fmt(p0[0] + ox)},{fmt(p0[1] + oy)} '
                f'Q {fmt(ctrl[0] + ox)},{fmt(ctrl[1] + oy)} {fmt(p1[0] + ox)},{fmt(p1[1] + oy)}" '
                f'fill="none" stroke="#000000" stroke-width="{sw}"/>'
            )
        elif kind == "cubic":
            p0, c1, c2, p3 = prim["points"]
            sw = STROKE - 0.5
            out.append(
                f'<path d="M {fmt(p0[0] + ox)},{fmt(p0[1] + oy)} '
                f'C {fmt(c1[0] + ox)},{fmt(c1[1] + oy)} {fmt(c2[0] + ox)},{fmt(c2[1] + oy)} {fmt(p3[0] + ox)},{fmt(p3[1] + oy)}" '
                f'fill="none" stroke="#000000" stroke-width="{sw}"/>'
            )
        elif kind == "arrow":
            poly = arrow_polygon(prim["tip"], prim["from"])
            out.append(f'<polygon points="{" ".join(f"{fmt(a + ox)},{fmt(b + oy)}" for a, b in poly)}" fill="#000000" stroke="none"/>')
        elif kind == "text":
            size = prim["size"]
            lines = prim["lines"]
            line_h = LINE_H * size / FONT
            start = prim["y"] - (len(lines) - 1) * line_h / 2
            for i, line in enumerate(lines):
                yy = start + i * line_h + size * 0.36
                out.append(
                    f'<text x="{fmt(prim["x"] + ox)}" y="{fmt(yy + oy)}" text-anchor="{prim["anchor"]}" '
                    f'font-family="{SVG_FONT_FAMILY}" font-size="{size}" fill="#000000">{escape(line)}</text>'
                )
    out.append("</svg>")
    return "\n".join(out) + "\n", width, height


def draw_dashed_polyline(draw, pts: list[tuple[float, float]], width: int, dash: float = 14.0, gap: float = 10.0) -> None:
    for a, b in zip(pts, pts[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        dist = math.hypot(dx, dy)
        if dist < 0.5:
            continue
        ux, uy = dx / dist, dy / dist
        pos = 0.0
        while pos < dist:
            end = min(pos + dash, dist)
            p0 = (a[0] + ux * pos, a[1] + uy * pos)
            p1 = (a[0] + ux * end, a[1] + uy * end)
            draw.line([p0, p1], fill=0, width=width)
            pos += dash + gap


def render_png(prims: list[dict[str, Any]], bbox: tuple[float, float, float, float], output: Path) -> None:
    from PIL import Image, ImageDraw

    s = PNG_SCALE
    ox, oy = MARGIN - bbox[0], MARGIN - bbox[1]
    width = math.ceil((bbox[2] - bbox[0] + 2 * MARGIN) * s)
    height = math.ceil((bbox[3] - bbox[1] + 2 * MARGIN) * s)
    image = Image.new("L", (width, height), 255)
    draw = ImageDraw.Draw(image)
    fonts: dict[int, Any] = {}

    def font(size: int):
        if size not in fonts:
            fonts[size] = load_cjk_font(int(size * s))
        return fonts[size]

    def tp(p: tuple[float, float]) -> tuple[float, float]:
        return ((p[0] + ox) * s, (p[1] + oy) * s)

    arrows = [p for p in prims if p["kind"] == "arrow"]
    tips = {tuple(a["tip"]) for a in arrows}
    lw = max(1, int(round(STROKE * s)))

    for prim in prims:
        kind = prim["kind"]
        if kind == "shape":
            x0, y0 = tp((prim["x"], prim["y"]))
            x1, y1 = tp((prim["x"] + prim["w"], prim["y"] + prim["h"]))
            sh = prim["shape"]
            if sh == "decision":
                pts = [((x0 + x1) / 2, y0), (x1, (y0 + y1) / 2), ((x0 + x1) / 2, y1), (x0, (y0 + y1) / 2)]
                draw.polygon(pts, fill=255)
                draw.line(pts + [pts[0]], fill=0, width=lw, joint="curve")
            elif sh == "start":
                cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                r = min(x1 - x0, y1 - y0) / 2 * 0.65
                draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=0, outline=0, width=lw)
            elif sh == "end":
                cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
                r_out = min(x1 - x0, y1 - y0) / 2 * 0.85
                r_in = r_out * 0.52
                draw.ellipse((cx - r_out, cy - r_out, cx + r_out, cy + r_out), fill=255, outline=0, width=lw)
                draw.ellipse((cx - r_in, cy - r_in, cx + r_in, cy + r_in), fill=0)
            elif sh == "dashed_rect":
                draw.rectangle((x0, y0, x1, y1), fill=255)
                draw_dashed_polyline(draw, [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)], lw, dash=16, gap=10)
            elif sh == "frame_rect":
                draw.rectangle((x0, y0, x1, y1), outline=0, width=lw, fill=None)
            elif sh == "terminal":
                draw.rounded_rectangle((x0, y0, x1, y1), radius=(y1 - y0) / 2, outline=0, width=lw, fill=255)
            elif sh == "rounded":
                draw.rounded_rectangle((x0, y0, x1, y1), radius=12 * s, outline=0, width=lw, fill=255)
            else:
                draw.rectangle((x0, y0, x1, y1), outline=0, width=lw, fill=255)
        elif kind == "bgrect":
            x0, y0 = tp((prim["x"], prim["y"]))
            x1, y1 = tp((prim["x"] + prim["w"], prim["y"] + prim["h"]))
            draw.rectangle((x0, y0, x1, y1), fill=255)
        elif kind in {"polyline", "line"}:
            pts = prim["points"]
            if kind == "polyline":
                pts = shorten_for_arrow(pts, tuple(pts[-1]) in tips, tuple(pts[0]) in tips)
            w_px = lw if kind == "polyline" else max(1, int(round((STROKE - 0.5) * s)))
            tpts = [tp(p) for p in pts]
            if prim.get("dashed"):
                draw_dashed_polyline(draw, tpts, w_px, dash=14, gap=10)
            else:
                draw.line(tpts, fill=0, width=w_px, joint="curve")
        elif kind == "curve":
            p0, ctrl, p1 = [tp(p) for p in prim["points"]]
            steps = 20
            cpts = []
            for k in range(steps + 1):
                t = k / steps
                mt = 1.0 - t
                cx = mt * mt * p0[0] + 2 * mt * t * ctrl[0] + t * t * p1[0]
                cy = mt * mt * p0[1] + 2 * mt * t * ctrl[1] + t * t * p1[1]
                cpts.append((cx, cy))
            w_px = max(1, int(round((STROKE - 0.5) * s)))
            draw.line(cpts, fill=0, width=w_px, joint="curve")
        elif kind == "cubic":
            p0, c1, c2, p3 = [tp(p) for p in prim["points"]]
            steps = 24
            cpts = []
            for k in range(steps + 1):
                t = k / steps
                mt = 1.0 - t
                cx = (mt ** 3) * p0[0] + 3 * (mt ** 2) * t * c1[0] + 3 * mt * (t ** 2) * c2[0] + (t ** 3) * p3[0]
                cy = (mt ** 3) * p0[1] + 3 * (mt ** 2) * t * c1[1] + 3 * mt * (t ** 2) * c2[1] + (t ** 3) * p3[1]
                cpts.append((cx, cy))
            w_px = max(1, int(round((STROKE - 0.5) * s)))
            draw.line(cpts, fill=0, width=w_px, joint="curve")
        elif kind == "arrow":
            draw.polygon([tp(p) for p in arrow_polygon(prim["tip"], prim["from"])], fill=0)
        elif kind == "text":
            size = prim["size"]
            f = font(size)
            lines = prim["lines"]
            line_h = LINE_H * size / FONT
            start = prim["y"] - (len(lines) - 1) * line_h / 2
            for i, line in enumerate(lines):
                cx, cy = tp((prim["x"], start + i * line_h))
                anchor = "mm" if prim["anchor"] == "middle" else "lm"
                draw.text((cx, cy), line, fill=0, font=f, anchor=anchor)

    image.save(output, dpi=(300, 300))


# ---------------------------------------------------------------------------
# Validation & Driver
# ---------------------------------------------------------------------------

def validate_rendered(
    fig: dict[str, Any],
    bbox: tuple[float, float, float, float],
    width: int,
    height: int,
    meta: dict[str, Any],
) -> dict[str, Any]:
    issues: list[str] = []
    warnings = list(meta.get("warnings") or [])

    # Check labels do not contain figure numbers
    if fig["type"] == "sequence":
        labels = [p.get("label", "") for p in fig.get("participants") or []]
    else:
        labels = [n.get("label", "") for n in fig.get("nodes") or []]
    for lbl in labels:
        if FIGURE_NO_RE.search(lbl):
            issues.append(f"图内文字含图号：{lbl}")

    content_w = bbox[2] - bbox[0]
    content_h = bbox[3] - bbox[1]
    w_ratio = round(content_w / width, 3) if width else 0.0
    h_ratio = round(content_h / height, 3) if height else 0.0
    scale_cm_per_px = min(PRINT_MAX_W_CM / width, PRINT_MAX_H_CM / height) if width and height else 0.0
    text_mm = round(FONT * 0.8 * scale_cm_per_px * 10, 2)
    if text_mm and text_mm < MIN_TEXT_MM:
        warnings.append(f"A4 缩放后字高约 {text_mm} mm（< {MIN_TEXT_MM} mm），建议拆图或精简文字")
    if meta["nodes"] > MAX_NODES_HINT:
        warnings.append(f"节点数 {meta['nodes']} > {MAX_NODES_HINT}，建议拆分主图与子图")

    return {
        "canvas_width": width,
        "canvas_height": height,
        "content_width_ratio": w_ratio,
        "content_height_ratio": h_ratio,
        "nodes": meta["nodes"],
        "edges": meta["edges"],
        "printed_text_mm": text_mm,
        "issues": issues,
        "warnings": warnings,
        "passes": not issues and w_ratio >= 0.8 and h_ratio >= 0.8 and text_mm >= MIN_TEXT_MM,
    }


def render_html_report(
    assets: list[dict[str, Any]],
    svg_contents: dict[int, str],
    messages: list[str],
    title: str = "专利说明书附图预览与校验报告",
) -> str:
    """Generate a clean self-contained HTML preview & validation report with inline SVGs."""
    cards: list[str] = []
    desc_lines: list[str] = []
    type_names = {
        "flowchart": "方法流程图",
        "block": "结构 / 框图",
        "layered": "分层架构图",
        "sequence": "时序交互图",
        "state": "状态机图",
    }
    ok_count = sum(1 for a in assets if a["validation"]["passes"])
    for a in assets:
        n = a["figure_no"]
        tname = type_names.get(a["type"], a["type"])
        v = a["validation"]
        ftitle = a.get("title") or f"本发明实施例的附图{n}"
        desc_lines.append(f"图{n}为{ftitle}；" if n < len(assets) else f"图{n}为{ftitle}。")
        badge_cls = "ok" if v["passes"] else "warn"
        badge_txt = "校验通过" if v["passes"] else "建议微调"
        svg_raw = svg_contents.get(n, "")
        # Strip XML declaration for inline HTML embedding
        svg_inline = re.sub(r"^<\?xml[^>]*\?>\s*", "", svg_raw)
        warns_html = ""
        if v["warnings"] or v["issues"]:
            items = "".join(f"<li>{escape(x)}</li>" for x in (v["issues"] + v["warnings"]))
            warns_html = f'<ul class="fig-notes">{items}</ul>'
        cards.append(
            f'<section class="fig-card">'
            f'<div class="fig-head">'
            f'<div class="fig-title-wrap"><span class="fig-no">图{n}</span>'
            f'<span class="fig-type">{escape(tname)}</span>'
            f'<span class="fig-name">{escape(ftitle)}</span></div>'
            f'<div class="fig-meta">'
            f'<span class="metric">字高 ≈ {v["printed_text_mm"]} mm</span>'
            f'<span class="metric">{v["nodes"]} 节点 / {v["edges"]} 连线</span>'
            f'<span class="badge {badge_cls}">{badge_txt}</span>'
            f'</div></div>'
            f'<div class="fig-canvas">{svg_inline}</div>'
            f'<div class="fig-caption">图{n}</div>'
            f'{warns_html}'
            f'</section>'
        )

    desc_block = "\n".join(desc_lines)
    summary_cls = "ok" if ok_count == len(assets) else "warn"
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<style>
:root{{--bg:#f5f7fb;--panel:#ffffff;--tint:#f8faff;--ink:#18243a;--muted:#53657f;--line:#e0e7f4;--ok-bg:#e7f8ee;--ok-fg:#167942;--warn-bg:#fff6e5;--warn-fg:#b45309;}}
*{{box-sizing:border-box}}
body{{margin:0;padding:24px;background:var(--bg);color:var(--ink);font:14px/1.65 "PingFang SC","HarmonyOS Sans SC","Source Han Sans SC","Microsoft YaHei",system-ui,sans-serif;-webkit-font-smoothing:antialiased;font-variant-numeric:tabular-nums lining-nums}}
.wrap{{max-width:980px;margin:0 auto;display:flex;flex-direction:column;gap:20px}}
.top-card{{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px}}
.top-row{{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}}
h1{{margin:0;font-size:20px;font-weight:600;line-height:1.35}}
.sub{{margin:8px 0 0;font-size:13px;color:var(--muted)}}
.badge{{display:inline-flex;align-items:center;height:24px;padding:0 10px;border-radius:999px;font-size:12px;font-weight:500}}
.badge.ok{{background:var(--ok-bg);color:var(--ok-fg)}}
.badge.warn{{background:var(--warn-bg);color:var(--warn-fg)}}
.desc-box{{margin-top:16px;padding:16px;background:var(--tint);border:1px solid var(--line);border-radius:10px}}
.desc-head{{display:flex;align-items:center;justify-content:space-between;margin-bottom:8px}}
.desc-head strong{{font-size:14px;font-weight:600}}
.copy-btn{{height:28px;padding:0 12px;border-radius:8px;border:1px solid var(--line);background:var(--panel);color:var(--ink);font-size:12px;font-weight:500;cursor:pointer}}
.copy-btn:hover{{background:var(--tint)}}
pre.desc-text{{margin:0;white-space:pre-wrap;font:13.5px/1.7 inherit;color:var(--ink)}}
.fig-card{{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px}}
.fig-head{{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding-bottom:14px;border-bottom:1px solid var(--line)}}
.fig-title-wrap{{display:flex;align-items:center;gap:8px;flex-wrap:wrap}}
.fig-no{{font-size:15px;font-weight:600}}
.fig-type{{font-size:12px;color:var(--muted);background:var(--tint);border:1px solid var(--line);border-radius:6px;padding:2px 8px}}
.fig-name{{font-size:13.5px;color:var(--ink)}}
.fig-meta{{display:flex;align-items:center;gap:10px;flex-wrap:wrap}}
.metric{{font-size:12px;color:var(--muted)}}
.fig-canvas{{margin:20px auto 12px;padding:16px;background:#ffffff;border:1px solid var(--line);border-radius:10px;display:flex;justify-content:center;overflow-x:auto}}
.fig-canvas svg{{max-width:100%;height:auto;display:block}}
.fig-caption{{text-align:center;font-size:14px;font-weight:500;color:var(--ink)}}
.fig-notes{{margin:12px 0 0;padding:10px 14px 10px 28px;background:var(--warn-bg);color:var(--warn-fg);border-radius:8px;font-size:12.5px}}
</style>
</head>
<body>
<div class="wrap">
  <div class="top-card">
    <div class="top-row">
      <h1>{escape(title)}</h1>
      <span class="badge {summary_cls}">共 {len(assets)} 张附图 · {ok_count}/{len(assets)} 张版面通过</span>
    </div>
    <p class="sub">纯黑白矢量线条图，符合国知局实施细则第21条规范。矢量图（SVG）与 300dpi 高清图（PNG）均可在右上角「交付件下载」中单独或打包下载。</p>
    <div class="desc-box">
      <div class="desc-head">
        <strong>附图说明（可直接复制到说明书）</strong>
        <button class="copy-btn" onclick="navigator.clipboard.writeText(document.getElementById('desc-text').innerText).then(()=>{{this.textContent='已复制';setTimeout(()=>this.textContent='复制全文',1500)}})">复制全文</button>
      </div>
      <pre class="desc-text" id="desc-text">{escape(desc_block)}</pre>
    </div>
  </div>
  {"".join(cards)}
</div>
</body>
</html>
"""


def render_all(
    data: dict[str, Any],
    output_dir: Path,
    prefix: str,
    png: bool = True,
    html_path: Path | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    figures = normalize_figures(data)
    if not figures:
        raise ValueError("JSON 中没有可绘制的附图（drawings 为空）。")
    output_dir.mkdir(parents=True, exist_ok=True)
    assets: list[dict[str, Any]] = []
    svg_contents: dict[int, str] = {}
    messages: list[str] = []

    for fig in figures:
        n = fig["figure_no"]
        ftype = fig["type"]
        try:
            if ftype == "sequence":
                prims, bbox, meta = build_sequence_primitives(fig)
            elif ftype == "layered":
                prims, bbox, meta = build_layered_primitives(fig)
            else:
                layout = layout_graph_figure(fig)
                prims, bbox = build_graph_primitives(layout)
                meta = {
                    "nodes": len(layout["nodes"]),
                    "edges": len(layout["edges"]),
                    "back_edges": layout["back_edges"],
                    "warnings": layout["warnings"],
                }
        except FigureLayoutError as exc:
            messages.append(f"ERROR: {exc}")
            continue

        svg_text, width, height = render_svg(prims, bbox)
        svg_contents[n] = svg_text
        svg_path = output_dir / f"{prefix}_图{n}.svg"
        svg_path.write_text(svg_text, encoding="utf-8")

        asset: dict[str, Any] = {
            "figure_no": n,
            "title": fig["title"],
            "type": ftype,
            "svg_path": str(svg_path.resolve()),
        }
        if png:
            png_path = svg_path.with_suffix(".png")
            try:
                render_png(prims, bbox, png_path)
                asset["png_path"] = str(png_path.resolve())
            except RuntimeError as exc:
                messages.append(f"ERROR: 图{n} PNG 生成失败: {exc}")

        val = validate_rendered(fig, bbox, width, height, meta)
        asset["validation"] = val
        for w in val["warnings"]:
            messages.append(f"WARNING: 图{n}: {w}")
        for iss in val["issues"]:
            messages.append(f"ERROR: 图{n}: {iss}")
        assets.append(asset)

    data["drawing_assets"] = assets
    if html_path is not None and assets:
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(render_html_report(assets, svg_contents, messages), encoding="utf-8")
    return assets, messages


def main() -> int:
    parser = argparse.ArgumentParser(description="Render CNIPA black-and-white patent drawings (SVG + PNG).")
    parser.add_argument("input", type=Path, help="Drawing spec JSON file.")
    parser.add_argument("-o", "--output-dir", type=Path, help="Output directory (default: input parent).")
    parser.add_argument("--prefix", help="Output filename prefix (default: input stem).")
    parser.add_argument("--no-png", action="store_true", help="Only render SVG files.")
    parser.add_argument("--html", type=Path, help="Optional HTML preview & validation report output path.")
    parser.add_argument("--update-json", action="store_true", help="Write drawing_assets back to input JSON.")
    args = parser.parse_args()

    data = read_json(args.input)
    out_dir = args.output_dir or args.input.parent
    prefix = args.prefix or re.sub(r"_(drawings|patent_content)$", "", args.input.stem)
    try:
        assets, messages = render_all(data, out_dir, prefix, png=not args.no_png, html_path=args.html)
    except ValueError as exc:
        eprint(f"ERROR: {exc}")
        return 2

    if args.update_json:
        write_json(args.input, data)

    for a in assets:
        v = a["validation"]
        status = "OK" if v["passes"] else "CHECK"
        print(
            f"图{a['figure_no']} ({a['type']}): {Path(a['svg_path']).name} | "
            f"{v['nodes']} nodes, {v['edges']} edges, text≈{v['printed_text_mm']}mm, "
            f"fill {v['content_width_ratio']}x{v['content_height_ratio']} [{status}]"
        )
    for m in messages:
        eprint(m)
    return 1 if any(m.startswith("ERROR:") for m in messages) else 0


if __name__ == "__main__":
    raise SystemExit(main())
