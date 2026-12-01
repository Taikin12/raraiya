"""Mixed search-space encoder for Bayesian optimisation.

A real project (a plating-bath search, say) does not have a single ``x`` knob.
It has continuous concentrations (sometimes on a log scale), ratios between
concentrations, categorical choices (which complexing agent?), and integer
knobs (number of pulses, a grid level). The GP in ``mi.optimize`` needs a flat
numeric vector; this module encodes and decodes that vector and — crucially —
generates candidates that respect the same "do not extrapolate" rule the rest
of the harness enforces: stay inside the box the observations cover, and never
invent a category that has not been tried.

Stdlib only. No numpy.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Callable


# ---------------------------------------------------------------- dimensions

@dataclass(frozen=True)
class Dim:
    """Base class. Every dimension has a ``name``."""
    name: str


@dataclass(frozen=True)
class Continuous(Dim):
    """A real-valued dimension on ``[low, high]``.

    With ``log=True`` the *value* is still in ``[low, high]`` but the encoded
    coordinate is ``log10(value)``; ``low`` and ``high`` are bounds on the
    original value, not on its log.
    """
    low: float = 0.0
    high: float = 1.0
    log: bool = False


@dataclass(frozen=True)
class Ratio(Dim):
    """A ratio between two quantities, e.g. ``c(Mo) / c(Ni)``.

    The caller may pass either a 2-tuple ``(num, den)`` (the dim divides) or a
    single number (already the ratio). The encoded coordinate is
    ``log10(clamp(ratio, low, high))``; ``low`` and ``high`` are bounds on the
    ratio itself, not on its log. Decode returns the ratio as a single float.
    """
    low: float = 1e-3
    high: float = 1e3


@dataclass(frozen=True)
class Categorical(Dim):
    """A categorical choice encoded as one-hot in declared option order."""
    options: tuple = ()


@dataclass(frozen=True)
class Integer(Dim):
    """An integer-valued dimension on ``[low, high]`` (inclusive)."""
    low: int = 0
    high: int = 1


# ---------------------------------------------------------------- constraints

Constraint = Callable[[dict], bool]


def feasible(params: dict, constraints: list[Constraint] | None) -> bool:
    """True iff every constraint accepts ``params`` (or there are none)."""
    if not constraints:
        return True
    return all(c(params) for c in constraints)


# ---------------------------------------------------------------- space

class Space:
    """A list of dimensions with encode / decode / sample / summary."""

    def __init__(self, dims: list[Dim]):
        if not dims:
            raise ValueError("Space needs at least one dimension")
        names = [d.name for d in dims]
        if len(set(names)) != len(names):
            raise ValueError(f"duplicate dimension names: {names}")
        self.dims = list(dims)

    # -- width -------------------------------------------------------------

    @property
    def width(self) -> int:
        """Encoded vector length."""
        n = 0
        for d in self.dims:
            if isinstance(d, Categorical):
                n += len(d.options)
            else:
                n += 1
        return n

    # -- encode ------------------------------------------------------------

    def encode(self, params: dict) -> list[float] | None:
        """Encode ``params`` as a flat float vector, or ``None`` on failure.

        Returns ``None`` when a required key is missing, a value is not usable
        (non-numeric where a number is needed, unknown category, ratio with a
        zero denominator, value outside the declared bounds).
        """
        out: list[float] = []
        for d in self.dims:
            if d.name not in params:
                return None
            v = params[d.name]
            try:
                out.extend(_encode_dim(d, v))
            except (TypeError, ValueError, ZeroDivisionError):
                return None
        return out

    # -- decode ------------------------------------------------------------

    def decode(self, vec: list[float]) -> dict:
        """Inverse of ``encode`` (up to float tolerance / categorical choice)."""
        if len(vec) != self.width:
            raise ValueError(f"expected vector of length {self.width}, got {len(vec)}")
        out: dict = {}
        i = 0
        for d in self.dims:
            if isinstance(d, Categorical):
                k = len(d.options)
                chunk = vec[i:i + k]
                idx = max(range(k), key=lambda j: chunk[j])
                out[d.name] = d.options[idx]
                i += k
            elif isinstance(d, Continuous):
                x = vec[i]
                if d.log:
                    x = 10.0 ** x
                x = max(d.low, min(d.high, x))
                out[d.name] = x
                i += 1
            elif isinstance(d, Ratio):
                r = 10.0 ** vec[i]
                r = max(d.low, min(d.high, r))
                out[d.name] = r
                i += 1
            elif isinstance(d, Integer):
                x = int(round(vec[i]))
                x = max(d.low, min(d.high, x))
                out[d.name] = x
                i += 1
        return out

    # -- sample ------------------------------------------------------------

    def sample(
        self,
        observed: list[dict],
        samples: int,
        rng: random.Random,
        *,
        constraints: list[Constraint] | None = None,
        use_declared_bounds: set[str] | None = None,
        max_attempts_multiplier: int = 20,
    ) -> list[dict]:
        """Generate up to ``samples`` feasible candidate parameter dicts.

        The default rule is **observed box only**: each dimension is sampled
        inside the range its encoded values take in ``observed``. A dimension
        whose name is in ``use_declared_bounds`` may use its declared bounds
        instead (opt-in, never the default — the harness invariant is that we
        do not extrapolate). Categorical dimensions only ever draw from
        categories that appear in ``observed``; we never invent a new one.

        If a constraint makes the box mostly infeasible, the call returns what
        it has after a bounded number of tries rather than looping forever.
        """
        if not observed:
            return []

        encoded_obs: list[list[float] | None] = [self.encode(p) for p in observed]
        valid = [e for e in encoded_obs if e is not None]
        if not valid:
            return []

        ranges: list[tuple[float, float]] = []
        cat_pools: list[list[str] | None] = []
        i = 0
        for d in self.dims:
            if isinstance(d, Categorical):
                k = len(d.options)
                seen: set[str] = set()
                for e in valid:
                    chunk = e[i:i + k]
                    idx = max(range(k), key=lambda j: chunk[j])
                    seen.add(d.options[idx])
                cat_pools.append(sorted(seen))
                ranges.append((0.0, 0.0))
                i += k
            else:
                lo = min(e[i] for e in valid)
                hi = max(e[i] for e in valid)
                if d.name in (use_declared_bounds or set()):
                    lo, hi = _declared_encoded_bounds(d)
                ranges.append((lo, hi))
                cat_pools.append(None)
                i += 1

        out: list[dict] = []
        seen_params: set[tuple] = set()
        max_attempts = max(samples * max_attempts_multiplier, 50)
        attempts = 0
        while len(out) < samples and attempts < max_attempts:
            attempts += 1
            params: dict = {}
            j = 0
            for d in self.dims:
                if isinstance(d, Categorical):
                    pool = cat_pools[j] or list(d.options)
                    params[d.name] = rng.choice(pool)
                    j += 1
                elif isinstance(d, Integer):
                    lo_enc, hi_enc = ranges[j]
                    lo_int = int(math.ceil(lo_enc))
                    hi_int = int(math.floor(hi_enc))
                    if hi_int < lo_int:
                        hi_int = lo_int
                    params[d.name] = rng.randint(lo_int, hi_int)
                    j += 1
                else:
                    lo_enc, hi_enc = ranges[j]
                    if hi_enc <= lo_enc:
                        x = lo_enc
                    else:
                        x = rng.uniform(lo_enc, hi_enc)
                    if isinstance(d, Continuous):
                        params[d.name] = (10.0 ** x) if d.log else x
                    elif isinstance(d, Ratio):
                        params[d.name] = 10.0 ** x
                    j += 1
            if not feasible(params, constraints):
                continue
            key = _params_key(params)
            if key in seen_params:
                continue
            seen_params.add(key)
            out.append(params)
        return out

    # -- summary -----------------------------------------------------------

    def summary(self) -> dict:
        """Human-/UI-readable description of the space."""
        items = []
        for d in self.dims:
            if isinstance(d, Continuous):
                items.append({
                    "name": d.name, "kind": "continuous",
                    "low": d.low, "high": d.high, "log": d.log,
                })
            elif isinstance(d, Ratio):
                items.append({
                    "name": d.name, "kind": "ratio",
                    "low": d.low, "high": d.high,
                })
            elif isinstance(d, Categorical):
                items.append({
                    "name": d.name, "kind": "categorical",
                    "options": list(d.options),
                })
            elif isinstance(d, Integer):
                items.append({
                    "name": d.name, "kind": "integer",
                    "low": d.low, "high": d.high,
                })
        return {"width": self.width, "dims": items}


# ---------------------------------------------------------------- internals

def _encode_dim(d: Dim, v) -> list[float]:
    """Encode one dimension's value. Raises on unusable input."""
    if isinstance(d, Continuous):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise TypeError
        x = float(v)
        if x < d.low or x > d.high:
            raise ValueError
        if x <= 0 and d.log:
            raise ValueError
        return [math.log10(x) if d.log else x]
    if isinstance(d, Ratio):
        if isinstance(v, (list, tuple)):
            if len(v) != 2:
                raise TypeError
            num, den = v
            if isinstance(num, bool) or isinstance(den, bool):
                raise TypeError
            if not isinstance(num, (int, float)) or not isinstance(den, (int, float)):
                raise TypeError
            if den == 0:
                raise ZeroDivisionError
            r = float(num) / float(den)
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            r = float(v)
        else:
            raise TypeError
        if r <= 0:
            raise ValueError
        if r < d.low or r > d.high:
            raise ValueError
        return [math.log10(r)]
    if isinstance(d, Categorical):
        if v not in d.options:
            raise ValueError
        return [1.0 if opt == v else 0.0 for opt in d.options]
    if isinstance(d, Integer):
        if isinstance(v, bool) or not isinstance(v, int):
            raise TypeError
        if v < d.low or v > d.high:
            raise ValueError
        return [float(v)]
    raise TypeError


def _declared_encoded_bounds(d: Dim) -> tuple[float, float]:
    """Encoded bounds for a dimension (used only when opted in)."""
    if isinstance(d, Continuous):
        if d.log:
            return (math.log10(d.low), math.log10(d.high))
        return (d.low, d.high)
    if isinstance(d, Ratio):
        return (math.log10(d.low), math.log10(d.high))
    if isinstance(d, Integer):
        return (float(d.low), float(d.high))
    raise TypeError


def _params_key(params: dict) -> tuple:
    """Hashable canonical form of a params dict, for de-duplication."""
    items = []
    for k in sorted(params):
        v = params[k]
        if isinstance(v, float):
            items.append((k, round(v, 12)))
        else:
            items.append((k, v))
    return tuple(items)
