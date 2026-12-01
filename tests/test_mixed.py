"""Tests for mi.mixed — the mixed search-space encoder."""

from __future__ import annotations

import math
import random

import pytest

from mi import mixed, optimize
from mi.mixed import (
    Categorical,
    Continuous,
    Integer,
    Ratio,
    Space,
    feasible,
)
from mi.plugin import SpacePlugin


# ---------------------------------------------------------------- width / encode layout

def test_width_matches_layout():
    space = Space([
        Continuous("pH", low=1.0, high=14.0),
        Continuous("T", low=273.0, high=400.0, log=True),
        Ratio("MoNi", low=1e-3, high=1e3),
        Categorical("agent", options=("citrate", "gluconate", "glycine")),
        Integer("pulses", low=1, high=10),
    ])
    # 1 + 1 + 1 + 3 (one-hot) + 1 = 7
    assert space.width == 7


def test_encode_continuous_linear():
    space = Space([Continuous("x", low=0.0, high=10.0)])
    assert space.encode({"x": 3.5}) == [3.5]


def test_encode_continuous_log():
    space = Space([Continuous("c", low=1e-3, high=1.0, log=True)])
    enc = space.encode({"c": 0.01})
    assert enc is not None and len(enc) == 1
    assert enc[0] == pytest.approx(-2.0)


def test_encode_ratio_from_tuple():
    space = Space([Ratio("r", low=0.01, high=100.0)])
    enc = space.encode({"r": (2.0, 4.0)})  # ratio = 0.5
    assert enc is not None
    assert enc[0] == pytest.approx(math.log10(0.5))


def test_encode_ratio_from_scalar():
    space = Space([Ratio("r", low=0.01, high=100.0)])
    enc = space.encode({"r": 0.5})
    assert enc is not None
    assert enc[0] == pytest.approx(math.log10(0.5))


def test_encode_categorical_one_hot():
    space = Space([Categorical("a", options=("x", "y", "z"))])
    assert space.encode({"a": "x"}) == [1.0, 0.0, 0.0]
    assert space.encode({"a": "y"}) == [0.0, 1.0, 0.0]
    assert space.encode({"a": "z"}) == [0.0, 0.0, 1.0]


def test_encode_integer():
    space = Space([Integer("n", low=0, high=5)])
    assert space.encode({"n": 3}) == [3.0]


# ---------------------------------------------------------------- encode failure modes

def test_encode_missing_key_returns_none():
    space = Space([Continuous("x", low=0.0, high=1.0)])
    assert space.encode({}) is None


def test_encode_non_numeric_returns_none():
    space = Space([Continuous("x", low=0.0, high=1.0)])
    assert space.encode({"x": "big"}) is None


def test_encode_bool_rejected_as_numeric():
    space = Space([Continuous("x", low=0.0, high=1.0)])
    assert space.encode({"x": True}) is None


def test_encode_unknown_category_returns_none():
    space = Space([Categorical("a", options=("x", "y"))])
    assert space.encode({"a": "z"}) is None


def test_encode_ratio_zero_denominator_returns_none():
    space = Space([Ratio("r", low=0.01, high=100.0)])
    assert space.encode({"r": (1.0, 0.0)}) is None


def test_encode_out_of_bounds_returns_none():
    space = Space([Continuous("x", low=0.0, high=1.0)])
    assert space.encode({"x": 5.0}) is None


# ---------------------------------------------------------------- round-trip

def test_roundtrip_continuous():
    space = Space([Continuous("x", low=0.0, high=10.0)])
    p = {"x": 3.7}
    assert space.decode(space.encode(p))["x"] == pytest.approx(3.7)


def test_roundtrip_continuous_log():
    space = Space([Continuous("c", low=1e-3, high=1.0, log=True)])
    p = {"c": 0.025}
    assert space.decode(space.encode(p))["c"] == pytest.approx(0.025)


def test_roundtrip_ratio():
    space = Space([Ratio("r", low=0.01, high=100.0)])
    p = {"r": (3.0, 4.0)}
    dec = space.decode(space.encode(p))
    assert dec["r"] == pytest.approx(0.75)


def test_roundtrip_integer():
    space = Space([Integer("n", low=0, high=10)])
    p = {"n": 7}
    dec = space.decode(space.encode(p))
    assert dec["n"] == 7


def test_roundtrip_categorical():
    space = Space([Categorical("a", options=("x", "y", "z"))])
    for opt in ("x", "y", "z"):
        dec = space.decode(space.encode({"a": opt}))
        assert dec["a"] == opt


# ---------------------------------------------------------------- no extrapolation

def test_no_extrapolation_ratio_stays_in_observed_box():
    space = Space([Ratio("r", low=0.01, high=1.0)])
    # Observed ratios in [0.05, 0.4]; dim declares high=1.0.
    observed = [{"r": 0.05}, {"r": 0.2}, {"r": 0.4}]
    rng = random.Random(0)
    samples = space.sample(observed, 500, rng)
    assert samples, "expected samples"
    for s in samples:
        assert 0.05 - 1e-9 <= s["r"] <= 0.4 + 1e-9, s


