"""Tests for the optimiser.

The GP is checked against a known function where the answer is obvious: a
parabola sampled on a grid should send the next proposal to the minimum.
"""

import random

import pytest

from mi import optimize
from mi.plugin import Plugin

GRID = [0.1, 0.3, 0.5, 0.7, 0.9, 1.1]


def rows(values):
    return [{"record": f"r{i}", "params": {"x": x}, "value": v, "sd": 0.01}
            for i, (x, v) in enumerate(zip(GRID, values))]


# ---------------------------------------------------------------- linear algebra

def test_cholesky_and_solve_roundtrip():
    a = [[4.0, 1.0], [1.0, 3.0]]
    lower = optimize.cholesky(a)
    x = optimize.cho_solve(lower, [1.0, 2.0])
    assert pytest.approx(4 * x[0] + x[1]) == 1.0
    assert pytest.approx(x[0] + 3 * x[1]) == 2.0


def test_cholesky_handles_singular_gracefully():
    lower = optimize.cholesky([[1.0, 1.0], [1.0, 1.0]])
    assert lower[0][0] > 0 and lower[1][1] > 0


# ---------------------------------------------------------------- GP

def test_gp_interpolates_observations():
    xs = [[0.0], [1.0], [2.0]]
    ys = [0.0, 1.0, 4.0]
    gp = optimize.GP(xs, ys, [1e-6] * 3)
    for x, y in zip(xs, ys):
        mu, var = gp.predict(x)
        assert mu == pytest.approx(y, abs=1e-2)
        assert var < 1e-2


def test_gp_uncertainty_grows_away_from_data():
    gp = optimize.GP([[0.0], [1.0]], [0.0, 1.0], [1e-4, 1e-4])
    _, near = gp.predict([0.5])
    _, far = gp.predict([5.0])
    assert far > near


# ---------------------------------------------------------------- EI

def test_ei_prefers_lower_prediction():
    best = 0.5
    low = optimize.expected_improvement(0.3, 0.01, best)
    high = optimize.expected_improvement(0.9, 0.01, best)
    assert low > high


def test_ei_rewards_uncertainty_at_equal_mean():
    best = 0.5
    sure = optimize.expected_improvement(0.6, 0.001, best)
    unsure = optimize.expected_improvement(0.6, 0.5, best)
    assert unsure > sure


# ---------------------------------------------------------------- propose

def test_propose_finds_the_minimum_of_a_parabola():
    # |x - 0.62| is minimised at 0.62; the grid straddles it.
    values = [abs(x - 0.62) for x in GRID]
    plugin = Plugin()
    picks = optimize.propose(plugin, rows(values), "dG_H", n=3, seed=0, samples=2000)
    assert picks, "expected at least one proposal"
    assert all(isinstance(p.params["x"], float) for p in picks)
    best_x = picks[0].params["x"]
    assert abs(best_x - 0.62) < 0.15


def test_propose_rejects_too_few_observations():
    plugin = Plugin()
    with pytest.raises(ValueError, match="at least 5"):
        optimize.propose(plugin, rows([0.1, 0.2, 0.3]), "dG_H")


def test_propose_skips_unencodable_rows():
    plugin = Plugin()
    data = rows([abs(x - 0.62) for x in GRID])
    data.append({"record": "bad", "params": {}, "value": 0.0, "sd": None})
    picks = optimize.propose(plugin, data, "dG_H", n=2, seed=0, samples=500)
    assert len(picks) == 2


def test_propose_does_not_repeat_measured_points():
    values = [abs(x - 0.62) for x in GRID]
    plugin = Plugin()
    picks = optimize.propose(plugin, rows(values), "dG_H", n=3, seed=0, samples=2000)
    for p in picks:
        for x in GRID:
            assert abs(p.params["x"] - x) > 0.02


def test_propose_is_deterministic_given_a_seed():
    values = [abs(x - 0.62) for x in GRID]
    plugin = Plugin()
    a = optimize.propose(plugin, rows(values), "dG_H", n=3, seed=7, samples=800)
    b = optimize.propose(plugin, rows(values), "dG_H", n=3, seed=7, samples=800)
    assert [p.params for p in a] == [p.params for p in b]


# ---------------------------------------------------------------- her plugin

def test_her_features_and_family():
    from mi.plugin import load as load_plugin
    her = load_plugin("her")
    assert her.features({"at_frac": {"Ni": 0.75, "Mo": 0.25}}) == [0.0, 0.25, 0.0, 0.0]
    assert her.features({}) is None
    assert her._family({"Ni": 0.75, "Mo": 0.25}) == ("Ni", "Mo")
    assert her._family({"Ni": 1.0}) is None


def test_her_candidates_stay_inside_measured_families():
    from mi.plugin import load as load_plugin
    her = load_plugin("her")
    data = [
        {"params": {"at_frac": {"Ni": 0.75, "Mo": 0.25}}, "value": -0.46},
        {"params": {"at_frac": {"Ni": 0.50, "Mo": 0.50}}, "value": -1.13},
    ]
    cands = her.candidates(data, 3, random.Random(0))
    assert cands
    for c in cands:
        frac = c["at_frac"]
        assert set(frac) == {"Ni", "Mo"}
        assert 0.10 <= frac["Mo"] <= 0.60


