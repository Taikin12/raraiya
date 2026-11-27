# permeation

A mi-harness project. Start by reading `mi.toml`, then:

```bash
mi status
mi plan run
mi run run            # replace scripts/run.py first
mi ingest run         # or import existing output without running
mi records
mi report --out note.md
```

Edit `plugins/permeation.py` to control how native output becomes records and what
counts as a plausible value, then set `plugin = "permeation"` in `mi.toml`.
