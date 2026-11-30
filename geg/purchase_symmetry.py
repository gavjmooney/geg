"""Purchase's symmetry metric (Purchase 2002).

**PROVISIONAL.** This is a new metric for the library and its definition has
not yet been confirmed by Gavin (see `library_update_brief.md`). The tolerance
defaults and the curve / degenerate-drawing handling in particular are open
decisions; they are flagged inline below.

Source
------
H. C. Purchase, "Metrics for Graph Drawing Aesthetics", Journal of Visual
Languages & Computing 13(5), 2002. Ported from `MetricsSuite.symmetry` and its
helpers in `gavjmooney/graph_metrics` (`metrics_suite.py` +
`crosses_promotion.py`, commit 6de108e), which extends the paper with
edge-case handling (shared nodes on an axis, collinear edge pairs).

Definition
----------
1. **Promotion.** Curved / polyline edges are promoted to straight segments
   (`curves_promotion`; bend and sample points become ordinary nodes), then
   every edge crossing is *crosses promoted*: a new "minor" node is placed at
   the crossing and both edges are split there.
2. **Candidate axes.** The perpendicular bisector of every pair of distinct
   node positions in the promoted drawing (exact duplicates removed).
3. **Local symmetries.** For each axis, every pair of edges is tested for
   being mirror images about it (`_mirror`). If at least `threshold` pairs
   mirror, the mirrored edges form a local symmetry S with

       sym(S)  = mean over mirrored pairs of _sym_value  (1, 0.5 or 0.25,
                 depending on whether mirrored endpoints are the same kind of
                 node: original vs crossing-promoted)
       area(S) = area of the convex hull of the mirrored edges' endpoints.

4. **Score.**

       Sym = sum_S sym(S) * area(S)  /  max(area(hull(drawing)), sum_S area(S))

   which lies in [0, 1] (1 = maximally symmetric).

Differences from the reference implementation
---------------------------------------------
Value-defining logic is ported branch for branch, including its quirks
(listed below). The changes are limited to crashes, non-determinism and
format adaptation:

- **Tolerances are scale-relative** (format adaptation). The reference uses
  absolute units (`sym_tolerance=3`, and a hard-coded `0.5` in
  `_same_distance`), which is meaningless across geg's coordinate scales: on a
  unit-scale drawing a tolerance of 3 makes nearly everything "mirrored". Here
  both default to fractions of the node bounding-box diagonal
  (`tolerance_fraction=0.003`, `distance_tolerance_fraction=0.0005`, i.e. the
  reference values on a ~1000-unit drawing). Pass `tolerance=` /
  `distance_tolerance=` to use absolute values and reproduce the reference
  exactly. *Provisional defaults.*
- **Convex-hull areas are exact** (monotone chain + shoelace) and 0 for
  collinear / <3-point sets. The reference uses qhull with the `QJ` joggle for
  local symmetries (area ~1e-10 instead of 0 for collinear sets, and tiny
  perturbations elsewhere) and plain qhull for the whole drawing, which
  *raises* on collinear or <3-point drawings.
- **Degenerate drawings return 0.0.** When the whole drawing has zero hull
  area (empty, single node, all nodes collinear), the reference raised or
  divided 0/0. 0.0 matches `aspect_ratio`'s degenerate branch.
  *Provisional.*
- **Crossing points are ordered along the edge** when an edge is split, so
  vertical edges with several crossings are split correctly. The reference
  sorted them by x only, which mis-ordered vertical edges.
- **Crossing nodes are tracked locally** and given collision-free ids. The
  reference wrote a `type` attribute onto every node and named crossing nodes
  `"c" + str(len(H))`, which could overwrite an existing node of that name.
- **Coincident node pairs are skipped** when generating axes, because their
  perpendicular bisector is undefined. The reference emitted a spurious
  horizontal axis for them.
- **Axes are iterated in first-seen order**, not set order. Set order of
  `("x", c)` tuples depends on string-hash randomisation. With
  `threshold <= 0`, the reference would also `break` out of the axis loop at
  the first axis with no mirrored pair, so the result depended on hash
  order. Here such axes are skipped instead.
- **The collinearity test tolerates rounding** (|sin angle| <= 1e-9 on a
  translation-invariant cross product) instead of requiring the reference's
  six-term determinant to be exactly 0. On crossing-node coordinates the
  exact test misfires both ways: it fails to exclude genuinely collinear
  pieces of an edge split by crossings (the case it exists for), and it
  sometimes rejects repeated-point triples. **This deviation moves values**
  on drawings with crossings, e.g. 0.673 -> 0.627 on a 20-node spring
  layout. With only this test swapped, the reference and this port agree
  to <= 1e-9 (T-junctions aside). *Provisional; see ISSUES.md DQ-4.*
- **Crossing detection uses `_geometry.segment_intersection`** (interior
  crossings only). The reference also treated an endpoint touching another
  edge's interior (a T-junction) as a crossing.
- Self-loops are ignored. MultiGraph / DiGraph inputs are reduced to a simple
  undirected drawing (identical parallel straight edges collapse into one
  drawn line).

Known quirks preserved from the reference (candidates for Gavin to decide on)
-----------------------------------------------------------------------------
- `_mirror` is an `elif` chain. Once a branch's guard matches, a failing inner
  test returns "not mirrored" without trying the remaining branches. In
  particular, if |p|≈|x| and |q|≈|y| but the true mirror pairing is P↔Y,
  Q↔X, the swapped pairing is never tested, so detection depends on the
  orientation of the edge tuples.
- In the shared-node-on-axis branches, the far endpoints are only checked
  for equal distance from the axis on opposite sides. They are not checked
  to be true reflections (no position-along-the-axis check). The general
  branch's reflection-distance check is also loose: it admits an
  along-axis offset of about 2*sqrt(|p| * tolerance). Together with the
  max(hull, sum of areas) normalisation saturating, this makes
  non-symmetric drawings score high. Random spring layouts score 0.5–0.8,
  and the reference behaves the same. See `ISSUES.md` DQ-4.
- Exact `== 0` tests for "edge lies on the axis", and a `> 0` sign test
  (so a node exactly on the axis counts as being on the negative side).
- `_sym_value` ignores which pairing actually matched.
- Axis de-duplication is by exact float equality. Near-identical axes each
  contribute their area to both numerator and denominator.

Complexity
----------
O(n^2 * m^2) worst case in the promoted drawing (n^2 axes, m^2 edge pairs
per axis). An exact prefilter (`_candidate_pairs`) skips edge pairs that
cannot mirror without changing the result, but the n^2 axes remain. A
50-node spring layout with ~100 crossings (~150 promoted nodes) takes ~20 s.
Heavy crossing counts or densely sampled curves get expensive quickly. Use
`max_crossings` to bail out early, and `samples_per_curve=` (a small fixed N)
to bound the number of curve-sample nodes.
"""