def test_her_propose_stays_in_search_space():
    from mi.plugin import load as load_plugin
    her = load_plugin("her")
    data = [
        {"record": f"r{i}", "params": {"at_frac": {"Ni": 1 - f, "Mo": f}}, "value": abs(f - 0.4), "sd": 0.02}
        for i, f in enumerate([0.1, 0.2, 0.3, 0.4, 0.5, 0.6])
    ]
    picks = optimize.propose(her, data, "dG_H", n=3, seed=1, samples=2000)
    assert picks
    for p in picks:
        frac = p.params["at_frac"]
        assert abs(sum(frac.values()) - 1.0) < 1e-9
        assert set(frac) == {"Ni", "Mo"}


def test_default_candidates_never_extrapolate():
    """Regression: the sampler must stay inside the observed box.

    If it drifts outward, the GP variance grows and EI rewards ignorance, which
    shows up as proposals beyond every measurement.
    """
    plugin = Plugin()
    data = rows([abs(x - 0.62) for x in GRID])
    cands = plugin.candidates(data, 5, random.Random(0))
    lo, hi = min(GRID), max(GRID)
    for c in cands:
        assert lo - 1e-9 <= c["x"] <= hi + 1e-9


# ---------------------------------------------------------------- grouping

def test_group_averages_replicates_and_reports_spread():
    from mi import report
    from mi.plugin import load as load_plugin
    her = load_plugin("her")
    rows = [
        {"record": f"u/NiMo25s{i}/H", "params": {"surface": f"NiMo25s{i}_111"},
         "value": v, "unit": "eV", "sd": None}
        for i, v in enumerate([-0.30, -0.50, -0.40])
    ]
    grouped = report.group(rows, her)
    assert len(grouped) == 1
    g = grouped[0]
    assert g["record"] == "NiMo25_111"
    assert g["value"] == pytest.approx(-0.40)
    assert g["sd"] == pytest.approx(0.10, abs=0.01)
    assert g["n"] == 3
    assert len(g["replicates"]) == 3


def test_group_leaves_unseeded_records_alone():
    from mi import report
    from mi.plugin import load as load_plugin
    her = load_plugin("her")
    rows = [{"record": "u/Pt_111/H", "params": {"surface": "Pt_111"}, "value": -0.09}]
    grouped = report.group(rows, her)
    assert len(grouped) == 1
    assert grouped[0]["record"] == "u/Pt_111/H"
    assert grouped[0]["value"] == -0.09


def test_group_is_noop_without_group_key():
    from mi import report
    from mi.plugin import Plugin
    rows = [{"record": "a", "params": {}, "value": 1.0},
            {"record": "b", "params": {}, "value": 2.0}]
    assert report.group(rows, Plugin()) == rows


def test_her_group_key_strips_seed():
    from mi.plugin import load as load_plugin
    her = load_plugin("her")
    assert her.group_key({"surface": "CoMo25s4_111"}) == "CoMo25_111"
    assert her.group_key({"surface": "Pt_111"}) == "Pt_111"
    assert her.group_key({}) is None


def test_features_called_once_per_candidate():
    """Regression: selection used to re-encode inside an O(n²) loop.

    A plugin whose ``features`` is expensive (composition parsing) made
    ``propose`` hang on a real project while passing on five fixtures.
    """
    from mi import optimize

    calls = {"n": 0}

    class Counting(Plugin):
        def features(self, params):
            calls["n"] += 1
            return super().features(params)

    plugin = Counting()
    data = [
        {"record": f"r{i}", "params": {"x": x}, "value": abs(x - 0.62), "sd": 0.01}
        for i, x in enumerate([0.1, 0.3, 0.5, 0.7, 0.9, 1.1])
    ]
    optimize.propose(plugin, data, "dG_H", n=3, seed=0, samples=300)
    # 6 observations + at most one call per candidate; nothing quadratic.
    assert calls["n"] < 6 + 300 * 2


# ----------------------------------------------------- constrained proposals

import random as _random


class _Square(Plugin):
    """A 1-D search space with a feasibility boundary at x = 0.5."""

    better = {"y": "min"}

    def features(self, params):
        return [params["x"]] if "x" in params else None

    def candidates(self, rows, samples, rng):
        return [{"x": rng.random()} for _ in range(samples)]


def _rows(n=12, feasible_below=0.5):
    rows = []
    for i in range(n):
        x = (i + 0.5) / n
        rows.append({
            "params": {"x": x},
            "value": abs(x - 0.3),
            "sd": None,
            "feasible": x < feasible_below,
        })
    return rows


def test_constraints_remove_infeasible_candidates_from_the_pool():
    plugin = _Square()
    found = optimize.propose(
        plugin, _rows(), "y", n=4, samples=400,
        constraints=[lambda p: p["x"] < 0.5],
    )
    assert found, "expected proposals"
    assert all(p.params["x"] < 0.5 for p in found), [p.params for p in found]


