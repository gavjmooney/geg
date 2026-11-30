"""Purchase's symmetry metric (Purchase 2002, §5).

**PROVISIONAL.** This is a new metric for the library and its definition has
not yet been confirmed by Gavin (see `library_update_brief.md`). Open
decisions are tracked in `ISSUES.md` DQ-4.

Source
------
H. C. Purchase, "Metrics for Graph Drawing Aesthetics", Journal of Visual
Languages & Computing 13(5):501-516, 2002, §5: Fig. 3 (algorithm), Fig. 4
(Subgraph_Symmetry), §5.1 (perception assumptions) and Fig. 8 (P x Q
weighting). This module follows the paper. It does not follow the
`graph_metrics` repo implementation, which uses an indirect mirror test,
counts THRESHOLD in edge pairs and has only two node types, so its values
are not comparable.

Definition (paper, Fig. 3 / Fig. 4)
-----------------------------------
1. Bends-promote the drawing, D(G) -> D'(G). Curved and polyline edges
   become straight segments via `curves_promotion`, and their bend / sample
   points become nodes tagged `is_segment=True`.
2. Crosses-promote it, D'(G) -> D''(G). Every edge crossing becomes a node
   tagged `is_crossing=True`, and both edges are split there.
3. Candidate axes are the perpendicular bisectors of all node pairs of
   D''(G), as a set (duplicates removed).
4. For each axis A, edges e = (P, Q) and f = (X, Y) are *mirrored* if each
   end node, reflected across A, lands within TOLERANCE of its counterpart
   (P->X and Q->Y, or P->Y and Q->X). §5.1 assumption 5: "If the magnitude
   of the vector between a node and its mirrored counterpart is less than
   the tolerance value, the two nodes are deemed to be symmetric around the
   axis". A symmetric subgraph exists around A if at least THRESHOLD edges
   are mirrored.
5. SUB_SYM is the mean over mirrored edge pairs of P x Q. P (and likewise Q)
   is 1 if the mirrored end nodes are the same type and FRACTION otherwise.
   There are three types: real, bend (bends-promoted) and crossing
   (crosses-promoted). SUB_AREA is the convex-hull area of the subgraph.
6. Sym = sum(SUB_SYM * SUB_AREA) / max(WHOLE_AREA, sum(SUB_AREA)), where
   WHOLE_AREA is the convex-hull area of the promoted drawing. The result
   lies in [0, 1], 1 = most symmetric.

Paper defaults (its §9 examples): THRESHOLD = 2, TOLERANCE = 3 px,
FRACTION = 1/2. THRESHOLD counts mirrored *edges*, so a single mirrored pair
(two edges) is enough. `threshold=4` approximates the graph_metrics repo,
which counted pairs.

Where this implementation goes beyond or departs from the paper
---------------------------------------------------------------
- **Tolerance is a fraction of the node bounding-box diagonal** by default
  (`tolerance=0.001`, *provisional*), so the metric is scale-invariant.
  `pixel_tolerance=True` restores the paper's absolute units (drawing units
  / pixels; default 3). "Within tolerance" is tested as `<=`; the paper
  says "less than".
- **Collinear guard** (kept from the graph_metrics code, which the paper does
  not describe). Two edges meeting at a node that mirrors onto itself are not
  counted if their far ends are collinear with it. That shape is one straight
  line through the axis, split at the axis by a crossing, bend or degree-2
  node, which the unsplit line would not count as.
- **An edge is never its own mirror.** The paper is silent on this. Its
  assumption 6 calls a lone line trivially symmetric and expects it to be
  ignored.
- **Axis set:** bisectors are de-duplicated up to float noise
  (1e-9 x diagonal), not by exact float equality. Coincident node pairs
  generate no axis.
- **Each local symmetry counts once.** The paper generates one axis per
  node pair. A symmetry that holds only within tolerance (noisy,
  pixel-rounded or coincidental) therefore appears on several slightly
  different axes, one per mirrored node pair, and the paper would add its
  area each time. Here an axis is skipped if its set of mirrored edge pairs
  matches one already counted; see `_merge_duplicate_symmetries`. Exact
  drawings are unaffected.
- **Concurrent crossings:** crossing points within 1e-9 x diagonal share one
  crossing node. The paper treats k edges meeting at a point as one crossing
  point.
- **T-junctions:** a node lying on another edge's interior is not a
  crossing. This matches `edge_crossings`; the paper assumes it doesn't
  happen.
- **Ambiguous matching:** if both endpoint pairings match, P x Q uses the one
  with the smaller total reflection error.
- **Degenerate drawings** (zero hull area: empty, single node, collinear)
  return 0.0. The paper assumes a connected graph with at least one edge and
  no two nodes at the same coordinates.
- **Curves:** the paper predates curves. Curve sample points are typed as
  bends. *Provisional.*
- MultiGraph / DiGraph inputs are reduced to a simple undirected drawing, and
  self-loops are ignored.

Complexity
----------
The paper gives O(n^7) worst case. Here every one of the O(n^2) axes
reflects all nodes in a vectorised pass and matches them with a KD-tree;
only nodes with a mirror partner reach the Python edge-pair enumeration.
Crossing-heavy drawings and densely sampled curves add nodes, and hence
axes. Use `max_crossings` to bail out early and `samples_per_curve=` to
bound curve sampling.
"""

