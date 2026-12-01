#!/usr/bin/env python3
"""Placeholder stage. Replace with the real computation.

Whatever it does, write small JSON results: the harness turns them into records
(one file per result for the generic plugin; many-to-one via a custom plugin).
"""
import json
import pathlib

out = pathlib.Path("out")
out.mkdir(exist_ok=True)
(out / "example.json").write_text(json.dumps({"example_metric": 1.0}, indent=2) + "\n")
print("wrote out/example.json")
