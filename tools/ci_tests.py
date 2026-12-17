"""Run the checkout suite and make missing profile dependencies visible in CI."""

import argparse
from collections import Counter
import os
import unittest


OPTIONAL = {
    "optional PDFium and Pillow unavailable": {"core"},
    "optional Pillow unavailable": {"core"},
    "PyAV is optional": {"core", "documents"},
    "PyAV and NumPy are optional": {"core", "documents"},
    "Media dependencies are optional": {"core", "documents"},
    "requires an explicitly selected local Chromium executable": {"core", "documents", "all"},
}


def required_skips(profile, skips):
    # New skip reasons require an explicit decision about the supported profiles.
    return [(case, reason) for case, reason in skips if profile not in OPTIONAL.get(reason, ())]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("profile", choices=("core", "documents", "all"))
    profile = parser.parse_args().profile
    result = unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.discover("tests"))
    missing = required_skips(profile, result.skipped)
    passed = result.testsRun > 0 and result.wasSuccessful() and not missing
    lines = [f"### Senses ({profile}) — {'passed' if passed else 'failed'}",
             f"Ran {result.testsRun} cases including {len(result.skipped)} skips ({len(missing)} required).",
             "", "| Skipped checks | Count | Required |", "| --- | ---: | --- |"]
    for reason, count in Counter(reason for _, reason in result.skipped).items():
        required = "No" if profile in OPTIONAL.get(reason, ()) else "Yes"
        lines.append(f"| {reason} | {count} | {required} |")
    lines.extend(["", "No claim of field accuracy, live OCR, ASR weights or browser support."])
    summary = "\n".join(lines)
    print(summary)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as file:
            print(summary, file=file)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
