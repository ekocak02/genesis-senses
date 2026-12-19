"""Inspect a synthetic Glassbox offer across document, media and web sources."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from genesis_senses import run

from .glassbox_assets import HTML, HTML_REVISED
from .glassbox_bridge import Cortex, experiment
from .glassbox_compare import compare
from .glassbox_html import render, snapshot_url


CASES = (
    ("Workbook price", "sales.xlsx", "workbook", {"sheet": "Sales", "cell": "E42"}, {}),
    ("Workbook quantity", "sales.xlsx", "workbook", {"sheet": "Sales", "cell": "D42"}, {}),
    ("PDF offer", "offer.pdf", "offer", {"page": 1}, {"ocr": "auto"}),
    ("Meeting quantity", "meeting.mp3", "meeting", {"kind": "transcript"}, {"language": "tr"}),
    ("Video capacity", "demo.mp4", "video", {"kind": "ocr"}, {"strategy": "C"}),
    ("Pack label", "packaging.jpg", "packaging", {}, {"ocr": "always"}),
    ("Campaign delivery", "campaign.pptx", "campaign", {"slide": 1, "shape": 1}, {}),
    ("Web price", "prices.html", "glassbox-price-web", {"id": "web-price"}, {"render": "static"}),
)
_FILES = {item[1] for item in CASES}
_HEADERS = {"Workbook price": "E41", "Workbook quantity": "D41"}


class Price:
    def __init__(self, root, name, settings, *, core=False):
        self.path = root / name
        self.root = root
        self.settings = settings
        selector, options = ({"line": 1}, {}) if core else CASES[-1][-2:]
        self.request = {"source": {"id": "glassbox-price-web", "path": name}, "selector": selector,
                        "options": options}
        self.generation = 1

    def read(self, command="extract", *, authorized=True, **more):
        workspace = self.root if authorized else None
        return run(command, self.request | more, root=workspace, settings=self.settings, agent="glassbox")

    def write(self, content):
        self.path.write_bytes(content)
        self.generation += 1

    def authority(self):
        info = self.path.stat()
        physical = f"{self.path.resolve()}|{info.st_dev}|{info.st_ino}"
        return {"policy": "glassbox-shared-v1", "source_binding": sha256(physical.encode()).hexdigest(),
                "generation": self.generation}


def _dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")


def _snapshot(root, destination):
    destination.mkdir(parents=True)
    for name in sorted(_FILES):
        original = root / name
        if original.is_symlink():
            raise ValueError("Fixture links are not allowed")
        if original.is_file():
            copyfile(original, destination / name)


def collect(root, settings):
    result, maps = {}, {}
    for label, name, source_id, selector, options in CASES:
        base = {"source": {"id": source_id, "path": name}, "options": options, "budget": 16384}
        if name not in maps:
            maps[name] = run("discover", base, root=root, settings=settings, agent="glassbox")
        inspect = {"kind": "tracks"} if name in ("meeting.mp3", "demo.mp4") else selector
        result[label] = {
            "path": f"sources/before/{name}",
            "request": base | {"selector": selector},
            "discover": maps[name],
            "inspect": run("inspect", base | {"selector": inspect}, root=root, settings=settings, agent="glassbox"),
            "extract": run("extract", base | {"selector": selector}, root=root, settings=settings, agent="glassbox"),
        }
        if label in _HEADERS:
            header = {"sheet": selector["sheet"], "cell": _HEADERS[label]}
            result[label]["header"] = run("extract", base | {"selector": header}, root=root, settings=settings,
                                          agent="glassbox")
    return result


def _display(row):
    return json.dumps(row["value"], ensure_ascii=False, separators=(",", ":"))


def _link(path, row):
    native = json.dumps(row["location"], ensure_ascii=False, separators=(",", ":"))
    return f"[{Path(path).name}]({snapshot_url(path, row)}) at {native}"


def _reading(entry, source, unit):
    label = source["case"]
    matches = source["readings"]
    tentative = source["tentative"]
    if not matches and not tentative:
        return f"{label} has no labeled reading"
    rows = {row["id"]: row for row in entry["extract"]["observations"]}
    citations = []
    for match in [*matches, *tentative]:
        row = rows[match["observation"]]
        if row["method"].startswith(("video-ocr", "faster-whisper", "tesseract")):
            qualifier = " (recognition estimate)"
        else:
            qualifier = " (qualified reading)" if row["uncertainty"] is not None else ""
        if match in tentative:
            qualifier = " (unverified recognition candidate)"
        citations.append(f"{match['value']} {unit}{qualifier}, {_link(entry['path'], row)}")
    return f"{label} " + ", ".join(citations)


def _status(result):
    return str(len(result["observations"])) if result.get("ok") else result["error"]["code"]


def _report(data):
    cases = data["cases"]
    items = ["# Glassbox evidence review", "",
             "Each observation links to a source snapshot and its native location. "
             "The evidence ledger stores complete revision digests, method versions, limitations and uncertainty.",
             "", "[Evidence ledger](evidence.json)", "",
             "| Source | Discover | Inspect | Extract |",
             "| --- | --- | --- | --- |"]
    for label, entry in cases.items():
        items.append(f"| {label} | {_status(entry['discover'])} | {_status(entry['inspect'])} | {_status(entry['extract'])} |")
    items.extend(["", "## Interpretation", ""])
    for group in data["comparisons"]:
        review = " · possible conflict for review" if group["review"] else ""
        items.append(f"- **{group['metric']} · {group['status']}{review}.** " + ". ".join(
            _reading(cases[source["case"]], source, group["unit"]) for source in group["sources"]) + ".")
    items.extend(["", "## Source change", ""])
    before, after = data["prices"]["before"], data["prices"]["after"]
    for label, result in (("Before", before), ("After", after)):
        if result.get("ok") and result["observations"]:
            row = result["observations"][0]
            path = f"sources/{label.lower()}/prices.html"
            items.append(f"- {label} {_display(row)}, {_link(path, row)}.")
        else:
            items.append(f"- {label} unavailable.")
    changes = data["prices"]["change"]
    items.append(f"- Senses compare reported {_status(changes)} change observation(s).")
    if changes.get("ok"):
        for row in changes["observations"]:
            value = row["value"]
            items.append(f"- {value['status']} tracks {', '.join(value['dependencies']) or 'no dependencies'}.")
    cortex = data.get("approval")
    if cortex is not None:
        items.extend(["", "## Cortex and host approval", "",
                      "The previously recorded pilot decision still applies and is flagged for review. "
                      "The attached price observations use separate native revisions.", "",
                      f"- The approval experiment used Cortex {cortex['cortex']}.",
                      "- Earlier approval links to [the original price](sources/before/prices.html#web-price).",
                      "- Superseding approval links to [the revised price](sources/after/prices.html#web-price).",
                      f"- Cortex reported {', '.join(cortex['decision']['alerts'])}.",
                      f"- The approval experiment passed {sum(cortex['checks'].values())} controls."])
    return "\n".join(items) + "\n"


def analyze(fixtures, output, *, settings, cortex=None, turkish=False):
    source_dir = output / "sources"
    _snapshot(fixtures, source_dir / "before")
    baseline_path = source_dir / "before/prices.html"
    original = baseline_path.read_bytes()
    if original != HTML.encode("utf-8"):
        raise ValueError("Use the generated Glassbox price fixture")
    revised = HTML_REVISED.encode("utf-8")
    (source_dir / "after").mkdir()
    data = {"cases": collect(source_dir / "before", settings)}
    data["comparisons"] = compare(data["cases"])
    with TemporaryDirectory(prefix="glassbox-active-") as scratch:
        root = Path(scratch)
        (root / "prices.html").write_bytes(original)
        (root / "copy.html").write_bytes(original)
        price, copy_price = Price(root, "prices.html", settings), Price(root, "copy.html", settings)
        before = price.read()
        if cortex is None:
            price.write(revised)
        else:
            data["approval"] = experiment(cortex, price, copy_price, revised)
        after = price.read()
        dependencies = {row["id"]: ["launch-decision"] for row in before.get("observations", [])}
        data["prices"] = {"before": before, "after": after,
                          "change": price.read("compare", previous=before, dependencies=dependencies)}
        if after.get("ok") and before.get("ok"):
            data["prices"]["current_revision_replay"] = price.read(revision=after["source"]["revision"])
            data["prices"]["old_revision_replay"] = price.read(revision=before["source"]["revision"])
        copyfile(price.path, source_dir / "after/prices.html")
    _dump(output / "evidence.json", data)
    (output / "report.md").write_text(_report(data), encoding="utf-8")
    (output / "report.html").write_text(render(data), encoding="utf-8")
    if turkish:
        report = render(data, lang="tr")
        (output / "rapor-tr.html").write_text(report, encoding="utf-8")


def core(output, cortex):
    with TemporaryDirectory(prefix="glassbox-core-") as scratch:
        root = Path(scratch)
        for name in ("price.txt", "copy.txt"):
            (root / name).write_text("Glassbox price: USD 20\n", encoding="utf-8")
        price, copy_price = Price(root, "price.txt", {}, core=True), Price(root, "copy.txt", {}, core=True)
        data = experiment(cortex, price, copy_price, b"Glassbox price: USD 18\n")
    _dump(output / "core-approval.json", data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", type=Path, help="generated Glassbox fixture directory")
    parser.add_argument("--output", type=Path, required=True, help="new directory for snapshots and report")
    parser.add_argument("--settings", type=Path, help="trusted optional Senses backend settings JSON")
    parser.add_argument("--cortex", type=Path, help="installed Cortex 0.1.0, 0.2.0 or 0.3.0 executable")
    parser.add_argument("--simulate-approval", action="store_true", help="exercise approvals in synthetic memory")
    parser.add_argument("--core-only", action="store_true", help="run the plain-text acquisition and approval proof")
    parser.add_argument("--turkish", action="store_true", help="also write a Turkish local HTML report")
    args = parser.parse_args()
    if args.simulate_approval != bool(args.cortex) or (args.core_only and not args.cortex):
        parser.error("Pass --cortex and --simulate-approval together")
    if not args.core_only and not args.fixtures:
        parser.error("Pass --fixtures or use --core-only")
    settings = json.loads(args.settings.read_text(encoding="utf-8")) if args.settings else {}
    executable = Cortex(args.cortex) if args.cortex else None
    args.output.mkdir(parents=True, exist_ok=False)
    if args.core_only:
        core(args.output, executable)
    else:
        analyze(args.fixtures, args.output, settings=settings, cortex=executable, turkish=args.turkish)


if __name__ == "__main__":
    main()