def test_no_extrapolation_continuous_stays_in_observed_box():
    space = Space([Continuous("x", low=-10.0, high=10.0)])
    observed = [{"x": 1.0}, {"x": 2.0}, {"x": 3.0}]
    rng = random.Random(0)
    samples = space.sample(observed, 500, rng)
    for s in samples:
        assert 1.0 - 1e-9 <= s["x"] <= 3.0 + 1e-9, s


def test_no_unseen_category():
    space = Space([Categorical("a", options=("citrate", "gluconate", "glycine"))])
    observed = [{"a": "citrate"}, {"a": "gluconate"}]
    rng = random.Random(0)
    samples = space.sample(observed, 500, rng)
    assert samples
    for s in samples:
        assert s["a"] in ("citrate", "gluconate"), s


def test_declared_bounds_opt_in_widens_the_box():
    space = Space([Continuous("x", low=0.0, high=100.0)])
    observed = [{"x": 1.0}, {"x": 2.0}]
    rng = random.Random(0)
    samples = space.sample(observed, 500, rng, use_declared_bounds={"x"})
    xs = [s["x"] for s in samples]
    # With declared bounds, at least one sample should exceed the observed max.
    assert any(x > 2.0 + 1e-9 for x in xs)


# ---------------------------------------------------------------- constraints

def test_constraint_rejects_infeasible():
    space = Space([Continuous("pH", low=0.0, high=14.0)])
    observed = [{"pH": 2.0}, {"pH": 6.0}, {"pH": 10.0}]
    rng = random.Random(0)
    samples = space.sample(observed, 200, rng, constraints=[lambda p: p["pH"] <= 4.0])
    assert samples
    for s in samples:
        assert s["pH"] <= 4.0 + 1e-9, s


def test_impossible_constraint_returns_without_hanging():
    space = Space([Continuous("x", low=0.0, high=1.0)])
    observed = [{"x": 0.5}]
    rng = random.Random(0)
    # Constraint is never satisfied.
    out = space.sample(observed, 10, rng, constraints=[lambda p: False])
    assert out == []


def test_feasible_helper():
    assert feasible({"x": 1}, None) is True
    assert feasible({"x": 1}, [lambda p: p["x"] > 0]) is True
    assert feasible({"x": 1}, [lambda p: p["x"] > 5]) is False


# ---------------------------------------------------------------- integer samples

def test_integer_samples_are_integral():
    space = Space([Integer("n", low=1, high=10)])
    observed = [{"n": 2}, {"n": 5}, {"n": 8}]
    rng = random.Random(0)
    samples = space.sample(observed, 100, rng)
    for s in samples:
        assert isinstance(s["n"], int)
        assert 2 <= s["n"] <= 8


# ---------------------------------------------------------------- SpacePlugin + propose

def test_space_plugin_wires_features_and_candidates():
    space = Space([
        Continuous("x", low=0.0, high=2.0),
        Categorical("k", options=("a", "b")),
    ])

    class MyPlugin(SpacePlugin):
        name = "mixed-test"
        better = {"m": "min"}
        constraints = []

    plugin = MyPlugin()
    plugin.space = space
    # features
    assert plugin.features({"x": 0.5, "k": "a"}) == [0.5, 1.0, 0.0]
    assert plugin.features({"x": 0.5}) is None
    # candidates
    rows = [{"params": {"x": 0.3, "k": "a"}}, {"params": {"x": 0.8, "k": "b"}}]
    cands = plugin.candidates(rows, 10, random.Random(0))
    assert cands
    for c in cands:
        assert "x" in c and "k" in c


def test_space_plugin_propose_runs_end_to_end():
    space = Space([Continuous("x", low=0.0, high=2.0)])

    class MyPlugin(SpacePlugin):
        name = "mixed-propose"
        better = {"m": "abs"}

    plugin = MyPlugin()
    plugin.space = space
    rows = [
        {"record": f"r{i}", "params": {"x": x}, "value": abs(x - 0.7), "sd": 0.01}
        for i, x in enumerate([0.1, 0.3, 0.5, 0.7, 0.9, 1.1, 1.3])
    ]
    picks = optimize.propose(plugin, rows, "m", n=3, seed=0, samples=500)
    assert picks
    for p in picks:
        assert "x" in p.params


# ---------------------------------------------------------------- summary

def test_summary_contains_each_dim_name_and_kind():
    space = Space([
        Continuous("pH", low=0.0, high=14.0),
        Ratio("MoNi", low=0.01, high=100.0),
        Categorical("agent", options=("citrate", "gluconate")),
        Integer("n", low=1, high=5),
    ])
    s = space.summary()
    assert s["width"] == space.width
    kinds = {d["name"]: d["kind"] for d in s["dims"]}
    assert kinds == {
        "pH": "continuous",
        "MoNi": "ratio",
        "agent": "categorical",
        "n": "integer",
    }


# ---------------------------------------------------------------- edge cases

def test_empty_observations_returns_no_samples():
    space = Space([Continuous("x", low=0.0, high=1.0)])
    assert space.sample([], 10, random.Random(0)) == []


def test_duplicate_dim_names_rejected():
    with pytest.raises(ValueError):
        Space([Continuous("x", low=0.0, high=1.0), Continuous("x", low=0.0, high=2.0)])


def test_decode_wrong_length_raises():
    space = Space([Continuous("x", low=0.0, high=1.0)])
    with pytest.raises(ValueError):
        space.decode([1.0, 2.0])