import itertools
import math
from typing import Dict, Hashable, List, Optional, Sequence, Set, Tuple

import networkx as nx
import numpy as np
from scipy.spatial import cKDTree

from ._geometry import bboxes_intersect, segment_intersection
from .geg_parser import curves_promotion, get_bounding_box

Point = Tuple[float, float]
Edge = Tuple[Hashable, Hashable]
# Axis in normal form: unit normal (nx, ny) and offset d, i.e. the line
# {p : nx * p.x + ny * p.y = d}.
Axis = Tuple[float, float, float]

DEFAULT_TOLERANCE_FRACTION = 0.001   # provisional
PAPER_PIXEL_TOLERANCE = 3.0          # paper §9 examples
_NOISE_FRACTION = 1e-9               # float-noise scale, x bbox diagonal
_COLLINEAR_SINE_TOL = 1e-9

REAL, BEND, CROSSING = "real", "bend", "crossing"


# ---------------------------------------------------------------------------
# Promotion (bends: geg's curves_promotion; crosses: below)
# ---------------------------------------------------------------------------

def _simple_drawing(H: nx.Graph) -> nx.Graph:
    """Reduce a (possibly directed / multi) straight-segment drawing to a
    simple undirected `nx.Graph`, keeping node order, positions and the
    bends-promotion tag `is_segment`. Self-loops are dropped."""
    S = nx.Graph()
    for n, d in H.nodes(data=True):
        S.add_node(n, x=float(d["x"]), y=float(d["y"]),
                   is_segment=bool(d.get("is_segment", False)), is_crossing=False)
    for u, v in H.edges():
        if u != v:
            S.add_edge(u, v)
    return S


