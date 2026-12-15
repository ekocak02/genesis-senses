"""Compare deterministic attention and change prototypes and run the public API."""

from hashlib import sha256
import json
from pathlib import Path
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns


if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from genesis_senses import run


LABEL = "Flow = "
CHUNK = 256
TRACKED = ("Pump", "Intake")
BUDGET = 65536


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def attention_cases():
    scenarios = []
    for index, (reading, extra) in enumerate((("12 L/min", 0), ("4.5 L/min", 1), ("2 µL/s", 8), ("8 L/min", 12))):
        prefix = ["# Inventory", "Flow = 90 L/min", *["Irrelevant catalog text. " * 4] * (18 + index)]
        lines = [*prefix, "# Pump", *["Calibration notes. " * 5] * extra, LABEL + reading, "# Intake", "Flow = 55 L/min"]
        scenarios.append(("\n".join(lines) + "\n", (len(prefix) + extra + 2, LABEL + reading)))
    return scenarios + [("# Pump\nPending reading.\n", None), ("# Intake\nFlow = 55 L/min\n", None)]


def sections(document):
    output = {}
    title = None
    for number, line in enumerate(document.splitlines(), start=1):
        if line.startswith("# "):
            title = line[2:]
            output[title] = (number, [])
        elif title is not None:
            output[title][1].append(line)
    return output


def reading(section, offset=0):
    if section is None:
        return None
    first, lines = section
    return next(((first + index + offset, line) for index, line in enumerate(lines, start=1)
                 if line.startswith(LABEL)), None)


def attention(method, document):
    if method == "A":
        return reading(sections(document).get("Pump")), len(document.encode("utf-8"))
    if method == "B":
        passed, result = 0, None
        for offset in range(0, len(document), CHUNK):
            window = document[offset:offset + CHUNK]
            if LABEL in window:
                passed += len(window.encode("utf-8"))
                local = reading(sections(window).get("Pump"), document.count("\n", 0, offset))
                if result is None:
                    result = local
        return result, passed
    index = sections(document)
    map_bytes = len(encoded({title: line for title, (line, _) in index.items()}))
    selected = index.get("Pump")
    result = reading(selected)
    section_bytes = len(encoded(selected)) if selected is not None else 0
    return result, map_bytes + section_bytes + (len(encoded(result)) if result else 0)


def attention_report(read):
    correct = absent = incorrect = passed = 0
    for document, expected in attention_cases():
        actual, cost = read(document)
        correct += expected is not None and actual == expected
        absent += expected is None and actual is None
        incorrect += actual is not None and actual != expected
        passed += cost
    return dict(exact_targets=correct, correct_absences=absent, false_matches=incorrect, context_utf8=passed)


def change_report(method):
    initial = "# Pump\nFlow = 12 L/min\n# Intake\nFlow = 55 L/min\n# Notes\nOld.\n"
    revised = initial.replace("12 L/min", "4 L/min")
    cases = ((initial, initial, ()), (initial, revised, ("Pump",)),
             (initial, initial.replace("Old.", "New."), ()),
             (initial, "\n" + initial, TRACKED), (revised, initial, ("Pump",)))
    exact = checked = scanned = 0
    for previous, current, expected in cases:
        before, after = sections(previous), sections(current)
        old_bytes, new_bytes = previous.encode("utf-8"), current.encode("utf-8")
        scanned += len(new_bytes)
        if method == "A":
            selected = TRACKED
        elif method == "B":
            selected = TRACKED if sha256(old_bytes).digest() != sha256(new_bytes).digest() else ()
        else:
            selected = tuple(key for key in TRACKED if sha256(encoded(before[key])).digest() != sha256(encoded(after[key])).digest())
        changed = tuple(key for key in selected if reading(before[key]) != reading(after[key]))
        exact += changed == expected
        checked += len(selected)
    return dict(exact_change_cases=exact, readings_rechecked=checked, current_source_bytes=scanned)


def product_attention():
    with TemporaryDirectory() as directory:
        path = Path(directory, "sample.md")
        request = {"source": {"id": "sample", "path": path.name}, "budget": BUDGET}

        def read(document):
            path.write_text(document, encoding="utf-8")
            discovered = run("discover", request, root=directory)
            assert discovered["ok"] and not discovered["truncated"]
            passed = len(encoded(discovered["observations"]))
            if "Pump" not in {heading["text"] for heading in discovered["observations"][0]["value"]["headings"]}:
                return None, passed
            pinned = request | {"revision": discovered["source"]["revision"]}
            inspected = run("inspect", pinned | {"selector": {"heading": "Pump"}}, root=directory)
            assert inspected["ok"] and not inspected["truncated"]
            passed += len(encoded(inspected["observations"]))
            selected = next((item for item in inspected["observations"] if item["value"].startswith(LABEL)), None)
            if selected is None:
                return None, passed
            extracted = run("extract", pinned | {"selector": selected["location"]}, root=directory)
            assert extracted["ok"] and not extracted["truncated"]
            item, = extracted["observations"]
            return (item["location"]["line"], item["value"]), passed + len(encoded(extracted["observations"]))

        return attention_report(read)


def product_change():
    with TemporaryDirectory() as directory:
        path = Path(directory, "sample.txt")
        original = "Flow = 12 L/min\nKeep previous calibration.\n"
        path.write_text(original, encoding="utf-8")
        request = {"source": {"id": "sample", "path": path.name}, "selector": {"line": 1}}
        baseline = run("extract", request, root=directory)
        assert baseline["ok"] and not baseline["truncated"]
        prior, = baseline["observations"]
        request |= {"previous": baseline, "dependencies": {prior["id"]: ["flow-decision"]}}
        path.write_text(original.replace("12", "4"), encoding="utf-8")
        changed = run("compare", request, root=directory)
        assert changed["ok"]
        event, = changed["observations"]
        value = event["value"]
        correct = (event["location"] == {"line": 1} and value["status"] == "modified"
                   and value["before"] == "Flow = 12 L/min" and value["after"] == "Flow = 4 L/min"
                   and value["dependencies"] == ["flow-decision"])
        replay = run("compare", request | {"seen": [value["event_id"]]}, root=directory)
        path.write_text(original.replace("previous", "standard"), encoding="utf-8")
        revision = run("compare", request, root=directory)
        assert replay["ok"] and revision["ok"]
        item, = revision["observations"]
        return {"selected_change_correct": correct, "repeat_omitted": not replay["observations"],
                "outside_selection_revision_only": item["value"]["status"] == "revision_changed"}


def measure(function):
    durations, results = [], []
    for _ in range(5):
        start = perf_counter_ns()
        results.append(function())
        durations.append((perf_counter_ns() - start) / 1_000_000)
    assert all(row == results[0] for row in results)
    return results[0] | {"median_ms": round(median(durations), 3)}


def main():
    attention_prototype = {method: measure(lambda: attention_report(lambda text: attention(method, text))) for method in "ABC"}
    change_prototype = {method: measure(lambda: change_report(method)) for method in "ABC"}
    product = {"attention": measure(product_attention), "change": measure(product_change)}
    assert all(attention_prototype[method]["exact_targets"] == 4 for method in "AC")
    assert all(row["exact_change_cases"] == 5 for row in change_prototype.values())
    assert product["attention"]["exact_targets"] == 4 and product["attention"]["correct_absences"] == 2
    assert all(value for key, value in product["change"].items() if key != "median_ms")
    print(json.dumps({"prototype": {"attention": attention_prototype, "change": change_prototype},
                      "product": product}, indent=2))


if __name__ == "__main__":
    main()