import itertools
import math
from typing import Dict, Hashable, Iterator, List, Optional, Sequence, Set, Tuple, Union

import networkx as nx

from ._geometry import bboxes_intersect, segment_intersection
from .geg_parser import curves_promotion, get_bounding_box

Point = Tuple[float, float]
Edge = Tuple[Hashable, Hashable]
# An axis is (gradient, c) for the line y = gradient * x + c, or the
# reference's special forms ("x", c) for the horizontal line y = c and
# ("y", c) for the vertical line x = c.
Axis = Tuple[Union[float, str], float]


# ---------------------------------------------------------------------------
# Promotion
# ---------------------------------------------------------------------------

def _simple_drawing(H: nx.Graph) -> nx.Graph:
    """Reduce a (possibly directed / multi) straight-segment drawing to a
    simple undirected `nx.Graph`, preserving node and edge iteration order.
    Self-loops are dropped."""
    S = nx.Graph()
    for n, d in H.nodes(data=True):
        S.add_node(n, x=float(d["x"]), y=float(d["y"]))
    for u, v in H.edges():
        if u != v:
            S.add_edge(u, v)
    return S


def _crosses_promotion(S: nx.Graph) -> Tuple[Set[Hashable], int]:
    """Crosses-promote the straight-segment drawing `S` **in place**.

    Every interior crossing between two edges becomes a new node at the
    crossing point; both edges are split there. Returns the set of created
    ("minor") nodes and the number of crossings found.

    Mirrors `crosses_promotion.crosses_promotion` in the reference: edges are
    processed in first-crossing-discovery order, each edge's crossings are
    chained from its smaller-x endpoint outward, and crossings at exactly the
    same point share one node. Unlike the reference, crossings are ordered by
    distance along the edge (not by x alone), so vertical edges split
    correctly.
    """
    pos: Dict[Hashable, Point] = {n: (d["x"], d["y"]) for n, d in S.nodes(data=True)}
    edges: List[Edge] = list(S.edges())

    # Insertion-ordered: edge -> crossing points on it.
    intersections: Dict[Edge, List[Point]] = {}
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
        intersections.setdefault(e1, []).append(pt)
        intersections.setdefault(e2, []).append(pt)

    minor: Set[Hashable] = set()
    node_at: Dict[Point, Hashable] = {}
    counter = itertools.count()

    def _new_node(pt: Point) -> Hashable:
        while True:
            nid = f"_crossing_{next(counter)}"
            if nid not in S:
                break
        S.add_node(nid, x=pt[0], y=pt[1])
        pos[nid] = pt
        minor.add(nid)
        node_at[pt] = nid
        return nid

    for (u, v), pts in intersections.items():
        S.remove_edge(u, v)
        # Chain from the smaller-x endpoint (the reference's choice; for a
        # vertical edge it falls through to the second endpoint).
        start, end = (u, v) if pos[u][0] < pos[v][0] else (v, u)
        sx, sy = pos[start]
        ordered = sorted(pts, key=lambda p: (p[0] - sx) ** 2 + (p[1] - sy) ** 2)
        chain = [start]
        for pt in ordered:
            nid = node_at.get(pt)
            if nid is None:
                nid = _new_node(pt)
            if nid != chain[-1]:
                chain.append(nid)
        chain.append(end)
        for a, b in zip(chain, chain[1:]):
            if a != b:
                S.add_edge(a, b)

    return minor, n_crossings