def _crosses_promotion(S: nx.Graph, merge_eps: float = 0.0) -> Tuple[Set[Hashable], int]:
    """Crosses-promote the straight-segment drawing `S` **in place** (paper
    Fig. 7).

    Every interior crossing between two edges becomes a node tagged
    `is_crossing=True` (and `is_segment=False`), and both edges are split
    there. Crossing points within `merge_eps` of an existing crossing node
    reuse it, so k edges through one point share a single node. Returns the
    set of crossing nodes and the number of pairwise crossings found.
    """
    pos: Dict[Hashable, Point] = {n: (d["x"], d["y"]) for n, d in S.nodes(data=True)}
    edges: List[Edge] = list(S.edges())

    on_edge: Dict[Edge, List[Point]] = {}   # insertion-ordered
    n_crossings = 0
    for e1, e2 in itertools.combinations(edges, 2):
        a1, a2 = pos[e1[0]], pos[e1[1]]
        b1, b2 = pos[e2[0]], pos[e2[1]]
        if not bboxes_intersect(a1, a2, b1, b2):
            continue
        hit = segment_intersection(a1, a2, b1, b2)
        if hit is None:
            continue
        n_crossings += 1
        pt = (float(hit[0][0]), float(hit[0][1]))
        on_edge.setdefault(e1, []).append(pt)
        on_edge.setdefault(e2, []).append(pt)

    crossings: Set[Hashable] = set()
    grid: Dict[Tuple[int, int], List[Hashable]] = {}
    counter = itertools.count()

    def _cell(pt: Point) -> Tuple[int, int]:
        return (math.floor(pt[0] / merge_eps), math.floor(pt[1] / merge_eps))

    def _node_at(pt: Point) -> Hashable:
        if merge_eps > 0:
            cx, cy = _cell(pt)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for nid in grid.get((cx + dx, cy + dy), ()):
                        q = pos[nid]
                        if math.hypot(q[0] - pt[0], q[1] - pt[1]) <= merge_eps:
                            return nid
        else:
            for nid in grid.get((0, 0), ()):
                if pos[nid] == pt:
                    return nid
        while True:
            nid = f"_crossing_{next(counter)}"
            if nid not in S:
                break
        S.add_node(nid, x=pt[0], y=pt[1], is_segment=False, is_crossing=True)
        pos[nid] = pt
        crossings.add(nid)
        grid.setdefault(_cell(pt) if merge_eps > 0 else (0, 0), []).append(nid)
        return nid

    for (u, v), pts in on_edge.items():
        S.remove_edge(u, v)
        ux, uy = pos[u]
        ordered = sorted(pts, key=lambda p: (p[0] - ux) ** 2 + (p[1] - uy) ** 2)
        chain = [u]
        for pt in ordered:
            nid = _node_at(pt)
            if nid != chain[-1]:
                chain.append(nid)
        chain.append(v)
        for a, b in zip(chain, chain[1:]):
            if a != b:
                S.add_edge(a, b)

    return crossings, n_crossings


def _node_type(data: dict) -> str:
    """Paper node type: crosses-promoted, bends-promoted, or real."""
    if data.get("is_crossing", False):
        return CROSSING
    if data.get("is_segment", False):
        return BEND
    return REAL


# ---------------------------------------------------------------------------
# Axes and reflection
# ---------------------------------------------------------------------------

def _axis_from_pair(p: Point, x: Point) -> Axis:
    """Perpendicular bisector of p and x (p != x) in normal form."""
    dx, dy = x[0] - p[0], x[1] - p[1]
    length = math.hypot(dx, dy)
    nx_, ny_ = dx / length, dy / length
    d = nx_ * (p[0] + x[0]) / 2 + ny_ * (p[1] + x[1]) / 2
    return (nx_, ny_, d)


def _reflect(pt: Point, axis: Axis) -> Point:
    nx_, ny_, d = axis
    s = nx_ * pt[0] + ny_ * pt[1] - d
    return (pt[0] - 2 * s * nx_, pt[1] - 2 * s * ny_)


def _within(a: Point, b: Point, tolerance: float) -> bool:
    """The single mirror-correspondence test: |a - b| <= tolerance."""
    return math.hypot(a[0] - b[0], a[1] - b[1]) <= tolerance


def _find_axes(
    nodes: Sequence[Hashable],
    pos: Dict[Hashable, Point],
    eps: float,
    ref_points: Tuple[Point, Point],
) -> List[Axis]:
    """The set of perpendicular bisectors of all node pairs (paper Fig. 3
    step 5), de-duplicated up to `eps`, in first-seen order.

    Two axes count as the same line when they reflect both reference points
    (two distinct bbox corners) to the same images within `eps`. A
    reflection is determined by the images of two distinct points, and this
    key has no angle wrap-around. Node pairs closer than `eps` generate no
    axis.
    """
    c1, c2 = ref_points
    cand = []
    for order, (a, b) in enumerate(itertools.combinations(nodes, 2)):
        p, x = pos[a], pos[b]
        if math.hypot(x[0] - p[0], x[1] - p[1]) <= eps:
            continue
        axis = _axis_from_pair(p, x)
        r1, r2 = _reflect(c1, axis), _reflect(c2, axis)
        cand.append(((r1[0], r1[1], r2[0], r2[1]), order, axis))
    cand.sort(key=lambda t: t[0][0])

    kept: List[tuple] = []   # stays sorted by key[0]
    start = 0
    for c in cand:
        key = c[0]
        while start < len(kept) and key[0] - kept[start][0][0] > eps:
            start += 1
        duplicate = False
        for r in kept[start:]:
            rk = r[0]
            if (abs(rk[1] - key[1]) <= eps and abs(rk[2] - key[2]) <= eps
                    and abs(rk[3] - key[3]) <= eps):
                duplicate = True
                break
        if not duplicate:
            kept.append(c)
    kept.sort(key=lambda t: t[1])
    return [c[2] for c in kept]


