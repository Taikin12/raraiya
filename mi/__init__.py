"""mi — a small, opinionated harness for computational research.

The harness does three things and refuses to do a fourth:

  1. resolves a project's declared stages from ``mi.toml``
  2. runs them (locally or over ssh) with provenance, idempotently
  3. collects each result into a ``mi.result/1`` record

It deliberately does **not** contain any scientific logic. Project-specific
knowledge lives in ``plugins/<project>.py`` (how to split native output into
records and what counts as plausible) and in the project's ``mi.toml``.
"""

__version__ = "0.1.0"
SCHEMA_RESULT = "mi.result/1"
SCHEMA_MANIFEST = "mi.manifest/1"
