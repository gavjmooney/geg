"""Tests for geg.purchase_symmetry (Purchase 2002, §5). PROVISIONAL metric.

The implementation follows the paper: reflection-based mirror test within
TOLERANCE, THRESHOLD counted in mirrored edges, and three node types (real /
bend / crossing) weighted P x Q with FRACTION. Expected values are derived by
hand in each docstring, or taken from the paper's Fig. 13.

Recap: Sym = sum(SUB_SYM * SUB_AREA) / max(WHOLE_AREA, sum(SUB_AREA)).
"""

import itertools
import math
import random
import sys
from pathlib import Path

import networkx as nx
import pytest

import geg
from geg import purchase_symmetry, read_geg
from geg.purchase_symmetry import (
    BEND,
    CROSSING,
    REAL,
    _are_collinear,
    _convex_hull_area,
    _crosses_promotion,
    _find_axes,
    _merge_duplicate_symmetries,
    _node_type,
    _promoted_drawing,
    _reflect,
    _simple_drawing,
    _within,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _layout(coords, edges=(), scale=1.0):
    G = nx.Graph()
    for n, (x, y) in coords.items():
        G.add_node(n, x=float(x) * scale, y=float(y) * scale)
    G.add_edges_from(edges)
    return G


def _rotate(G, degrees):
    t = math.radians(degrees)
    c, s = math.cos(t), math.sin(t)
    for n in G:
        x, y = G.nodes[n]["x"], G.nodes[n]["y"]
        G.nodes[n]["x"], G.nodes[n]["y"] = c * x - s * y, s * x + c * y
    return G


def _tidy_tree(T, root, scale=100.0):
    """Leaves at consecutive x in DFS order; parents centred over children."""
    pos, nxt = {}, [0]

    def place(v, depth, parent):
        kids = [c for c in T[v] if c != parent]
        if not kids:
            pos[v] = (nxt[0], -depth)
            nxt[0] += 1
            return
        for c in kids:
            place(c, depth + 1, v)
        pos[v] = (sum(pos[c][0] for c in kids) / len(kids), -depth)

    place(root, 0, None)
    for v, (x, y) in pos.items():
        T.nodes[v]["x"], T.nodes[v]["y"] = x * scale, y * scale
    return T


SQUARE = {"a": (0, 0), "b": (2, 0), "c": (2, 2), "d": (0, 2)}
C4 = [("a", "b"), ("b", "c"), ("c", "d"), ("d", "a")]

# Left: an "X" whose centre (-2, 0) is a crossing node. Right: its mirror
# image about x = 0, but as a star whose centre is a real node.
X_VS_STAR = {
    "a": (-3, -1), "b": (-1, 1), "c": (-3, 1), "d": (-1, -1),
    "r0": (2, 0), "r1": (3, -1), "r2": (1, 1), "r3": (3, 1), "r4": (1, -1),
}
X_VS_STAR_EDGES = [("a", "b"), ("c", "d"),
                   ("r0", "r1"), ("r0", "r2"), ("r0", "r3"), ("r0", "r4")]


def _polyline_diamond():
    G = nx.MultiGraph()
    G.add_node("a", x=0.0, y=0.0)
    G.add_node("b", x=4.0, y=0.0)
    G.add_edge("a", "b", id="e1", polyline=True, path="M0,0 L2,2 L4,0")
    G.add_edge("a", "b", id="e2", polyline=True, path="M0,0 L2,-2 L4,0")
    return G


class TestDegenerate:
    """Zero-area drawings return 0.0 (provisional; outside the paper's
    assumptions of a connected graph with at least one edge)."""

    def test_empty_graph(self):
        assert purchase_symmetry(nx.Graph()) == 0.0

    def test_single_node(self):
        assert purchase_symmetry(_layout({"a": (0, 0)})) == 0.0

    def test_single_edge(self):
        assert purchase_symmetry(_layout({"a": (0, 0), "b": (1, 0)}, [("a", "b")])) == 0.0

    def test_collinear_path(self):
        G = _layout({"a": (0, 0), "b": (1, 0), "c": (2, 0)}, [("a", "b"), ("b", "c")])
        assert purchase_symmetry(G) == 0.0

    def test_no_edges(self):
        assert purchase_symmetry(_layout(SQUARE)) == 0.0


class TestPaperFigure13:
    """Values reported in Purchase (2002) Fig. 13 for GraphLet drawings."""

    def test_circle_4(self):
        assert purchase_symmetry(_layout(SQUARE, C4, scale=100)) == 1.0

    def test_complete_4(self):
        """K4 drawn as a diamond with both diagonals (crossing at the centre)."""
        G = _layout({"t": (0, 1), "r": (1, 0), "b": (0, -1), "l": (-1, 0)},
                    [("t", "r"), ("r", "b"), ("b", "l"), ("l", "t"), ("t", "b"), ("l", "r")],
                    scale=100)
        assert purchase_symmetry(G) == 1.0

    def test_circle_8(self):
        G = _layout({i: (math.cos(i * math.pi / 4), math.sin(i * math.pi / 4)) for i in range(8)},
                    [(i, (i + 1) % 8) for i in range(8)], scale=100)
        assert purchase_symmetry(G) == pytest.approx(1.0, abs=1e-12)

    def test_binary_4(self):
        assert purchase_symmetry(_tidy_tree(nx.balanced_tree(2, 3), 0)) == 1.0

    def test_fibonacci_4_tidy_layout(self):
        """The paper reports 0 for its FIBONACCI-4 drawing, whose layout is not
        recoverable. Under a tidy, parent-centred layout of the 4-level
        Fibonacci tree (T(5)), four parents have their two children placed
        symmetrically. Each is a single mirrored pair (2 edges >= THRESHOLD 2)
        forming a "V" triangle, with no other pairs on those axes:

          root V    base 225, height 100   area 11250
          node 1 V  base 150, height 100   area  7500
          two Vs    base 100, height 100   area  5000 each

        The whole hull is a heptagon of area 62500, so
        Sym = 28750 / 62500 = 0.46. With threshold=4 (the graph_metrics
        reading: two pairs) no single V qualifies, giving 0."""
        T = nx.Graph()
        counter = [0]

        def build(k):
            v = counter[0]
            counter[0] += 1
            T.add_node(v)
            if k >= 3:
                T.add_edge(v, build(k - 1))
                T.add_edge(v, build(k - 2))
            return v

        build(5)
        _tidy_tree(T, 0)
        assert purchase_symmetry(T) == pytest.approx(0.46, abs=1e-12)
        assert purchase_symmetry(T, threshold=4) == 0.0


class TestHandComputed:
    def test_square_cycle(self):
        assert purchase_symmetry(_layout(SQUARE, C4)) == 1.0

    def test_equilateral_triangle(self):
        """Each of the 3 axes mirrors the two sides meeting at its vertex
        (2 mirrored edges >= THRESHOLD 2); the third side is its own mirror and
        does not count. Sym = 3A / max(A, 3A) = 1."""
        G = _layout({"a": (0, 0), "b": (2, 0), "c": (1, math.sqrt(3))},
                    [("a", "b"), ("b", "c"), ("c", "a")])
        assert purchase_symmetry(G) == 1.0
        assert purchase_symmetry(G, threshold=3) == 0.0

    def test_square_with_crossing_diagonals(self):
        """The diagonals cross at (1, 1), which becomes a crossing node. Every
        mirrored node pair matches in type (real<->real, crossing<->itself),
        so every qualifying axis has SUB_SYM 1 over the whole square -> 1."""
        G = _layout(SQUARE, C4 + [("a", "c"), ("b", "d")])
        assert purchase_symmetry(G) == 1.0

    def test_x_vs_star_mixed_node_types(self):
        """About x = 0, each of the 4 mirrored arm pairs maps the crossing centre
        onto the real centre (P = FRACTION) and real tips onto real tips
        (Q = 1), giving 0.5.

          x = 0     4 pairs, SUB_SYM 0.5, area 12 (whole 6x2 hull)  -> 6
          y = 0     4 pairs (2 per shape), SUB_SYM 1, area 12       -> 12
          x = -2    2 pairs (X arms), SUB_SYM 1, area 4             -> 4
          x = 2     2 pairs (star arms), SUB_SYM 1, area 4          -> 4

        The diagonal axes through each centre pair collinear arms and are
        excluded by the collinear guard. Sym = 26 / max(12, 32) = 0.8125."""
        G = _layout(X_VS_STAR, X_VS_STAR_EDGES)
        assert purchase_symmetry(G) == pytest.approx(0.8125, abs=1e-12)

    @pytest.mark.parametrize("fraction, expected", [(1.0, 1.0), (0.0, 20 / 32), (0.5, 26 / 32)])
    def test_fraction_weights_type_mismatch(self, fraction, expected):
        """Only the x = 0 axis mixes types; its contribution is 12 * fraction."""
        G = _layout(X_VS_STAR, X_VS_STAR_EDGES)
        assert purchase_symmetry(G, fraction=fraction) == pytest.approx(expected, abs=1e-12)

    def test_polyline_diamond_bends_are_their_own_type(self):
        """Two polyline edges a->b bending through t = (2, 2) and u = (2, -2),
        forming a 4x4 diamond (area 8). Bend points are 'bend' nodes.

          y = 0, x = 2 (through two nodes): pairs map real<->real and
              bend<->bend: SUB_SYM 1, area 8 each               -> 16
          the two edge-midpoint axes: (a,u)<->(t,b) maps real<->bend
              twice: P x Q = 0.25, area 8 each                 -> 4

        Sym = 20 / max(8, 32) = 0.625. The same drawing with real nodes at
        t and u scores 1."""
        assert purchase_symmetry(_polyline_diamond()) == 0.625
        explicit = _layout({"a": (0, 0), "t": (2, 2), "b": (4, 0), "u": (2, -2)},
                           [("a", "t"), ("t", "b"), ("b", "u"), ("u", "a")])
        assert purchase_symmetry(explicit) == 1.0

    @pytest.mark.parametrize("c, d", [((2, 0), (2, 2)), ((2, 2), (2, 0))])
    def test_parallel_edges_independent_of_orientation(self, c, d):
        """Two parallel edges mirrored about x = 1 form one mirrored pair (2
        edges). The reflection test tries both endpoint pairings, so edge
        orientation does not matter (it did in graph_metrics)."""
        G = _layout({"a": (0, 0), "b": (0, 2), "c": c, "d": d}, [("a", "b"), ("c", "d")])
        assert purchase_symmetry(G) == 1.0

    def test_shared_node_requires_true_reflection(self):
        """Edges (s, p) and (s, q) meet at s on the axis x = 0 (generated by the
        isolated pair h1, h2). p and q are at equal distance on opposite sides
        but different heights, so q is not p's reflection: they are not
        mirrored. (graph_metrics matched them.) No other axis mirrors
        anything -> 0."""
        G = _layout({"s": (0, 0), "p": (-1, 1), "q": (1, 3), "h1": (-5, 4), "h2": (5, 4)},
                    [("s", "p"), ("s", "q")])
        assert purchase_symmetry(G) == 0.0

    def test_single_bent_edge_and_single_curve(self):
        """A single symmetric bent edge: its two segments mirror about the axis
        through the bend (bend<->itself, real<->real) -> 1. A single
        symmetric Bézier edge behaves the same way."""
        assert purchase_symmetry(read_geg(str(FIXTURES_DIR / "polyline_bend.geg"))) == 1.0
        assert purchase_symmetry(read_geg(str(FIXTURES_DIR / "bezier_curve.geg"))) == 1.0

    def test_threshold_above_available_edges_gives_zero(self):
        assert purchase_symmetry(_layout(SQUARE, C4), threshold=5) == 0.0


class TestTolerance:
    @pytest.mark.parametrize("scale", [0.01, 1.0, 37.0, 1000.0])
    def test_scale_invariant_by_default(self, scale):
        G = _layout(X_VS_STAR, X_VS_STAR_EDGES, scale=scale)
        assert purchase_symmetry(G) == pytest.approx(0.8125, abs=1e-9)

    def test_translation_and_rotation_invariant(self):
        G = _rotate(_layout(X_VS_STAR, X_VS_STAR_EDGES), 33.0)
        for n in G:
            G.nodes[n]["x"] += 123.0
            G.nodes[n]["y"] -= 45.0
        assert purchase_symmetry(G) == pytest.approx(0.8125, abs=1e-9)

    def test_pixel_mode(self):
        """A 200x200 square with one corner moved by 2 px. Under the default
        relative tolerance (0.001 x diagonal, about 0.28 px) the moved corner
        no longer mirrors. Under the paper's 3 px (pixel_tolerance=True) it
        does, giving 1."""
        coords = dict(SQUARE)
        coords["c"] = (2.0, 2.02)
        G = _layout(coords, C4, scale=100.0)
        assert purchase_symmetry(G) < 1.0
        assert purchase_symmetry(G, pixel_tolerance=True) == 1.0
        assert purchase_symmetry(G, tolerance=3.0, pixel_tolerance=True) == 1.0
        assert purchase_symmetry(G, tolerance=0.5, pixel_tolerance=True) < 1.0


class TestNodeTypes:
    def test_crossing_nodes_are_tagged(self):
        S = _simple_drawing(_layout({"a": (0, 0), "b": (2, 2), "c": (0, 2), "d": (2, 0)},
                                    [("a", "b"), ("c", "d")]))
        crossings, n_crossings = _crosses_promotion(S)
        assert n_crossings == 1 and len(crossings) == 1
        (m,) = crossings
        assert (S.nodes[m]["x"], S.nodes[m]["y"]) == (1.0, 1.0)
        assert S.nodes[m]["is_crossing"] is True and S.nodes[m]["is_segment"] is False
        assert sorted(S.degree(n) for n in S) == [1, 1, 1, 1, 4]
        assert {_node_type(S.nodes[n]) for n in S} == {REAL, CROSSING}

    def test_bend_nodes_are_tagged(self):
        S, _ = _promoted_drawing(_polyline_diamond(), None, 0.003, 0.0)
        kinds = {n: _node_type(d) for n, d in S.nodes(data=True)}
        assert kinds["a"] == kinds["b"] == REAL
        assert sorted(k for n, k in kinds.items() if n not in ("a", "b")) == [BEND, BEND]


class TestPromotion:
    def test_vertical_edge_split_in_order(self):
        G = _layout({"t": (0, 0), "u": (0, 4),
                     "p": (-1, 3), "q": (1, 3), "r": (-1, 1), "s": (1, 1)},
                    [("t", "u"), ("p", "q"), ("r", "s")])
        S = _simple_drawing(G)
        crossings, n_crossings = _crosses_promotion(S)
        assert n_crossings == 2
        at = {(S.nodes[m]["x"], S.nodes[m]["y"]): m for m in crossings}
        lower, upper = at[(0.0, 1.0)], at[(0.0, 3.0)]
        assert S.has_edge("t", lower) and S.has_edge(lower, upper) and S.has_edge(upper, "u")
        assert not S.has_edge("t", "u") and not S.has_edge("t", upper)

    def test_crossing_ids_do_not_clobber_existing_nodes(self):
        G = _layout({"_crossing_0": (0, 0), "b": (2, 2), "c": (0, 2), "d": (2, 0)},
                    [("_crossing_0", "b"), ("c", "d")])
        S = _simple_drawing(G)
        crossings, _ = _crosses_promotion(S)
        assert "_crossing_0" not in crossings
        assert (S.nodes["_crossing_0"]["x"], S.nodes["_crossing_0"]["y"]) == (0.0, 0.0)

    def test_concurrent_crossings_share_one_node(self):
        """The three long diagonals of a regular hexagon meet at the centre.
        Their pairwise intersection points differ only by float noise and
        must become a single degree-6 crossing node (paper §3: k edges
        through one point). The resulting six-armed star is symmetric."""
        hexagon = {i: (math.cos(i * math.pi / 3), math.sin(i * math.pi / 3)) for i in range(6)}
        G = _layout(hexagon, [(0, 3), (1, 4), (2, 5)], scale=100)
        S, n_crossings = _promoted_drawing(G, None, 0.003, 1e-9 * 200)
        crossings = [n for n, d in S.nodes(data=True) if d["is_crossing"]]
        assert n_crossings == 3 and len(crossings) == 1
        assert S.degree(crossings[0]) == 6
        assert purchase_symmetry(G) == pytest.approx(1.0, abs=1e-12)


class TestAxes:
    def test_square_axes(self):
        pos = {n: (float(x), float(y)) for n, (x, y) in SQUARE.items()}
        assert len(_find_axes(list(pos), pos, 1e-9, ((0.0, 0.0), (2.0, 2.0)))) == 4

    def test_coincident_nodes_generate_no_axis(self):
        pos = {"a": (0.0, 0.0), "b": (0.0, 0.0)}
        assert _find_axes(list(pos), pos, 1e-9, ((0.0, 0.0), (1.0, 1.0))) == []

    def test_rotated_rectangle_axes_deduplicated(self):
        """6 node pairs but only 4 distinct bisectors: each side-bisector is
        generated by two pairs. After a 30° rotation the duplicates differ by
        float noise and must still merge."""
        G = _rotate(_layout({"a": (0, 0), "b": (4, 0), "c": (4, 2), "d": (0, 2)}), 30.0)
        pos = {n: (G.nodes[n]["x"], G.nodes[n]["y"]) for n in G}
        xs, ys = [p[0] for p in pos.values()], [p[1] for p in pos.values()]
        axes = _find_axes(list(pos), pos, 1e-9 * 5, ((min(xs), min(ys)), (max(xs), max(ys))))
        assert len(axes) == 4

    def test_duplicate_axes_not_double_counted(self):
        """A 4x2 rectangle cycle (A = 8) has two symmetric subgraphs (one
        mirrored pair each), and a far isolated node at (2, 20) enlarges the
        whole hull to 8 + 36 = 44. Unsaturated: Sym = 16 / 44. Counting the
        duplicate axes would give 32 / 44."""
        G = _rotate(_layout({"a": (0, 0), "b": (4, 0), "c": (4, 2), "d": (0, 2), "e": (2, 20)},
                            [("a", "b"), ("b", "c"), ("c", "d"), ("d", "a")]), 30.0)
        assert purchase_symmetry(G) == pytest.approx(16 / 44, abs=1e-9)


def _jitter(G, amount, seed):
    rng = random.Random(seed)
    for n in G:
        G.nodes[n]["x"] += rng.uniform(-amount, amount)
        G.nodes[n]["y"] += rng.uniform(-amount, amount)
    return G


class TestEachSymmetryCountedOnce:
    """Under sub-tolerance noise, a symmetry is found on one slightly
    different axis per mirrored node pair. It must still count once."""

    SQUARE_FAR = {"a": (0, 0), "b": (2, 0), "c": (2, 2), "d": (0, 2), "e": (1, 20)}
    RECT_FAR = {"a": (0, 0), "b": (4, 0), "c": (4, 2), "d": (0, 2), "e": (2, 20)}

    def test_square_diagonals_are_distinct_symmetries(self):
        """Both diagonal axes mirror all four edges, but with different
        pairings, so each counts. The square (area 4) has 4 symmetric
        subgraphs, and the distant node makes the hull 4 + 18 = 22:
        Sym = 16 / 22. Keying on the edge set would give 12 / 22."""
        G = _layout(self.SQUARE_FAR, C4)
        assert purchase_symmetry(G) == pytest.approx(16 / 22, abs=1e-12)

    @pytest.mark.parametrize("coords, expected", [(SQUARE_FAR, 16 / 22), (RECT_FAR, 16 / 44)])
    def test_noise_does_not_double_count(self, coords, expected):
        """Corner noise of 0.002 (a tenth of the default tolerance, about 0.02
        here) leaves each symmetry intact. Without per-symmetry
        de-duplication these scored 1.0 and 0.73."""
        G = _jitter(_rotate(_layout(coords, C4), 30.0), 0.002, seed=1)
        assert purchase_symmetry(G) == pytest.approx(expected, abs=2e-3)

    def test_distinct_symmetries_not_chain_merged(self):
        """Regular K6 (many crossings, short segments near the centre) plus a
        distant node, with noise. Merging axes whose pair sets merely overlap
        chain-merged distinct symmetries here (score 0.36); exact pair-set
        keying keeps it at 1."""
        coords = {i: (math.cos(i * math.pi / 3), math.sin(i * math.pi / 3)) for i in range(6)}
        coords["z"] = (0.0, 6.0)
        G = _layout(coords, [(i, j) for i in range(6) for j in range(i + 1, 6)], scale=300)
        assert purchase_symmetry(_jitter(G, 0.4, seed=5)) == pytest.approx(1.0, abs=1e-9)

    def test_merge_helper(self):
        m = ((0, 1), (2, 3))
        same = [{(0, 1): (0.1, m), (2, 3): (0.0, m)}, {(2, 3): (0.2, m), (0, 1): (0.0, m)}]
        assert len(_merge_duplicate_symmetries(same)) == 1
        differ = [{(0, 1): (0.0, m), (2, 3): (0.0, m)}, {(0, 2): (0.0, m), (1, 3): (0.0, m)}]
        assert len(_merge_duplicate_symmetries(differ)) == 2


class TestParameters:
    def test_max_crossings_bails_out(self):
        G = _layout(SQUARE, C4 + [("a", "c"), ("b", "d")])  # 1 crossing
        assert purchase_symmetry(G, max_crossings=0) == 0.0
        assert purchase_symmetry(G, max_crossings=1) == 1.0

    @pytest.mark.parametrize("kwargs", [
        {"threshold": -1}, {"tolerance": -0.1}, {"fraction": -0.1}, {"fraction": 1.5},
    ])
    def test_out_of_range_rejected(self, kwargs):
        with pytest.raises(ValueError):
            purchase_symmetry(_layout(SQUARE, C4), **kwargs)

    def test_non_numeric_rejected(self):
        with pytest.raises(TypeError):
            purchase_symmetry(_layout(SQUARE, C4), threshold="2")


class TestHelpers:
    def test_reflect_and_within(self):
        axis = (1.0, 0.0, 1.0)  # the line x = 1
        assert _reflect((0.0, 5.0), axis) == (2.0, 5.0)
        assert _within((2.0, 5.0), (2.0, 5.3), 0.3)
        assert not _within((2.0, 5.0), (2.0, 5.31), 0.3)

    def test_collinear_robust_to_rounding(self):
        a = (57.68481726535624, -10.01217223887106)
        b = (59.84895442062421, -6.272278965113717)
        assert _are_collinear(a, b, b)
        assert _are_collinear((0.0, 0.0), (0.1, 0.3), (0.3, 0.9))
        assert not _are_collinear((0.0, 0.0), (1.0, 0.0), (0.0, 1e-6))

    def test_convex_hull_area(self):
        assert _convex_hull_area([(0, 0), (2, 0), (2, 2), (0, 2), (1, 1)]) == 4.0
        assert _convex_hull_area([(0, 0), (1, 1), (2, 2)]) == 0.0
        assert _convex_hull_area([]) == 0.0


# ---------------------------------------------------------------------------
# The fast path (vectorised reflection + KD-tree partner search) must equal a
# naive reading of the paper: every axis x every edge pair x both pairings.
# ---------------------------------------------------------------------------

def _naive_symmetry(G, threshold=2, tolerance=0.001, fraction=0.5):
    from geg.geg_parser import get_bounding_box
    min_x, min_y, max_x, max_y = get_bounding_box(G, promote=False)
    diag = math.hypot(max_x - min_x, max_y - min_y)
    tol, eps = tolerance * diag, 1e-9 * diag
    S, _ = _promoted_drawing(G, None, 0.003, eps)
    nodes = list(S)
    pos = {n: (S.nodes[n]["x"], S.nodes[n]["y"]) for n in nodes}
    P = [pos[n] for n in nodes]
    whole = _convex_hull_area(P)
    if whole <= 0:
        return 0.0
    types = [_node_type(S.nodes[n]) for n in nodes]
    idx = {n: i for i, n in enumerate(nodes)}
    edges = [(idx[u], idx[v]) for u, v in S.edges()]
    xs, ys = [p[0] for p in P], [p[1] for p in P]
    axes = _find_axes(nodes, pos, eps, ((min(xs), min(ys)), (max(xs), max(ys))))
    w = lambda a, b: 1.0 if types[a] == types[b] else fraction
    per_axis = []
    for axis in axes:
        found = {}
        for (a, (i, k)), (b, (j, l)) in itertools.combinations(enumerate(edges), 2):
            ri, rk = _reflect(P[i], axis), _reflect(P[k], axis)
            best = None
            for x, y in ((j, l), (l, j)):
                if not (_within(ri, P[x], tol) and _within(rk, P[y], tol)):
                    continue
                if i == x and _are_collinear(P[k], P[i], P[y]):
                    continue
                if k == y and _are_collinear(P[i], P[k], P[x]):
                    continue
                err = math.dist(ri, P[x]) + math.dist(rk, P[y])
                if best is None or err < best[0]:
                    best = (err, ((i, x), (k, y)))
            if best:
                found[(a, b)] = best
        if found:
            per_axis.append(found)
    tot_sym = tot_area = 0.0
    for found in _merge_duplicate_symmetries(per_axis):
        sub_edges = {e for key in found for e in key}
        if len(sub_edges) < threshold:
            continue
        sub_sym = sum(w(*m[0]) * w(*m[1]) for _, m in found.values()) / len(found)
        area = _convex_hull_area([P[v] for e in sub_edges for v in edges[e]])
        tot_area += area
        tot_sym += sub_sym * area
    return tot_sym / max(whole, tot_area)


def _noisy_mirrored(seed):
    rng = random.Random(seed)
    m = rng.randint(3, 5)
    noise = rng.choice([0.0, 0.02, 0.05, 0.1])   # around tolerance (0.001 x ~100)
    G = nx.Graph()
    for i in range(m):
        x, y = rng.uniform(5, 60), rng.uniform(0, 60)
        G.add_node(f"L{i}", x=-x + rng.uniform(-noise, noise), y=y + rng.uniform(-noise, noise))
        G.add_node(f"R{i}", x=x + rng.uniform(-noise, noise), y=y + rng.uniform(-noise, noise))
    pairs = [(i, j) for i in range(m) for j in range(i + 1, m)]
    rng.shuffle(pairs)
    for i, j in pairs[: rng.randint(m - 1, len(pairs))]:
        G.add_edge(f"L{i}", f"L{j}")
        if rng.random() < 0.8:
            G.add_edge(f"R{i}", f"R{j}")
    G.add_edge("L0", f"R{rng.randrange(m)}")  # a cross-axis edge -> crossings
    return G


class TestMatchesNaivePaperReading:
    @pytest.mark.parametrize("seed", range(10))
    def test_noisy_mirrored_drawings(self, seed):
        G = _noisy_mirrored(seed)
        for kwargs in ({}, {"threshold": 4}, {"fraction": 0.2}):
            assert purchase_symmetry(G, **kwargs) == pytest.approx(_naive_symmetry(G, **kwargs), abs=1e-12)

    @pytest.mark.parametrize("seed", range(4))
    def test_random_layouts(self, seed):
        G = nx.gnm_random_graph(9, 13, seed=seed)
        rng = random.Random(seed)
        for v in G:
            G.nodes[v]["x"], G.nodes[v]["y"] = rng.uniform(0, 100), rng.uniform(0, 100)
        assert purchase_symmetry(G, tolerance=0.01) == pytest.approx(
            _naive_symmetry(G, tolerance=0.01), abs=1e-12)

    def test_fixtures(self):
        for path in sorted(FIXTURES_DIR.glob("*.geg")):
            G = read_geg(str(path))
            assert purchase_symmetry(G) == pytest.approx(_naive_symmetry(G), abs=1e-12), path.stem


class TestFixtures:
    @pytest.mark.parametrize("path", sorted(FIXTURES_DIR.glob("*.geg")), ids=lambda p: p.stem)
    def test_in_unit_interval(self, path):
        v = purchase_symmetry(read_geg(str(path)))
        assert 0.0 <= v <= 1.0

    @pytest.mark.parametrize("name", ["pentagon", "unit_square_cycle", "unit_square_k4",
                                      "grid_3x3", "star_k1_4", "k5_crossed"])
    def test_symmetric_fixtures_score_one(self, name):
        G = read_geg(str(FIXTURES_DIR / f"{name}.geg"))
        assert purchase_symmetry(G) == pytest.approx(1.0, abs=1e-9)


def test_exported_from_package():
    assert geg.purchase_symmetry is purchase_symmetry
    assert "purchase_symmetry" in geg.__all__