# ---------------------------------------------------------------------------
# Mirrored edge pairs
# ---------------------------------------------------------------------------

def _are_collinear(a: Point, b: Point, c: Point) -> bool:
    """True iff a, b, c are collinear up to rounding: the translation-invariant
    cross product (b - a) x (c - a) satisfies |sin(angle)| <= 1e-9 (exactly 0
    for coincident points)."""
    abx, aby = b[0] - a[0], b[1] - a[1]
    acx, acy = c[0] - a[0], c[1] - a[1]
    cross = abx * acy - aby * acx
    return abs(cross) <= _COLLINEAR_SINE_TOL * math.hypot(abx, aby) * math.hypot(acx, acy)


Matching = Tuple[Tuple[int, int], Tuple[int, int]]   # ((i -> j), (k -> l)), node indices


def _mirrored_pairs_on_axis(
    axis: Axis,
    pos_list: Sequence[Point],
    partner_candidates: Dict[int, List[int]],
    adjacency: Sequence[Sequence[int]],
    edge_id: Dict[Tuple[int, int], int],
    tolerance: float,
) -> Dict[Tuple[int, int], Tuple[float, Matching]]:
    """All mirrored edge pairs about `axis`.

    `partner_candidates[i]` holds the nodes that might lie within tolerance
    of i's reflection (a superset). Each is confirmed here with `_within`.
    Returns {(edge_a, edge_b): (reflection_error, matching)}, keeping the
    lowest-error matching when both endpoint pairings qualify.
    """
    reflected: Dict[int, Point] = {}
    partners: Dict[int, List[int]] = {}
    for i, cands in partner_candidates.items():
        ri = _reflect(pos_list[i], axis)
        ok = [j for j in cands if _within(ri, pos_list[j], tolerance)]
        if ok:
            reflected[i] = ri
            partners[i] = ok
    if len(partners) < 2:
        return {}

    def err(i: int, j: int) -> float:
        r = reflected[i]
        return math.hypot(r[0] - pos_list[j][0], r[1] - pos_list[j][1])

    found: Dict[Tuple[int, int], Tuple[float, Matching]] = {}
    for i, js in partners.items():
        for k in adjacency[i]:
            ls = partners.get(k)
            if not ls:
                continue
            e = edge_id[(i, k) if i < k else (k, i)]
            for j in js:
                for l in ls:
                    if j == l:
                        continue
                    f = edge_id.get((j, l) if j < l else (l, j))
                    if f is None or f == e:
                        continue  # not an edge, or the edge mirrors onto itself
                    # Collinear guard: a node mirrored onto itself with both
                    # far ends collinear through it (one straight line split
                    # at the axis).
                    if i == j and _are_collinear(pos_list[k], pos_list[i], pos_list[l]):
                        continue
                    if k == l and _are_collinear(pos_list[i], pos_list[k], pos_list[j]):
                        continue
                    key = (e, f) if e < f else (f, e)
                    total = err(i, j) + err(k, l)
                    prev = found.get(key)
                    if prev is None or total < prev[0]:
                        found[key] = (total, ((i, j), (k, l)))
    return found


