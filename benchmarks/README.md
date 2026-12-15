# Synthetic attention and change benchmark

Run with Python 3.11 or later from a checkout or an installed source tree.

```sh
python -B benchmarks/attention_change.py
```

The benchmark generates its own Markdown and emits a JSON report. It uses the standard library and the bundled Senses text reader. It needs no document files, external tools, models, network access, or GPU. The product checks use automatically removed temporary directories.

## Attention prototype

The task is to return the exact flow reading and one-based line of the `Pump` section. The four positive cases place a competing reading in another section. Two cases have no target. Expected values and line numbers are fixed by the generator before measurement.

| Method | Data given to the deterministic matcher |
| --- | --- |
| A | All Markdown bytes |
| B | Every fixed 256-character chunk that contains the reading label |
| C | A heading map, the selected section, and the exact located record |

The report distinguishes exact targets, correct absences, and false matches. Context is counted as UTF-8 bytes. C includes its JSON heading map and located record. The separate product result counts the actual compact JSON observation arrays returned by `discover`, `inspect`, and revision-bound `extract`. Prototype context and API context therefore contain different overhead.

## Change prototype

All methods receive the same previous and current synthetic Markdown. The selected fields are the flow readings in `Pump` and `Intake`. The five cases cover unchanged bytes, an edited reading, an unrelated edit, a moved line, and a return to the previous value.

| Method | When selected readings are checked again |
| --- | --- |
| A | Every time |
| B | After a whole-document SHA-256 change |
| C | After a section SHA-256 change, including the section's starting line |

All three methods read all current bytes. The report counts exact change cases and readings rechecked. The separate product check calls `extract` and `compare` for a changed reading, an unchanged reading under a different revision, and an already seen event. The public API re-extracts the authorized selection. The prototype hashing strategies do not run inside it.

Timings are the median of five local runs per case suite. Product timing includes creating the temporary fixtures. Compare prototype timings only within this fixture and runtime. The benchmark does not measure model tokens or unattended monitoring.