# ---------------------------------------------------------------------------
# Axes
# ---------------------------------------------------------------------------

def _find_bisectors(nodes: Sequence[Hashable], pos: Dict[Hashable, Point]) -> List[Axis]:
    """Perpendicular bisector of every pair of distinct node positions, as
    `Axis` tuples, de-duplicated by exact equality in first-seen order."""
    axes: Dict[Axis, None] = {}
    for n1, n2 in itertools.combinations(nodes, 2):
        x1, y1 = pos[n1]
        x2, y2 = pos[n2]
        if x1 == x2 and y1 == y2:
            continue  # coincident: bisector undefined
        mid_x = (x2 + x1) / 2
        mid_y = (y2 + y1) / 2
        if x2 == x1:
            axis: Axis = ("x", mid_y)   # horizontal axis y = mid_y
        elif y2 == y1:
            axis = ("y", mid_x)         # vertical axis x = mid_x
        else:
            initial_gradient = (y2 - y1) / (x2 - x1)
            perp_gradient = (1 / initial_gradient) * -1
            axis = (perp_gradient, mid_y - (perp_gradient * mid_x))
        axes.setdefault(axis, None)
    return list(axes)


def _rel_point_line_dist(gradient: float, y_intercept: float, x: float, y: float) -> float:
    """Signed distance from (x, y) to the line y = gradient * x + y_intercept
    (positive above the line). Operation order matches the reference."""
    gradient *= -1
    y_intercept *= -1
    x = gradient * x
    denom = math.sqrt(gradient ** 2 + 1)
    return (x + y + y_intercept) / denom


def _axis_distances(axis: Axis, pos: Dict[Hashable, Point]) -> Dict[Hashable, float]:
    """Signed distance of every node from `axis` (sign convention per the
    reference: `c - y` / `c - x` for the special forms)."""
    kind, c = axis
    if kind == "x":
        return {n: c - p[1] for n, p in pos.items()}
    if kind == "y":
        return {n: c - p[0] for n, p in pos.items()}
    return {n: _rel_point_line_dist(kind, c, p[0], p[1]) for n, p in pos.items()}


# ---------------------------------------------------------------------------
# Mirror test
# ---------------------------------------------------------------------------

def _same_position(a: Point, b: Point, tolerance: float) -> bool:
    if tolerance == 0:
        return a[0] == b[0] and a[1] == b[1]
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) <= tolerance ** 2


