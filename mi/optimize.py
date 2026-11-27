"""Gaussian-process Bayesian optimisation, in plain Python.

No numpy: a handful to a few hundred observations is the regime this targets,
where a Cholesky factorisation of a 200×200 matrix is instantaneous and a
dependency-free install matters more than speed.

The optimiser is generic. **What** to propose and **how to encode** it is the
plugin's job: ``features()`` turns a parameter dict into a vector and
``candidates()`` proposes parameter dicts inside the region the data covers.
This keeps "NiCo25 means 25 at% Co on an fcc (111) slab" out of the harness.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass

from .plugin import Plugin


# ---------------------------------------------------------------- linear algebra

def cholesky(a: list[list[float]]) -> list[list[float]]:
    n = len(a)
    lower = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            s = sum(lower[i][k] * lower[j][k] for k in range(j))
            if i == j:
                lower[i][i] = math.sqrt(max(a[i][i] - s, 1e-12))
            else:
                lower[i][j] = (a[i][j] - s) / lower[j][j]
    return lower


def cho_solve(lower: list[list[float]], b: list[float]) -> list[float]:
    n = len(lower)
    y = [0.0] * n
    for i in range(n):
        y[i] = (b[i] - sum(lower[i][k] * y[k] for k in range(i))) / lower[i][i]
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (y[i] - sum(lower[k][i] * x[k] for k in range(i + 1, n))) / lower[i][i]
    return x


# ---------------------------------------------------------------- GP

class GP:
    """Zero-mean GP with an isotropic RBF kernel and per-point noise."""

    def __init__(self, xs: list[list[float]], ys: list[float], noise: list[float],
                 length_scale: float = 0.35):
        if not xs:
            raise ValueError("GP needs at least one observation")
        self.xs, self.ys, self.length_scale = xs, ys, length_scale
        self.mean = sum(ys) / len(ys)
        spread = max(ys) - min(ys)
        self.scale = max(spread * spread, 1.0)
        n = len(xs)
        k = [[self.kernel(xs[i], xs[j]) for j in range(n)] for i in range(n)]
        for i in range(n):
            k[i][i] += max(noise[i], 1e-4)
        self.lower = cholesky(k)
        self.alpha = cho_solve(self.lower, [v - self.mean for v in ys])

    def kernel(self, a: list[float], b: list[float]) -> float:
        d2 = sum((p - q) ** 2 for p, q in zip(a, b))
        return self.scale * math.exp(-0.5 * d2 / (self.length_scale ** 2))

    def predict(self, x: list[float]) -> tuple[float, float]:
        ks = [self.kernel(x, xi) for xi in self.xs]
        mu = self.mean + sum(k * a for k, a in zip(ks, self.alpha))
        v = cho_solve(self.lower, ks)
        var = self.kernel(x, x) - sum(k * vi for k, vi in zip(ks, v))
        return mu, max(var, 1e-9)


# ---------------------------------------------------------------- improvement

def norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def norm_pdf(z: float) -> float:
    return math.exp(-0.5 * z * z) / math.sqrt(2.0 * math.pi)


def expected_improvement(mu: float, var: float, best: float) -> float:
    """Expected improvement for minimisation."""
    sd = math.sqrt(var)
    z = (best - mu) / sd
    return (best - mu) * norm_cdf(z) + sd * norm_pdf(z)


# ---------------------------------------------------------------- propose

@dataclass
class Proposal:
    params: dict
    predicted: float
    sd: float
    ei: float
    score: float

    def as_dict(self, metric: str) -> dict:
        return {
            "params": self.params,
            "predicted": {metric: self.predicted, "sd": self.sd, "ei": self.ei},
        }


def objective(value: float, metric: str, plugin: Plugin) -> float:
    """Map a raw metric onto a quantity to minimise."""
    return abs(value) if plugin.better.get(metric, "abs") == "abs" else value


def propose(plugin: Plugin, rows: list[dict], metric: str, *, n: int = 5,
            seed: int = 0, samples: int = 4000,
            min_distance: float = 0.04) -> list[Proposal]:
    """Fit a GP to the recorded values and return the n most promising params.

    ``n`` is how many proposals to return; ``samples`` is how many candidates to
    score. They are different numbers, and conflating them (passing the proposal
    count as the plugin's sample budget) silently inflated the workload by two
    orders of magnitude on real data.
    """
    usable = []
    for row in rows:
        if row.get("value") is None:
            continue
        vec = plugin.features(row.get("params") or {})
        if vec is None:
            continue
        usable.append((vec, objective(row["value"], metric, plugin), row.get("sd"), row))

    if len(usable) < 5:
        raise ValueError(f"need at least 5 records with encodable parameters, got {len(usable)}")

    gp = GP(
        [u[0] for u in usable],
        [u[1] for u in usable],
        [((1.5 * u[2]) if u[2] else 0.05) ** 2 for u in usable],
    )
    best = min(u[1] for u in usable)

    rng = random.Random(seed)
    pool = plugin.candidates([u[3] for u in usable], samples, rng)

    # Encode each candidate once. ``features`` may be more than a dict lookup
    # (the HER plugin parses a composition), so calling it again inside the
    # de-duplication loop turned selection into an accidental O(n²) with a
    # string parse on every inner step — fine for five fixtures, a hang on a
    # real project.
    scored: list[tuple[Proposal, list[float]]] = []
    for params in pool:
        vec = plugin.features(params)
        if vec is None:
            continue
        mu, var = gp.predict(vec)
        scored.append(
            (
                Proposal(params=params, predicted=mu, sd=math.sqrt(var),
                         ei=expected_improvement(mu, var, best), score=0.0),
                vec,
            )
        )
    scored.sort(key=lambda pair: -pair[0].ei)

    measured = [u[0] for u in usable]
    picked: list[Proposal] = []
    picked_vecs: list[list[float]] = []
    for cand, vec in scored:
        if any(_close(vec, pv) < min_distance for pv in picked_vecs):
            continue
        if any(_close(vec, mv) < min_distance for mv in measured):
            continue
        picked.append(cand)
        picked_vecs.append(vec)
        if len(picked) >= n:
            break
    return picked


def _close(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return float("inf")
    return max(abs(x - y) for x, y in zip(a, b))
