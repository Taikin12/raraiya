"""The default plugin: one native result file becomes one record.

Useful for a first project before you need custom parsing. It looks for JSON
files listed in the stage's ``outputs`` and turns every numeric top-level field
(or every numeric field of a ``metrics`` object) into a metric.
"""

from __future__ import annotations

import json

from ..plugin import ExecContext, Plugin
from .. import artifacts as artifacts_mod
from ..record import Metric, Record


class GenericPlugin(Plugin):
    name = "generic"

    def split(self, ctx: ExecContext) -> list[Record]:
        records = []
        patterns = ctx.params.get("outputs") or ["**/*.json"]
        for path in ctx.native(*patterns):
            try:
                data = json.loads(path.read_text())
            except (OSError, json.JSONDecodeError):
                continue
            metrics = self._metrics(data)
            if not metrics:
                continue
            artifact = artifacts_mod.describe(path, ctx.project_root)
            records.append(
                Record(
                    project=ctx.project,
                    record=f"{ctx.stage}/{path.stem}",
                    stage=ctx.stage,
                    # Relative, not absolute: the record must survive a move.
                    params={"source": artifact["path"] if artifact else path.name},
                    metrics=metrics,
                    artifacts=[artifact] if artifact else [],
                    env=dict(ctx.env),
                    exec_id=ctx.exec_id,
                )
            )
        return records

    def _metrics(self, data: dict) -> list[Metric]:
        out = []
        source = data.get("metrics") if isinstance(data.get("metrics"), dict) else data
        for key, value in source.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                continue
            out.append(Metric(name=str(key), value=float(value), unit=""))
        return out


PLUGIN = GenericPlugin()
