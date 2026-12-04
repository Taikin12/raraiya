"""Pluggable, project-specific knowledge.

The harness knows nothing about adsorption energies. A plugin does three things:

* ``split(exec_ctx)`` — turn one execution's native output into many records
  (one model load can produce dozens of results; see HER's screen_batch).
* ``validate(record)`` — reject values that are physically impossible or known
  to be artefacts (a collapsed slab at -8.8 eV, a NaN, a wrong unit).
* ``rank`` / ``better`` — say which direction is "good" for a metric.

Register a plugin in ``mi.toml`` with ``[project] plugin = "her"`` and place the
module anywhere importable (``MI_PLUGIN_PATH``) or in ``mi/plugins/``.
"""

from __future__ import annotations

import importlib
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from .record import Record


@dataclass
class ExecContext:
    project_root: Path
    exec_id: str
    stage: str
    params: dict
    targets: list[str]
    env: dict
    argv: list[str]
    native_paths: list[Path]
    #: the manifest's project name, which is not always the directory name
    project: str = ""

    def __post_init__(self):
        if not self.project:
            self.project = self.project_root.name

    def native(self, *patterns: str) -> list[Path]:
        out = []
        for pattern in patterns:
            out.extend(self.project_root.glob(pattern))
        seen, uniq = set(), []
        for p in out:
            if p not in seen and p.is_file():
                seen.add(p)
                uniq.append(p)
        return sorted(uniq)


class Plugin:
    """Default behaviour: one result file = one record."""

    name = "generic"

    #: which direction is better; "abs" means |x| -> 0
    better: dict[str, str] = {}

    #: materials that are literature benchmarks, not screening candidates
    references: set[str] = set()

    #: CSV column aliases this project accepts: canonical -> (spellings...).
    #: A generic harness has no business knowing what a particular instrument
    #: writes in its header row.
    aliases: dict[str, tuple[str, ...]] = {}

    #: Canonical columns that describe a sample rather than measure it. They go
    #: into the record's params, not its metrics, so the optimiser never tries
    #: to regress on a string.
    descriptive: set[str] = set()

    #: physical bounds per metric, used by ``mi curate`` as defaults.
    #: CLI ``--bounds`` overrides these.  A value outside the range is dropped
    #: from the curated output but kept in the report — same rule as always.
    bounds: dict[str, tuple[float, float]] = {}

    def split(self, ctx: ExecContext) -> list[Record]:
        return []

    def validate(self, record: Record) -> list[str]:
        """Return warnings; raise ``ValueError`` to reject the record."""
        return []

    def rank_key(self, metric: str):
        mode = self.better.get(metric, "abs")
        if mode == "max":
            return lambda r: -r.value
        if mode == "min":
            return lambda r: r.value
        return lambda r: abs(r.value)

    def better_label(self, metric: str) -> str:
        return {"abs": "絶対値が最小", "max": "最大", "min": "最小"}.get(
            self.better.get(metric, "abs"), "絶対値が最小"
        )

    # -- encoding for the optimiser -------------------------------------

    def features(self, params: dict) -> list[float] | None:
        """Encode parameters as a numeric vector for the GP.

        The default understands a single knob: a ``x`` field that is a number or
        a list of numbers. A real search space (a composition simplex, a grid,
        categorical sites) should override this together with ``candidates``.
        """
        x = params.get("x")
        if isinstance(x, bool) or x is None:
            return None
        if isinstance(x, (int, float)):
            return [float(x)]
        if isinstance(x, (list, tuple)) and x and all(isinstance(v, (int, float)) for v in x):
            return [float(v) for v in x]
        return None

    def candidates(self, rows: list[dict], samples: int, rng) -> list[dict]:
        """Return roughly ``samples`` parameter dicts to score.

        The default perturbs observed points. It is deliberately local: a GP has
        no information far from its data, so sampling a wide box would let
        expected improvement reward ignorance (large sd) instead of promise.
        """
        bases = []
        for row in rows:
            vec = self.features(row.get("params") or {})
            if vec is not None:
                bases.append(vec)
        if not bases:
            return []

        # Scale the jitter to the observed spread so it means the same thing in
        # every dimension.
        dims = len(bases[0])
        spread = []
        for d in range(dims):
            values = [b[d] for b in bases]
            spread.append(max(values) - min(values) or 1.0)

        # Hard bounds from the data. Without them the sampler drifts outward,
        # the GP's variance grows, and expected improvement rewards that
        # ignorance over any genuinely promising point. "Do not extrapolate" has
        # to be enforced, not merely intended.
        lo = [min(b[d] for b in bases) for d in range(dims)]
        hi = [max(b[d] for b in bases) for d in range(dims)]

        out: list[dict] = []
        for _ in range(samples):
            base = rng.choice(bases)
            vec = [min(max(v + rng.gauss(0, 0.12 * s), l), h)
                   for v, s, l, h in zip(base, spread, lo, hi)]
            params = {"x": vec[0]} if dims == 1 else {"x": vec}
            if any(all(abs(a - b) < 0.02 * s for a, b, s in zip(vec, b, spread)) for b in bases):
                continue
            out.append(params)
        return out

    def group_key(self, params: dict) -> str | None:
        """Which records measure the *same* condition and may be averaged.

        A project that repeats a calculation with different random seeds, or on
        the same system with different initial structures, wants those treated
        as replicates rather than as competing candidates. Return a stable key
        for such a group (``"NiFe25_111"`` for ``NiFe25s3_111``), or ``None``
        when each record stands alone.
        """
        return None

    def cross_check(self, rows_by_metric: dict[str, list[dict]]) -> list[str]:
        """Observations that need more than one metric to see.

        A single record can pass every per-record check while the set of records
        is telling you something (e.g. the best H binder is the worst OH binder,
        which is exactly the alkaline-HER tension). Return human-readable notes.
        """
        return []

    def run_spec(self, params: dict) -> dict | None:
        """Map a proposal's parameters onto a stage run.

        Return {"stage": name, "params": {...}} or None. None is the default and
        means this project cannot turn a proposal into a run automatically; the UI
        then offers no run button.
        """
        return None