def _same_rel_position(a: float, b: float, tolerance: float) -> bool:
    """|a| ≈ |b| (same distance from the axis, either side)."""
    if tolerance == 0:
        return abs(a) == abs(b)
    return abs(abs(a) - abs(b)) <= tolerance


def _same_distance(a: float, b: float, tolerance: float) -> bool:
    return abs(abs(a) - abs(b)) <= tolerance


def _is_positive(x: float) -> bool:
    return x > 0


_COLLINEAR_SINE_TOL = 1e-9


def _are_collinear(a: Point, b: Point, c: Point) -> bool:
    """True iff a, b, c are collinear up to floating-point rounding.

    The reference tests its six-term determinant for exact `== 0`. That flips
    on last-bit differences in crossing-node coordinates. For example, when
    the same crossing node is passed twice (always collinear), the six-term
    sum can leave a non-zero rounding residue. Here the translation-invariant
    cross product (b - a) x (c - a) is used instead. It is exactly 0 for
    coincident points, and otherwise collinear means |sin(angle)| <= 1e-9.
    """
    abx, aby = b[0] - a[0], b[1] - a[1]
    acx, acy = c[0] - a[0], c[1] - a[1]
    cross = abx * acy - aby * acx
    return abs(cross) <= _COLLINEAR_SINE_TOL * math.hypot(abx, aby) * math.hypot(acx, acy)


def _euclidean_distance(a: Point, b: Point) -> float:
    return math.sqrt(((b[0] - a[0]) ** 2) + ((b[1] - a[1]) ** 2))


def _mirror(
    e1: Edge,
    e2: Edge,
    dist: Dict[Hashable, float],
    pos: Dict[Hashable, Point],
    tolerance: float,
    distance_tolerance: float,
) -> bool:
    """True iff edges e1 = (P, Q) and e2 = (X, Y) are mirror images about the
    axis whose signed node distances are `dist`. A literal port of the
    reference's `_mirror` `elif` chain, quirks included (see module
    docstring)."""
    P, Q = e1
    X, Y = e2
    p, q, x, y = dist[P], dist[Q], dist[X], dist[Y]
    tol = tolerance

    if e1 == e2:
        return False  # same edge
    if p == 0 and q == 0:
        return False  # edge on axis
    if y == 0 and x == 0:
        return False  # other edge on axis

    # Shared (or coincident) endpoint lying on the axis.
    if (_same_position(pos[P], pos[X], tol)
            and _same_rel_position(p, 0, tol) and _same_rel_position(x, 0, tol)):
        return (_same_rel_position(q, y, tol)
                and _is_positive(q) != _is_positive(y)
                and not _are_collinear(pos[Q], pos[P], pos[Y]))
    if (_same_position(pos[P], pos[Y], tol)
            and _same_rel_position(p, 0, tol) and _same_rel_position(y, 0, tol)):
        return (_same_rel_position(q, x, tol)
                and _is_positive(q) != _is_positive(x)
                and not _are_collinear(pos[Q], pos[P], pos[X]))
    if (_same_position(pos[Q], pos[Y], tol)
            and _same_rel_position(q, 0, tol) and _same_rel_position(y, 0, tol)):
        return (_same_rel_position(p, x, tol)
                and _is_positive(x) != _is_positive(p)
                and not _are_collinear(pos[P], pos[Q], pos[X]))
    if (_same_position(pos[Q], pos[X], tol)
            and _same_rel_position(q, 0, tol) and _same_rel_position(x, 0, tol)):
        return (_same_rel_position(p, y, tol)
                and _is_positive(p) != _is_positive(y)
                and not _are_collinear(pos[P], pos[Q], pos[Y]))

    if _is_positive(p) != _is_positive(q):
        return False  # edge crosses axis
    if _is_positive(x) != _is_positive(y):
        return False  # other edge crosses axis

    # P↔X, Q↔Y: equal axis distances on opposite sides, and each pair is
    # separated by twice its axis distance (i.e. a true reflection).
    if (_same_rel_position(p, x, tol) and _same_rel_position(q, y, tol)
            and _is_positive(p) != _is_positive(x)
            and _is_positive(q) != _is_positive(y)):
        return (_same_distance(abs(p) * 2, _euclidean_distance(pos[P], pos[X]), distance_tolerance)
                and _same_distance(abs(q) * 2, _euclidean_distance(pos[Q], pos[Y]), distance_tolerance))
    # P↔Y, Q↔X (only reached if the P↔X guard did not match).
    if (_same_rel_position(p, y, tol) and _same_rel_position(x, q, tol)
            and _is_positive(p) != _is_positive(y)
            and _is_positive(x) != _is_positive(q)):
        return (_same_distance(abs(p) * 2, _euclidean_distance(pos[P], pos[Y]), distance_tolerance)
                and _same_distance(abs(q) * 2, _euclidean_distance(pos[Q], pos[X]), distance_tolerance))
    return False


