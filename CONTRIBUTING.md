# Contributing

Use Python 3.11 or later. Add a synthetic fixture and show the failing test before changing the implementation. Keep provider-specific dependencies optional and document any required executable or language data. Tests that need separately installed resources should skip explicitly when those resources are unavailable.

```sh
python -m unittest discover -s tests -v
python -m examples.quickstart
```

Use temporary directories for generated fixtures and install checks. The project uses `uv_build`. With a matching version of `uv`, build both artifacts offline with `uv --offline --no-config build`. Test the wheel from outside the checkout in a new virtual environment. Run `python tools/check_public.py DIRECTORY` on the extracted source archive. The same tool checks staged files when the selected directory has a Git index.

Keep benchmarks reproducible with documented versions, input limits, and the differences in scope among methods. Report missing resources and unsupported cases alongside successful observations.