def _merge_duplicate_symmetries(
    per_axis: Sequence[Dict[Tuple[int, int], Tuple[float, Matching]]],
) -> List[Dict[Tuple[int, int], Tuple[float, Matching]]]:
    """Count each local symmetry once, keyed by its set of mirrored edge
    pairs (first-seen axis kept).

    An axis is generated per node pair, so a symmetry that holds only within
    tolerance gives every mirrored node pair its own slightly different axis.
    This happens with noisy, pixel-rounded or coincidental symmetries. Each
    such axis finds the same mirrored edge pairs and would otherwise count
    the symmetry again. Exact coordinates don't trigger this: their duplicate
    axes coincide and are merged in `_find_axes`.

    The key is the set of edge *pairs*, not the set of edges. A square's two
    diagonal axes mirror the same four edges but pair them differently
    (ab<->ad and cb<->cd versus ab<->cb and ad<->cd), and both count.
    Distinct axes cannot share a pair: two non-crossing edges are mirror
    images about at most one line, since a second would require both edges
    to share a midpoint, i.e. to cross, and crosses promotion has split all
    crossings.

    Merging axes whose pair sets merely *overlap* was rejected. Very short
    segments can mirror about several genuinely different axes near where
    those axes meet, which chain-merges distinct symmetries. A noisy K6 with
    a distant node then dropped from 1.0 to 0.36. The cost of exact keying is
    that near-duplicate axes picking up different borderline pairs still
    both count.
    """
    seen = set()
    out = []
    for found in per_axis:
        sig = frozenset(found)
        if sig not in seen:
            seen.add(sig)
            out.append(found)
    return out


# ---------------------------------------------------------------------------
# Area
# ---------------------------------------------------------------------------

def _convex_hull_area(points: Sequence[Point]) -> float:
    """Exact area of the convex hull of `points` (Andrew's monotone chain +
    shoelace). 0.0 for fewer than three distinct points or collinear sets."""
    pts = sorted(set(points))
    if len(pts) < 3:
        return 0.0

    def cross(o: Point, a: Point, b: Point) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: List[Point] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: List[Point] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    if len(hull) < 3:
        return 0.0
    area2 = 0.0
    for (x1, y1), (x2, y2) in zip(hull, hull[1:] + hull[:1]):
        area2 += x1 * y2 - x2 * y1
    return abs(area2) / 2.0


# ---------------------------------------------------------------------------
# Public metric
# ---------------------------------------------------------------------------

def _check_number(name: str, value, lo: float = 0.0, hi: Optional[float] = None) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number, not {type(value).__name__}")
    if math.isnan(value) or value < lo or (hi is not None and value > hi):
        rng = f"[{lo}, {hi}]" if hi is not None else f">= {lo}"
        raise ValueError(f"{name} must be {rng}, got {value}")


def _promoted_drawing(
    G: nx.Graph, samples_per_curve: Optional[int], flatness_fraction: float, merge_eps: float,
) -> Tuple[nx.Graph, int]:
    """D''(G): bends promotion (`curves_promotion`) then crosses promotion.
    Nodes carry `is_segment` (bend) and `is_crossing` (crossing) tags."""
    S = _simple_drawing(curves_promotion(G, samples_per_curve, flatness_fraction=flatness_fraction))
    _, n_crossings = _crosses_promotion(S, merge_eps)
    return S, n_crossings


