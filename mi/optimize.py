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
from dataclasses import dataclass, field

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
    """Map a raw metric onto a quantity to minimise.

    ``better`` says which direction wins: "abs" wants zero, "min" wants small,
    and "max" wants large. Ignoring "max" here — returning the raw value — made
    the optimiser minimise a metric it was told to maximise, so a project whose
    best result is the largest conductivity would have been sent its worst
    candidates. Negating is the standard conversion for a minimising acquisition.
    """
    mode = plugin.better.get(metric, "abs")
    if mode == "abs":
        return abs(value)
    if mode == "max":
        return -value
    return value


def propose(plugin: Plugin, rows: list[dict], metric: str, *, n: int = 5,
            seed: int = 0, samples: int = 4000,
            min_distance: float = 0.04, constraints=None) -> list[Proposal]:
    """Fit a GP to the recorded values and return the n most promising params.

    ``n`` is how many proposals to return; ``samples`` is how many candidates to
    score. They are different numbers, and conflating them (passing the proposal
    count as the plugin's sample budget) silently inflated the workload by two
    orders of magnitude on real data.

    ``constraints`` are feasibility predicates. They do two different jobs, and
    both are wanted: candidates that fail are dropped from the pool (so we do not
    look somewhere impossible), and — when the records carry a ``feasible``
    flag — a second GP learns where the boundary is and EI is multiplied by
    P(feasible). Filtering alone cannot tell a region that is *probably* fine
    from one that is *certainly* fine.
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

    # A plugin may declare its own feasibility predicates (a solubility limit,
    # a coating that must stay Ni-based). They apply unless the caller passed
    # an explicit set, so a project does not have to repeat itself at every
    # call site.
    if constraints is None:
        constraints = list(getattr(plugin, "constraints", []) or [])
    rng = random.Random(seed)
    pool = plugin.candidates([u[3] for u in usable], samples, rng)
    if constraints:
        pool = [p for p in pool if feasible(p, constraints)]

    # P(feasible) per candidate, when the data can support it (a 0/1 label on
    # the rows). None means "no constraint information" — the behaviour is then
    # exactly what it was before this argument existed.
    weights = None
    if constraints:
        pool_vecs = [v for v in (plugin.features(p) for p in pool) if v is not None]
        weights = feasible_weight(usable, plugin, metric, constraints, pool_vecs)

    # Encode each candidate once. ``features`` may be more than a dict lookup
    # (the HER plugin parses a composition), so calling it again inside the
    # de-duplication loop turned selection into an accidental O(n²) with a
    # string parse on every inner step — fine for five fixtures, a hang on a
    # real project.
    scored: list[tuple[Proposal, list[float]]] = []
    weight_index = 0
    for params in pool:
        vec = plugin.features(params)
        if vec is None:
            continue
        mu, var = gp.predict(vec)
        ei = expected_improvement(mu, var, best)
        if weights is not None:
            # weights were computed over the same order as pool_vecs, which
            # skipped the None features; advance only when there is a vector.
            p_feas = weights[weight_index] if weight_index < len(weights) else 1.0
            ei *= p_feas
        weight_index += 1
        scored.append(
            (
                Proposal(params=params, predicted=mu, sd=math.sqrt(var),
                         ei=ei, score=0.0),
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


# ------------------------------------------------- constrained and multi-objective

def probability_of_improvement_feasible(mu: float, var: float, threshold: float) -> float:
    """P(feasible) from a regression on a 0/1 feasibility label.

    The standard constrained-BO trick (Gardner et al. 2014): fit a second GP to
    "was this point feasible", then weight EI by that probability. Filtering the
    candidate pool — which ``Space.sample(constraints=...)`` already does —
    shapes where we *look* but teaches the model nothing about where the
    constraint boundary is.
    """
    sd = math.sqrt(max(var, 1e-12))
    return norm_cdf((mu - threshold) / sd)


def feasible(params: dict, constraints) -> bool:
    """True when every predicate accepts the point."""
    return all(bool(c(params)) for c in constraints)


def feasible_weight(usable, plugin: Plugin, metric: str,
                    constraints, sample_vecs: list[list[float]]) -> list[float] | None:
    """P(feasible) for each candidate vector, or None when the data cannot say.

    ``usable`` is the (vec, objective, sd, row) list ``propose`` already built.
    A row contributes a label only if it carries ``feasible``; a project that has
    never recorded an infeasible point keeps the unweighted behaviour it had,
    rather than having a GP invented from three identical labels.
    """
    labels = []
    vecs = []
    for item in usable:
        row = item[3]
        flag = row.get("feasible")
        if flag is None:
            continue
        vecs.append(item[0])
        labels.append(float(bool(flag)))
    if len(labels) < 3 or len(set(labels)) < 2:
        return None
    gp = GP(vecs, labels, [0.01] * len(labels))
    out = []
    for vec in sample_vecs:
        mu, var = gp.predict(vec)
        out.append(probability_of_improvement_feasible(mu, var, 0.5))
    return out


@dataclass
class ParetoProposal:
    """One candidate for a multi-objective run."""

    params: dict
    predicted: dict          # metric -> predicted objective value
    pareto: bool             # on the current predicted front
    score: float
    point: list = field(default_factory=list)   # the objective vector

    def as_dict(self) -> dict:
        return {"params": self.params, "predicted": self.predicted, "pareto": self.pareto}


def dominates(a: list[float], b: list[float]) -> bool:
    """True when a is no worse in every objective and better in at least one.

    All objectives are already mapped to "smaller is better" by ``objective()``,
    so the comparison needs no notion of max/min here.
    """
    return all(x <= y for x, y in zip(a, b)) and any(x < y for x, y in zip(a, b))


def pareto_front(points: list[list[float]]) -> list[bool]:
    n = len(points)
    on = [True] * n
    for i in range(n):
        if not on[i]:
            continue
        for j in range(n):
            if i != j and on[j] and dominates(points[j], points[i]):
                on[i] = False
                break
    return on


def propose_multi(plugin: Plugin, rows: list[dict], metrics: list[str], *, n: int = 5,
                  seed: int = 0, samples: int = 4000,
                  min_distance: float = 0.04) -> list[ParetoProposal]:
    """Propose candidates across several objectives at once.

    A single weighted sum would need weights nobody can defend before the data
    exists, and "the best η10" is exactly the objective the note rules out (it
    rewards roughness). Instead each objective gets its own GP, candidates are
    scored by the *hypervolume contribution* of their predicted point — a
    scalarisation that only prefers points which expand the front — and the
    caller gets the front's shape rather than one arbitrary winner.

    Rows must carry ``values: {metric: number}``; a row missing an objective is
    skipped for that objective's fit but still counts for the others.
    """
    usable = []
    for row in rows:
        vec = plugin.features(row.get("params") or {})
        if vec is None:
            continue
        values = row.get("values") or {}
        present = {m: values[m] for m in metrics if values.get(m) is not None}
        if len(present) < len(metrics):
            continue
        usable.append((vec, present, row))
    if len(usable) < 5:
        raise ValueError(
            f"need at least 5 records with all of {', '.join(metrics)} "
            f"and encodable parameters, got {len(usable)}")

    gps: dict[str, GP] = {}
    for m in metrics:
        xs = [u[0] for u in usable]
        ys = [objective(u[1][m], m, plugin) for u in usable]
        sds = [((1.5 * u[2].get("sd")) if u[2].get("sd") else 0.05) ** 2 for u in usable]
        gps[m] = GP(xs, ys, sds)

    rng = random.Random(seed)
    pool = plugin.candidates([u[2] for u in usable], samples, rng)
    # A Pareto proposal is still a proposal: the same feasibility predicates that
    # shape the single-objective pool apply here. Omitting them let a project
    # that had declared "keep the coating Ni-based" receive multi-objective
    # suggestions that broke that constraint.
    constraints = list(getattr(plugin, "constraints", []) or [])
    if constraints:
        pool = [p for p in pool if feasible(p, constraints)]

    scored: list[ParetoProposal] = []
    for params in pool:
        vec = plugin.features(params)
        if vec is None:
            continue
        predicted, point = {}, []
        for m in metrics:
            mu, _var = gps[m].predict(vec)
            predicted[m] = mu
            point.append(mu)
        scored.append(ParetoProposal(params=params, predicted=predicted, pareto=False,
                                     score=0.0, point=point))

    if scored:
        on = pareto_front([p.point for p in scored])
        for p, flag in zip(scored, on):
            p.pareto = flag
        # Hypervolume contribution is expensive to compute exactly; the number of
        # front points that a candidate dominates is a cheap, monotone proxy that
        # still refuses interior points.
        for p in scored:
            p.score = float(sum(dominates(p.point, q.point)
                                for q in scored if q is not p))

    scored.sort(key=lambda p: (not p.pareto, -p.score))
    picked: list[ParetoProposal] = []
    picked_vecs: list[list[float]] = []
    measured = [u[0] for u in usable]
    for cand in scored:
        vec = plugin.features(cand.params)
        if vec is None:
            continue
        if any(_close(vec, pv) < min_distance for pv in picked_vecs):
            continue
        if any(_close(vec, mv) < min_distance for mv in measured):
            continue
        picked.append(cand)
        picked_vecs.append(vec)
        if len(picked) >= n:
            break
    return picked