def _candidate_pairs(
    edges: Sequence[Edge], dist: Dict[Hashable, float], tolerance: float,
) -> Iterator[Tuple[int, int]]:
    """Index pairs (i < j) of edges that can possibly mirror about the axis.

    Every branch of `_mirror` that returns True requires the edges' unsigned
    axis distances to agree within `tolerance` under one of the two endpoint
    pairings (P↔X, Q↔Y or P↔Y, Q↔X). Both imply |lo_i - lo_j| <= tolerance
    and |hi_i - hi_j| <= tolerance, where (lo, hi) are an edge's sorted
    unsigned endpoint distances. So the edges are sorted by `lo` and only
    pairs inside that window are yielded. A 1e-9 relative slack keeps the
    filter conservative under float rounding, so the metric is identical to
    testing every pair. It only changes the order pairs are visited in, and
    the per-axis sums are order-independent: exact dyadic sym values, and a
    hull computed from a sorted point set.

    A second, signed check follows from the same branches. In each, every
    endpoint pair is either on opposite sides at matching distances
    (|a + b| <= tol) or both within tol of the axis (|a + b| <= 2 tol). So
    a pair can only mirror if |p + x|, |q + y| <= 2 tol, or
    |p + y|, |q + x| <= 2 tol.
    """
    slack = tolerance * (1.0 + 1e-9)
    slack2 = 2.0 * slack
    keys = []
    for idx, (u, v) in enumerate(edges):
        a, b = abs(dist[u]), abs(dist[v])
        keys.append((a, b, idx) if a <= b else (b, a, idx))
    keys.sort()
    k = len(keys)
    for s in range(k):
        lo_i, hi_i, i = keys[s]
        for t in range(s + 1, k):
            lo_j, hi_j, j = keys[t]
            if lo_j - lo_i > slack:
                break
            if abs(hi_j - hi_i) > slack:
                continue
            p, q = dist[edges[i][0]], dist[edges[i][1]]
            x, y = dist[edges[j][0]], dist[edges[j][1]]
            if ((abs(p + x) <= slack2 and abs(q + y) <= slack2)
                    or (abs(p + y) <= slack2 and abs(q + x) <= slack2)):
                yield (i, j) if i < j else (j, i)


def _sym_value(e1: Edge, e2: Edge, minor: Set[Hashable]) -> float:
    """Quality of a mirrored pair by node kind (original vs crossing-promoted):
    1 if both mirrored endpoint pairs match in kind, 0.5 if one does, 0.25 if
    neither. Literal port of the reference's branch order."""
    P, Q = e1
    X, Y = e2
    mP, mQ, mX, mY = P in minor, Q in minor, X in minor, Y in minor
    if mP == mX and mQ == mY:
        return 1.0
    if mP == mY and mQ == mX:
        return 1.0
    if mP == mX and mQ != mY:
        return 0.5
    if mP == mY and mQ != mX:
        return 0.5
    if mP != mX and mQ == mY:
        return 0.5
    if mP != mY and mQ == mX:
        return 0.5
    return 0.25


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

def _check_non_negative(name: str, value) -> None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number, not {type(value).__name__}")
    if value < 0 or math.isnan(value):
        raise ValueError(f"{name} must be non-negative, got {value}")