def purchase_symmetry(
    G: nx.Graph,
    threshold: int = 2,
    tolerance: Optional[float] = None,
    fraction: float = 0.5,
    *,
    pixel_tolerance: bool = False,
    max_crossings: Optional[int] = None,
    samples_per_curve: Optional[int] = None,
    flatness_fraction: float = 0.003,
) -> float:
    """Purchase's symmetry metric (Purchase 2002, §5). **Provisional.**

    Positional parameters follow the paper's
    `Symmetry_Aesthetic(D(G), THRESHOLD, TOLERANCE, FRACTION)`. See the
    module docstring for the definition and the departures from the paper.

    Args:
        G: Drawing with node 'x'/'y' attributes. Edge 'path' / 'polyline'
            attributes are honoured via bends promotion (`curves_promotion`).
        threshold: Minimum number of mirrored *edges* for an axis to define
            a symmetric subgraph (paper default 2, i.e. one mirrored pair).
        tolerance: How close a reflected node must land to its counterpart.
            By default a fraction of the node bounding-box diagonal (default
            0.001, provisional). With `pixel_tolerance=True` it is in drawing
            units / pixels instead (default 3, the paper's value).
        fraction: Weight in [0, 1] for a mirrored node pair of different
            types (real / bend / crossing). Paper default 1/2.
        pixel_tolerance: Legacy mode. Interpret `tolerance` in absolute
            drawing units, as the paper does.
        max_crossings: If set and the drawing has more crossings than this,
            return 0.0 without computing symmetry (a cost guard).
        samples_per_curve: Forwarded to `curves_promotion` (fixed-N curve
            sampling). None = adaptive.
        flatness_fraction: Forwarded to `curves_promotion` (adaptive mode).

    Returns:
        Symmetry in [0, 1], 1 = most symmetric. 0.0 for drawings whose
        convex hull has zero area (empty, single node, collinear).
    """
    _check_number("threshold", threshold)
    _check_number("fraction", fraction, 0.0, 1.0)
    if tolerance is not None:
        _check_number("tolerance", tolerance)

    if G.number_of_nodes() == 0:
        return 0.0

    min_x, min_y, max_x, max_y = get_bounding_box(G, promote=False)
    diag = math.hypot(max_x - min_x, max_y - min_y)
    if pixel_tolerance:
        tol = PAPER_PIXEL_TOLERANCE if tolerance is None else float(tolerance)
    else:
        tol = (DEFAULT_TOLERANCE_FRACTION if tolerance is None else float(tolerance)) * diag
    eps = _NOISE_FRACTION * diag

    S, n_crossings = _promoted_drawing(G, samples_per_curve, flatness_fraction, eps)
    if max_crossings is not None and n_crossings > max_crossings:
        return 0.0

    nodes = list(S.nodes())
    pos = {n: (S.nodes[n]["x"], S.nodes[n]["y"]) for n in nodes}
    pos_list = [pos[n] for n in nodes]
    whole_area = _convex_hull_area(pos_list)
    if whole_area <= 0:
        return 0.0  # degenerate drawing (provisional)

    index = {n: i for i, n in enumerate(nodes)}
    types = [_node_type(S.nodes[n]) for n in nodes]
    adjacency = [[index[m] for m in S.adj[n]] for n in nodes]
    edge_list = [(index[u], index[v]) for u, v in S.edges()]
    edge_id = {(min(i, k), max(i, k)): e for e, (i, k) in enumerate(edge_list)}

    xs = [p[0] for p in pos_list]
    ys = [p[1] for p in pos_list]
    ref_points = ((min(xs), min(ys)), (max(xs), max(ys)))
    axes = _find_axes(nodes, pos, eps, ref_points)

    pts = np.asarray(pos_list, dtype=float)
    tree = cKDTree(pts)
    # Prefilter radius: generous slack over `tol` so that numpy-vs-Python
    # rounding can never drop a true partner. `_within` makes the decision.
    radius = tol * (1 + 1e-6) + 1e-6 * (diag if diag > 0 else 1.0)

    def w(a: int, b: int) -> float:
        return 1.0 if types[a] == types[b] else fraction

    per_axis: List[Dict[Tuple[int, int], Tuple[float, Matching]]] = []
    for axis in axes:
        nx_, ny_, d = axis
        normal = np.array((nx_, ny_))
        signed = pts @ normal - d
        reflected = pts - 2.0 * signed[:, None] * normal
        dist, _ = tree.query(reflected, k=1, distance_upper_bound=radius)
        cand_idx = np.flatnonzero(np.isfinite(dist))
        if len(cand_idx) < 2:
            continue
        partner_candidates = {
            int(i): tree.query_ball_point(reflected[i], radius) for i in cand_idx
        }
        found = _mirrored_pairs_on_axis(axis, pos_list, partner_candidates,
                                        adjacency, edge_id, tol)
        if found:
            per_axis.append(found)

    total_area = 0.0
    total_sym = 0.0
    for found in _merge_duplicate_symmetries(per_axis):
        sub_edges = {e for key in found for e in key}
        if len(sub_edges) < threshold:
            continue
        sub_sym = sum(w(*m[0]) * w(*m[1]) for _, m in found.values()) / len(found)
        sub_area = _convex_hull_area([pos_list[v] for e in sub_edges for v in edge_list[e]])
        total_area += sub_area
        total_sym += sub_sym * sub_area

    return total_sym / max(whole_area, total_area)
