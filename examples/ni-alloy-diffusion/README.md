# Ni-alloy diffusion example

A self-contained scaffold for a Ni–M hydrogen study: surface adsorption,
octahedral insertion, oct–oct migration, and through-thickness permeation.

The physics question is whether a Ni–M plating can reduce hydrogen permeation.
The answer is not `dG_H` alone. Permeability is `P = D * S`, and a coating also
changes `D` through traps (`D_eff`). A near-zero `dG_H` is a HER descriptor, not
a barrier descriptor.

Every JSON under `native/` is **synthetic** (`"synthetic": true`). The numbers
are hand-made to exercise the harness, not calculated values. Replace them with
real output before drawing any conclusion.

## Layout

```
mi.toml                 stages and the gpu-box target
plugins/ni_alloy.py     split / validate / rank / cross-check
native/adsorb/*.json    H adsorption on Ni–M(111)
native/insert/*.json    bulk octahedral H solution energy
native/migrate/*.json   oct–oct NEB barrier
native/permeate/*.json  D, S, P, RF, traps
```

## Stages

| stage | purpose | deps | notes |
| --- | --- | --- | --- |
| `substitute` | build Ni–M random/SQS bulk and (111) slabs | — | 5/10/20 at%, 3 seeds |
| `adsorb` | H adsorption on (111) | `substitute` | `dG_H`, `dE_H`, site distribution |
| `insert` | bulk octahedral H solution energy | `substitute` | `E_sol`, `E_seg`, `E_mix` |
| `migrate` | NEB oct–oct barrier | `insert` | `E_mig`, 7 images, GPU |
| `permeate` | D, S, P, RF at 300 K, 20 µm | `insert`, `migrate` | `P = D * S` |
| `dft` | validation of top candidates | `adsorb`, `insert`, `migrate` | `heavy`, approval-gated, ssh `gpu-box` |

## Metrics and "better" direction

| metric | meaning | better |
| --- | --- | --- |
| `dG_H` | H adsorption free energy | `abs` |
| `dE_H` | H adsorption energy | `abs` |
| `E_sol` | 1/2 H2(g) → H_oct solution energy | `max` |
| `E_mig` | oct–oct migration barrier | `max` |
| `E_abs` | surface → subsurface absorption | `max` |
| `D_rel` | diffusivity relative to pure Ni | `min` |
| `S_rel` | solubility relative to pure Ni | `min` |
| `P_rel` | permeability relative to pure Ni | `min` |
| `RF` | reduction factor `P_Ni / P_alloy` | `max` |
| `D_eff_rel` | trap-limited effective diffusivity | `min` |
| `E_seg` | segregation energy | `max` |
| `E_mix` | mixing energy | `min` |
| `trap_E_b` | reversible trap binding energy | `max` |

## Run the fixture

```bash
cd examples/ni-alloy-diffusion
export PYTHONPATH=../..
for s in adsorb insert migrate permeate; do python3 -m mi ingest "$s"; done
python3 -m mi verify
python3 -m mi collect
python3 -m mi records --metric RF
python3 -m mi report --metric RF --out note.md
```

`mi plan dft` shows what would run, but `dft` is `heavy` and needs explicit
approval before `mi run`. `mi run` requires the compute scripts referenced by
the stages (`scripts/build_alloys.py`, `scripts/adsorb_h.py`,
`scripts/insert_h.py`, `scripts/neb_h.py`, `scripts/permeate.py`,
`scripts/run_dft.sh`); they are not included here. The example is exercised
through `mi ingest`, not `mi run`.

See [docs/ni-alloy-diffusion.ja.md](../../docs/ni-alloy-diffusion.ja.md) for the
scientific design note.
