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
