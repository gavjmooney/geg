"""Tests for geg.purchase_symmetry (Purchase 2002 symmetry metric).

PROVISIONAL metric: the definition is ported from `MetricsSuite.symmetry` in
gavjmooney/graph_metrics (commit 6de108e) and is pending Gavin's sign-off.
Values marked "reference" were cross-checked against that implementation on
pixel-scale copies of the drawing (sym_tolerance=3, distance tolerance 0.5);
they agree to ~1e-11 (the reference uses qhull's `QJ` joggle).

Recap of the definition (see the module docstring for details):
  - axes   = perpendicular bisectors of every pair of node positions
             (after curves- and crosses-promotion);
  - an axis is a local symmetry S if >= `threshold` edge pairs mirror;
  - Sym    = sum_S sym(S) * area(S) / max(area(hull), sum_S area(S)).
"""

import math
from pathlib import Path

import networkx as nx
import pytest

import geg
from geg import purchase_symmetry, read_geg
from geg.purchase_symmetry import (
    _are_collinear,
    _convex_hull_area,
    _crosses_promotion,
    _find_bisectors,
    _simple_drawing,
    _sym_value,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _layout(coords, edges=(), scale=1.0):
    G = nx.Graph()
    for n, (x, y) in coords.items():
        G.add_node(n, x=float(x) * scale, y=float(y) * scale)
    G.add_edges_from(edges)
    return G


SQUARE = {"a": (0, 0), "b": (2, 0), "c": (2, 2), "d": (0, 2)}
C4 = [("a", "b"), ("b", "c"), ("c", "d"), ("d", "a")]

# Left: an "X" whose centre (-2, 0) is a crossing (minor node).
# Right: its mirror image about x = 0, but as a star with a real centre node.
X_VS_STAR = {
    "a": (-3, -1), "b": (-1, 1), "c": (-3, 1), "d": (-1, -1),
    "r0": (2, 0), "r1": (3, -1), "r2": (1, 1), "r3": (3, 1), "r4": (1, -1),
}
X_VS_STAR_EDGES = [("a", "b"), ("c", "d"),
                   ("r0", "r1"), ("r0", "r2"), ("r0", "r3"), ("r0", "r4")]


class TestDegenerate:
    """Zero-area drawings return 0.0 (provisional; the reference raised)."""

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
        """Non-degenerate hull but nothing to mirror -> 0."""
        assert purchase_symmetry(_layout(SQUARE)) == 0.0


class TestHandComputed:
    def test_square_cycle_is_fully_symmetric(self):
        """C4 on a 2x2 square. The two diagonal axes each pass through two
        vertices, giving 2 mirrored pairs (shared node on the axis): sym 1,
        area 4. The edge-midpoint axes have only one mirrored pair each
        (< threshold 2). Sym = (4 + 4) / max(4, 8) = 1."""
        assert purchase_symmetry(_layout(SQUARE, C4)) == 1.0

    def test_equilateral_triangle_threshold_2_is_zero(self):
        """Each axis passes through one vertex: 1 mirrored pair (the two
        sides meeting there), the third side crosses the axis. 1 < 2 -> 0."""
        G = _layout({"a": (0, 0), "b": (2, 0), "c": (1, math.sqrt(3))},
                    [("a", "b"), ("b", "c"), ("c", "a")])
        assert purchase_symmetry(G) == 0.0

    def test_equilateral_triangle_threshold_1_is_one(self):
        """Same three axes, each now a local symmetry of area A with
        sym 1: Sym = 3A / max(A, 3A) = 1."""
        G = _layout({"a": (0, 0), "b": (2, 0), "c": (1, math.sqrt(3))},
                    [("a", "b"), ("b", "c"), ("c", "a")])
        assert purchase_symmetry(G, threshold=1) == 1.0

    def test_square_with_crossing_diagonals(self):
        """K4 on the square: the diagonals cross at (1, 1) and are split
        there. Every axis that qualifies mirrors pairs whose endpoints are of
        the same kind (sym 1) over the whole square -> 1."""
        G = _layout(SQUARE, C4 + [("a", "c"), ("b", "d")])
        assert purchase_symmetry(G) == 1.0

    def test_x_vs_star_mixed_node_kinds(self):
        """The left X and the right star are mirror images about x = 0, but
        the X's centre is a crossing (minor) and the star's is a real node,
        so each of the 4 mirrored arm pairs scores 0.5.

          x = 0     4 pairs, sym 0.5, area 12 (whole 6x2 hull)   -> 6
          y = 0     4 pairs (2 per shape), sym 1, area 12        -> 12
          x = -2    2 pairs (X arms), sym 1, area 4              -> 4
          x = 2     2 pairs (star arms), sym 1, area 4           -> 4
        Sym = (6 + 12 + 4 + 4) / max(12, 32) = 26 / 32 = 0.8125 (reference
        agrees)."""
        G = _layout(X_VS_STAR, X_VS_STAR_EDGES)
        assert purchase_symmetry(G) == pytest.approx(0.8125, abs=1e-12)

    def test_threshold_above_available_pairs_gives_zero(self):
        assert purchase_symmetry(_layout(SQUARE, C4), threshold=3) == 0.0


class TestReferenceQuirks:
    """Pins behaviour inherited from the reference on purpose. If Gavin
    decides to fix a quirk, these tests are the ones to update."""

    def test_mirror_pairing_depends_on_edge_orientation(self):
        """Two parallel vertical edges at x=0 and x=2, mirrored about x=1.
        When |p|≈|x| and |q|≈|y|, `_mirror` commits to the P↔X pairing; if
        that pairing fails the reflection-distance check it never tries
        P↔Y. So the same drawing scores 1 or 0 depending on which endpoint
        networkx lists first."""
        found = _layout({"a": (0, 0), "b": (0, 2), "c": (2, 0), "d": (2, 2)},
                        [("a", "b"), ("c", "d")])
        missed = _layout({"a": (0, 0), "b": (0, 2), "c": (2, 2), "d": (2, 0)},
                         [("a", "b"), ("c", "d")])
        assert purchase_symmetry(found, threshold=1) == 1.0
        assert purchase_symmetry(missed, threshold=1) == 0.0


class TestInvariance:
    @pytest.mark.parametrize("scale", [0.01, 1.0, 37.0, 1000.0])
    def test_scale_invariant_with_default_tolerances(self, scale):
        G = _layout(X_VS_STAR, X_VS_STAR_EDGES, scale=scale)
        assert purchase_symmetry(G) == pytest.approx(0.8125, abs=1e-9)

    def test_translation_invariant(self):
        G = _layout(X_VS_STAR, X_VS_STAR_EDGES)
        for n in G:
            G.nodes[n]["x"] += 123.0
            G.nodes[n]["y"] -= 45.0
        assert purchase_symmetry(G) == pytest.approx(0.8125, abs=1e-9)

    def test_absolute_tolerance_overrides_fraction(self):
        """A 2-unit offset breaks the mirror under the default (relative)
        tolerance, but is absorbed by a generous absolute tolerance."""
        coords = dict(SQUARE)
        coords["c"] = (2.0, 2.02)
        G = _layout(coords, C4, scale=100.0)
        assert purchase_symmetry(G) < 1.0
        assert purchase_symmetry(G, tolerance=5.0, distance_tolerance=5.0) == 1.0


class TestCurvesAndBends:
    def test_polyline_diamond(self):
        """Two polyline edges a->b bending through (2, 2) and (2, -2):
        after curves promotion this is a 4x4 diamond, fully symmetric."""
        G = nx.MultiGraph()
        G.add_node("a", x=0.0, y=0.0)
        G.add_node("b", x=4.0, y=0.0)
        G.add_edge("a", "b", id="e1", polyline=True, path="M0,0 L2,2 L4,0")
        G.add_edge("a", "b", id="e2", polyline=True, path="M0,0 L2,-2 L4,0")
        assert purchase_symmetry(G) == 1.0

    def test_bend_nodes_count_as_major(self):
        """Bend points behave like real nodes (as in the reference, where
        crosses promotion re-typed every pre-existing node as major), so the
        polyline diamond scores the same as the explicit 4-node cycle."""
        explicit = _layout({"a": (0, 0), "t": (2, 2), "b": (4, 0), "u": (2, -2)},
                           [("a", "t"), ("t", "b"), ("b", "u"), ("u", "a")])
        assert purchase_symmetry(explicit) == 1.0


class TestParameters:
    def test_max_crossings_bails_out(self):
        G = _layout(SQUARE, C4 + [("a", "c"), ("b", "d")])  # 1 crossing
        assert purchase_symmetry(G, max_crossings=0) == 0.0
        assert purchase_symmetry(G, max_crossings=1) == 1.0

    @pytest.mark.parametrize("kwargs", [
        {"threshold": -1},
        {"tolerance": -0.1},
        {"distance_tolerance": -0.1},
        {"tolerance_fraction": -0.1},
        {"distance_tolerance_fraction": -0.1},
    ])
    def test_negative_parameters_rejected(self, kwargs):
        with pytest.raises(ValueError):
            purchase_symmetry(_layout(SQUARE, C4), **kwargs)

    def test_non_numeric_threshold_rejected(self):
        with pytest.raises(TypeError):
            purchase_symmetry(_layout(SQUARE, C4), threshold="2")

    def test_threshold_zero_skips_empty_axes(self):
        """threshold=0: axes with no mirrored pair are skipped. (The
        reference broke out of the axis loop here, so its result depended
        on set iteration order.)"""
        assert purchase_symmetry(_layout(SQUARE, C4), threshold=0) == 1.0


class TestHelpers:
    def test_sym_value_matching_kinds(self):
        assert _sym_value(("a", "b"), ("c", "d"), set()) == 1.0
        assert _sym_value(("a", "m"), ("c", "n"), {"m", "n"}) == 1.0
        # Swapped pairing also counts as matching.
        assert _sym_value(("a", "m"), ("n", "c"), {"m", "n"}) == 1.0

    def test_sym_value_one_mismatch(self):
        assert _sym_value(("a", "m"), ("c", "d"), {"m"}) == 0.5

    def test_sym_value_two_mismatches(self):
        # Both endpoints of e1 are minor, e2 has none: P/X and Q/Y both
        # differ, and so do P/Y and Q/X.
        assert _sym_value(("m", "n"), ("c", "d"), {"m", "n"}) == 0.25

    def test_collinear_robust_to_rounding(self):
        """Crossing-node coordinates from a 20-node spring layout where the
        reference's exact six-term determinant left a non-zero residue for a
        triple that repeats one point (always collinear)."""
        a = (57.68481726535624, -10.01217223887106)
        b = (59.84895442062421, -6.272278965113717)
        assert _are_collinear(a, b, b)
        assert _are_collinear(a, a, b)
        assert _are_collinear((0.0, 0.0), (1.0, 1.0), (3.0, 3.0))
        assert _are_collinear((0.0, 0.0), (0.1, 0.3), (0.3, 0.9))  # inexact in binary
        assert not _are_collinear((0.0, 0.0), (1.0, 0.0), (0.0, 1e-6))

    def test_convex_hull_area(self):
        assert _convex_hull_area([(0, 0), (2, 0), (2, 2), (0, 2), (1, 1)]) == 4.0
        assert _convex_hull_area([(0, 0), (1, 1), (2, 2)]) == 0.0
        assert _convex_hull_area([(0, 0), (0, 0), (1, 0)]) == 0.0
        assert _convex_hull_area([]) == 0.0

    def test_find_bisectors_square(self):
        pos = {n: (float(x), float(y)) for n, (x, y) in SQUARE.items()}
        axes = _find_bisectors(list(pos), pos)
        assert set(axes) == {("y", 1.0), ("x", 1.0), (-1.0, 2.0), (1.0, 0.0)}

    def test_find_bisectors_skips_coincident_nodes(self):
        pos = {"a": (0.0, 0.0), "b": (0.0, 0.0)}
        assert _find_bisectors(list(pos), pos) == []

    def test_crosses_promotion_x(self):
        S = _simple_drawing(_layout({"a": (0, 0), "b": (2, 2), "c": (0, 2), "d": (2, 0)},
                                    [("a", "b"), ("c", "d")]))
        minor, n_crossings = _crosses_promotion(S)
        assert n_crossings == 1 and len(minor) == 1
        (m,) = minor
        assert (S.nodes[m]["x"], S.nodes[m]["y"]) == (1.0, 1.0)
        assert sorted(S.degree(n) for n in S) == [1, 1, 1, 1, 4]

    def test_crosses_promotion_orders_crossings_on_vertical_edge(self):
        """A vertical edge crossed twice must be split as a path in order
        along the edge (the reference sorted by x only, which mis-orders
        vertical edges)."""
        G = _layout({"t": (0, 0), "u": (0, 4),
                     "p": (-1, 3), "q": (1, 3), "r": (-1, 1), "s": (1, 1)},
                    [("t", "u"), ("p", "q"), ("r", "s")])
        S = _simple_drawing(G)
        minor, n_crossings = _crosses_promotion(S)
        assert n_crossings == 2
        at = {(S.nodes[m]["x"], S.nodes[m]["y"]): m for m in minor}
        lower, upper = at[(0.0, 1.0)], at[(0.0, 3.0)]
        assert S.has_edge("t", lower) and S.has_edge(lower, upper) and S.has_edge(upper, "u")
        assert not S.has_edge("t", "u") and not S.has_edge("t", upper)

    def test_crossing_node_ids_do_not_clobber_existing_nodes(self):
        G = _layout({"_crossing_0": (0, 0), "b": (2, 2), "c": (0, 2), "d": (2, 0)},
                    [("_crossing_0", "b"), ("c", "d")])
        S = _simple_drawing(G)
        minor, _ = _crosses_promotion(S)
        assert "_crossing_0" not in minor
        assert (S.nodes["_crossing_0"]["x"], S.nodes["_crossing_0"]["y"]) == (0.0, 0.0)


def _brute_force_symmetry(G, threshold, tolerance, distance_tolerance):
    """The metric with the `_candidate_pairs` prefilter removed (every edge
    pair tested), built from the module's own helpers."""
    import itertools
    from geg.geg_parser import curves_promotion
    from geg.purchase_symmetry import _axis_distances, _mirror

    S = _simple_drawing(curves_promotion(G))
    minor, _ = _crosses_promotion(S)
    pos = {n: (d["x"], d["y"]) for n, d in S.nodes(data=True)}
    whole = _convex_hull_area(list(pos.values()))
    if whole <= 0:
        return 0.0
    edges = list(S.edges())
    total_sym = total_area = 0.0
    for axis in _find_bisectors(list(S.nodes()), pos):
        dist = _axis_distances(axis, pos)
        pairs = [(a, b) for a, b in itertools.combinations(edges, 2)
                 if _mirror(a, b, dist, pos, tolerance, distance_tolerance)]
        if not pairs or len(pairs) < threshold:
            continue
        area = _convex_hull_area([pos[n] for a, b in pairs for n in (*a, *b)])
        total_area += area
        total_sym += sum(_sym_value(a, b, minor) for a, b in pairs) * area / len(pairs)
    return total_sym / max(whole, total_area)


class TestCandidatePrefilter:
    """`_candidate_pairs` must be a pure speed-up: identical values to
    testing every edge pair, including near-tolerance (noisy) mirrors."""

    @pytest.mark.parametrize("seed", range(12))
    def test_matches_brute_force(self, seed):
        import random
        rng = random.Random(seed)
        m = rng.randint(3, 5)
        noise = rng.choice([0.0, 0.4, 0.9, 1.5])  # around tolerance=1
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
        G.add_edge("L0", f"R{rng.randrange(m)}")  # a cross-axis edge
        for thr in (1, 2):
            expected = _brute_force_symmetry(G, thr, 1.0, 0.5)
            got = purchase_symmetry(G, threshold=thr, tolerance=1.0, distance_tolerance=0.5)
            assert got == expected


class TestFixtures:
    @pytest.mark.parametrize("path", sorted(FIXTURES_DIR.glob("*.geg")), ids=lambda p: p.stem)
    def test_in_unit_interval(self, path):
        v = purchase_symmetry(read_geg(str(path)))
        assert 0.0 <= v <= 1.0

    @pytest.mark.parametrize("name", ["pentagon", "unit_square_cycle", "grid_3x3", "star_k1_4"])
    def test_symmetric_fixtures_score_one(self, name):
        G = read_geg(str(FIXTURES_DIR / f"{name}.geg"))
        assert purchase_symmetry(G) == pytest.approx(1.0, abs=1e-9)


def test_exported_from_package():
    assert geg.purchase_symmetry is purchase_symmetry
    assert "purchase_symmetry" in geg.__all__
