"""Parsing and validation for permeation.

Two hooks matter:

* ``split`` turns one execution's native output into records.
* ``validate`` rejects values that are physically impossible, with a reason.

Until you write them, ``mi ingest run`` imports JSON files one-to-one via the
generic plugin, which is enough to try the rest of the harness.
"""

from mi.plugin import ExecContext, Plugin
from mi.record import Metric, Record


class PermeationPlugin(Plugin):
    name = "permeation"

    #: which direction is best for each metric: "abs" (|x| -> 0), "min", "max"
    better = {}

    def split(self, ctx: ExecContext) -> list[Record]:
        return []

    def validate(self, record: Record) -> list[str]:
        return []


PLUGIN = PermeationPlugin()