# Keyed by (name, resolved source) so setting MI_PLUGIN_PATH can shadow a
# bundled plugin without a stale entry winning. Tests and long-lived servers
# both depend on this.
_CACHE: dict[tuple[str, str], Plugin] = {}


def load(name: str) -> Plugin:
    """Resolve a plugin by name.

    External plugin directories win over the bundled ones so a project can
    shadow ``her`` without forking the harness. Bundled plugins are imported as
    ``mi.plugins.<name>`` so their relative imports work.
    """
    for base in _external_paths():
        candidate = base / f"{name}.py"
        if candidate.is_file():
            key = (name, str(candidate.resolve()))
            if key in _CACHE:
                return _CACHE[key]
            spec = importlib.util.spec_from_file_location(f"mi_plugin_{name}", candidate)
            if spec and spec.loader:
                module = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = module
                spec.loader.exec_module(module)
                _CACHE[key] = _instantiate(module)
                return _CACHE[key]
    key = (name, "bundled")
    if key in _CACHE:
        return _CACHE[key]
    try:
        module = importlib.import_module(f"mi.plugins.{name}")
    except ImportError:
        module = importlib.import_module("mi.plugins.generic")
    _CACHE[key] = _instantiate(module)
    return _CACHE[key]


def _instantiate(module) -> Plugin:
    candidates = [
        getattr(module, "PLUGIN", None),
        getattr(module, "Plugin", None),
    ]
    for c in candidates:
        if isinstance(c, Plugin):
            return c
        if isinstance(c, type) and issubclass(c, Plugin):
            return c()
    return Plugin()


def _external_paths() -> list[Path]:
    """Where to look for project-supplied plugins (not the bundled ones)."""
    paths = []
    for entry in os.getenv("MI_PLUGIN_PATH", "").split(os.pathsep):
        if entry:
            paths.append(Path(entry).expanduser())
    root = os.getenv("MI_PROJECT")
    if root:
        paths.append(Path(root) / "plugins")
    if Path.cwd().is_dir():
        paths.append(Path.cwd() / "plugins")
    return paths


# ---------------------------------------------------------------- mixed-space plugin

class SpacePlugin(Plugin):
    """A plugin whose search space is a ``mi.mixed.Space``.

    Subclasses set ``space`` (and optionally ``constraints``) as class
    attributes; ``features`` and ``candidates`` delegate to the space. The
    import of ``mi.mixed`` is deferred to method bodies so this module stays
    importable even if ``mixed`` is not yet on the path during early bootstrap.
    """

    space = None  # type: ignore[assignment]
    constraints: list = []

    def features(self, params: dict) -> list[float] | None:
        if self.space is None:
            return super().features(params)
        return self.space.encode(params)

    def candidates(self, rows: list[dict], samples: int, rng) -> list[dict]:
        if self.space is None:
            return super().candidates(rows, samples, rng)
        observed = [r.get("params") or {} for r in rows]
        return self.space.sample(
            observed, samples, rng, constraints=list(self.constraints),
        )
