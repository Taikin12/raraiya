.PHONY: test check example clean

test:
	python3 -m pytest tests -q

check: test
	python3 -m compileall -q mi

example:
	cd examples/her && PYTHONPATH=../.. python3 -m mi ingest screen \
	  && PYTHONPATH=../.. python3 -m mi verify \
	  && PYTHONPATH=../.. python3 -m mi report --metric dG_H --out /tmp/her-note.md

clean:
	rm -rf examples/her/.mi examples/her/execs examples/her/runs examples/her/data
	find . -name __pycache__ -type d -exec rm -rf {} +