def test_constraints_without_labels_still_filter_but_do_not_reweight():
    """No ``feasible`` on the rows -> no P(feasible) model, only filtering.

    Inventing a classifier from an empty label set would silently change every
    existing project's ranking; the unweighted behaviour must survive.
    """
    rows = [{"params": r["params"], "value": r["value"], "sd": None} for r in _rows()]
    assert optimize.feasible_weight(
        [(plugin_vec, 0.0, None, r) for plugin_vec, r in
         (( _Square().features(r["params"]), r) for r in rows)],
        _Square(), "y", [lambda p: True], [[0.1], [0.2]],
    ) is None


def test_feasibility_is_used_as_a_probability_not_only_a_filter():
    """Two candidates, same EI, only one near the feasible region.

    The weighting has to change the order, which a pure filter cannot do when
    both candidates pass the predicate.
    """
    # Sparse observations, so a candidate can be close to the boundary yet far
    # from anything measured (the min_distance de-duplication would otherwise
    # reject both candidates before the weighting could matter).
    rows = [{"params": {"x": x}, "value": abs(x - 0.45), "sd": None,
             "feasible": x < 0.5} for x in (0.05, 0.15, 0.25, 0.35, 0.42, 0.7, 0.85)]
    plugin = _Square()

    class _Fixed(_Square):
        def candidates(self, rows, samples, rng):
            # Both are far enough from every observed point to survive the
            # min_distance de-duplication; the difference is the feasibility
            # probability, not the distance to the data.
            return [{"x": 0.505}, {"x": 0.995}]

    # Compare the two EIs directly: the ranking must *change* with the
    # weighting. Asserting only on the winner passed even with the weighting
    # disabled, because EI alone already preferred the boundary point.
    plain = optimize.propose(plugin=_Fixed(), rows=rows, metric="y", n=2,
                             samples=2, constraints=[lambda p: True])
    weighted = {round(p.params["x"], 3): p.ei for p in plain}

    def _ei_without_constraints():
        # Recompute what EI would be with no feasibility information at all.
        return optimize.propose(plugin=_Fixed(), rows=[
            {k: v for k, v in r.items() if k != "feasible"} for r in rows
        ], metric="y", n=2, samples=2, constraints=[lambda p: True])

    no_label = {round(p.params["x"], 3): p.ei for p in _ei_without_constraints()}
    assert set(weighted) == set(no_label), (weighted, no_label)
    # x=0.995 is on the infeasible side, so its weighted EI must drop clearly
    # (measured ~8x here; the point is that it is penalised at all, which the
    # filter-only version cannot do because both candidates pass the predicate).
    assert weighted[0.995] < 0.5 * no_label[0.995], (weighted, no_label)
    # x=0.505 sits just inside; the penalty there must be mild by comparison.
    assert weighted[0.505] > weighted[0.995], (weighted, no_label)


def test_feasible_helper():
    assert optimize.feasible({"a": 1}, [lambda p: p["a"] > 0])
    assert not optimize.feasible({"a": -1}, [lambda p: p["a"] > 0])
    assert optimize.feasible({}, [])


def test_plugin_declared_constraints_apply_by_default():
    """A project should declare its feasibility rule once, not at every call.

    ``SpacePlugin.constraints`` existed and was used by the sampler, but
    ``propose()`` never consulted it, so the optimiser could rank points the
    project had already declared impossible.
    """

    class _Bounded(_Square):
        constraints = [lambda p: p["x"] < 0.4]

    rows = [{"params": {"x": (i + 0.5) / 12}, "value": abs((i + 0.5) / 12 - 0.3),
             "sd": None} for i in range(12)]
    found = optimize.propose(_Bounded(), rows, "y", n=3, samples=300)
    assert found
    assert all(p.params["x"] < 0.4 for p in found), [p.params for p in found]


def test_explicit_constraints_override_the_plugin_default():
    class _Bounded(_Square):
        constraints = [lambda p: p["x"] < 0.4]

    rows = [{"params": {"x": (i + 0.5) / 12}, "value": abs((i + 0.5) / 12 - 0.3),
             "sd": None} for i in range(12)]
    found = optimize.propose(_Bounded(), rows, "y", n=3, samples=300,
                             constraints=[lambda p: p["x"] < 0.9])
    assert any(p.params["x"] >= 0.4 for p in found), [p.params for p in found]


def test_propose_multi_respects_plugin_constraints():
    """The Pareto path is still a proposal path; it must honour the same rule.

    ``propose()`` filtered by the plugin's constraints but ``propose_multi()``
    did not, so a project that declared "keep the coating Ni-based" could be
    handed Pareto suggestions that broke it.
    """

    class _Bounded(_Square):
        better = {"y": "max", "z": "max"}
        constraints = [lambda p: p["x"] < 0.4]

    rows = []
    for i in range(12):
        x = (i + 0.5) / 12
        rows.append({"params": {"x": x}, "values": {"y": x, "z": 1.0 - x},
                     "sd": None})
    found = optimize.propose_multi(_Bounded(), rows, ["y", "z"], n=4, samples=400)
    assert found
    assert all(p.params["x"] < 0.4 for p in found), [p.params for p in found]