def purchase_symmetry(
    G: nx.Graph,
    threshold: float = 2,
    *,
    tolerance: Optional[float] = None,
    tolerance_fraction: float = 0.003,
    distance_tolerance: Optional[float] = None,
    distance_tolerance_fraction: float = 0.0005,
    max_crossings: Optional[int] = None,
    samples_per_curve: Optional[int] = None,
    flatness_fraction: float = 0.003,
) -> float:
    """Purchase's symmetry metric (Purchase 2002). **Provisional definition.**

    See the module docstring for the full definition, the differences from
    the reference `graph_metrics` implementation, and its preserved quirks.

    Args:
        G: Drawing with node 'x'/'y' attributes. Edge 'path' / 'polyline'
            attributes are honoured via `curves_promotion`.
        threshold: Minimum number of mirrored edge pairs for an axis to
            count as a local symmetry (reference default 2).
        tolerance: Absolute position / axis-distance tolerance. Overrides
            `tolerance_fraction`. The reference's `sym_tolerance`.
        tolerance_fraction: `tolerance` as a fraction of the node bbox
            diagonal, used when `tolerance` is None. *Provisional default.*
        distance_tolerance: Absolute tolerance on the reflection-distance
            check (hard-coded 0.5 in the reference). Overrides
            `distance_tolerance_fraction`.
        distance_tolerance_fraction: `distance_tolerance` as a fraction of
            the node bbox diagonal. *Provisional default.*
        max_crossings: If set and the promoted drawing has more crossings
            than this, return 0.0 without computing symmetry (the
            reference's `crosses_limit`, a cost guard).
        samples_per_curve: Forwarded to `curves_promotion` (fixed-N curve
            sampling). None = adaptive.
        flatness_fraction: Forwarded to `curves_promotion` (adaptive mode).

    Returns:
        Symmetry in [0, 1], 1 = most symmetric. 0.0 for drawings whose
        convex hull has zero area (empty, single node, collinear).
    """
    _check_non_negative("threshold", threshold)
    for name, val in (("tolerance", tolerance), ("distance_tolerance", distance_tolerance)):
        if val is not None:
            _check_non_negative(name, val)
    _check_non_negative("tolerance_fraction", tolerance_fraction)
    _check_non_negative("distance_tolerance_fraction", distance_tolerance_fraction)

    if G.number_of_nodes() == 0:
        return 0.0

    # Tolerances relative to the original (node-only) bbox diagonal.
    if tolerance is None or distance_tolerance is None:
        min_x, min_y, max_x, max_y = get_bounding_box(G, promote=False)
        diag = math.hypot(max_x - min_x, max_y - min_y)
        if tolerance is None:
            tolerance = tolerance_fraction * diag
        if distance_tolerance is None:
            distance_tolerance = distance_tolerance_fraction * diag

    S = _simple_drawing(
        curves_promotion(G, samples_per_curve, flatness_fraction=flatness_fraction)
    )
    minor, n_crossings = _crosses_promotion(S)
    if max_crossings is not None and n_crossings > max_crossings:
        return 0.0

    pos: Dict[Hashable, Point] = {n: (d["x"], d["y"]) for n, d in S.nodes(data=True)}
    whole_area = _convex_hull_area(list(pos.values()))
    if whole_area <= 0:
        return 0.0  # degenerate drawing (provisional)

    nodes = list(S.nodes())
    edges: List[Edge] = list(S.edges())

    total_area = 0.0
    total_sym = 0.0
    for axis in _find_bisectors(nodes, pos):
        dist = _axis_distances(axis, pos)
        num_mirror = 0
        sym_val = 0.0
        points: List[Point] = []
        # Pairs keep the reference's (earlier edge, later edge) orientation,
        # which matters to the order-sensitive `_mirror` / `_sym_value`.
        for i, j in _candidate_pairs(edges, dist, tolerance):
            e1, e2 = edges[i], edges[j]
            if _mirror(e1, e2, dist, pos, tolerance, distance_tolerance):
                num_mirror += 1
                sym_val += _sym_value(e1, e2, minor)
                points.extend((pos[e1[0]], pos[e1[1]], pos[e2[0]], pos[e2[1]]))

        if num_mirror == 0 or num_mirror < threshold:
            continue
        sub_area = _convex_hull_area(points)
        total_area += sub_area
        total_sym += (sym_val * sub_area) / num_mirror

    return total_sym / max(whole_area, total_area)
