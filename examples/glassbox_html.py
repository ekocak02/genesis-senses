"""Render the synthetic Glassbox ledger as a local, script-free HTML report."""

from html import escape
import json
from pathlib import PurePosixPath
import re
from urllib.parse import quote


_SNAPSHOT = re.compile(r"sources/(?:before|after)/[a-z0-9-]+\.(?:xlsx|pdf|mp3|mp4|jpg|pptx|html)")
_POLICY = "default-src 'none'; style-src 'unsafe-inline'; media-src 'self' file:; base-uri 'none'; object-src 'none'"
_STYLE = """
body{max-width:72rem;margin:auto;padding:2rem 1.25rem;font:1rem/1.55 system-ui,sans-serif;
color:#141d25;background:#fafcfd}h1,h2,h3{line-height:1.2}h2{margin-top:2.25rem}
a{color:#15538b}a:focus-visible,summary:focus-visible{outline:3px solid #15538b;outline-offset:4px}
nav a{display:inline-block;margin:0 .6rem .45rem 0}
article,details,.card{padding:.85rem 1rem;margin:.75rem 0;border:1px solid #d2dee5;border-radius:.5rem;background:white}
details{padding:.6rem .85rem}summary{cursor:pointer;font-weight:600}article{scroll-margin-top:1rem}
article:target{outline:3px solid #356f9e}code{font-size:.9em;overflow-wrap:anywhere}
dl{margin:.75rem 0}dt{font-weight:600}dd{margin:0 0 .5rem}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(15rem,1fr));gap:.75rem}.grid .card{margin:0}
audio,video{width:min(100%,42rem);display:block;margin:1rem 0}
"""
_TEXT = {
    "en": {
        "title": "Glassbox evidence review", "questions": "Interpretation",
        "native": "Native observations", "change": "Source change", "ledger": "Evidence ledger",
        "intro": "Compare the readings, then open the source and its native position. Recognition scores and "
                 "timestamps describe the reader's output and its limits.",
        "summary": "These mismatches suggest what to review. The source snapshots retain their original claims.",
        "missing": "No labeled reading", "no_data": "No extractable observation",
        "location": "Native location", "method": "Method and version", "revision": "Source SHA-256",
        "observed": "Observed", "limits": "Limitations", "uncertainty": "Uncertainty",
        "estimate": "Recognition or transcription estimate", "candidate": "Unverified recognition candidate",
        "before": "Before", "after": "After",
        "old": "Old revision at live path", "current": "Current revision replay",
        "decision": "Cortex keeps the pilot decision and flags it for review.",
        "comparison": "Change and dependent record", "inspection": "Inspection details",
        "possible_conflict": "Possible conflict for review",
        "counts": "Discover / inspect / extract", "context": "The JSON ledger includes all reader outputs.",
    },
    "tr": {
        "title": "Glassbox kanıt incelemesi", "questions": "Yorum",
        "native": "Kaynağa bağlı gözlemler", "change": "Kaynak değişimi", "ledger": "Kanıt defteri",
        "intro": "Okumaları karşılaştırın ve kaynak bağlantısından özgün konumu açın. Tanıma puanları ile "
                 "zaman kodları, kullanılan okuyucunun çıktısını ve sınırlarını gösterir.",
        "summary": "Uyuşmazlıklar yeniden incelenecek noktaları gösterir. Kaynak kopyaları özgün ifadeleri korur.",
        "missing": "Etiketli okuma bulunamadı", "no_data": "Çıkarılabilir gözlem yok",
        "location": "Özgün konum", "method": "Yöntem ve sürüm", "revision": "Kaynak SHA-256",
        "observed": "Gözlem zamanı", "limits": "Sınırlar", "uncertainty": "Belirsizlik",
        "estimate": "Tanıma veya döküm tahmini", "candidate": "Doğrulanmamış tanıma adayı",
        "before": "Önce", "after": "Sonra",
        "old": "Canlı yolda eski sürüm", "current": "Güncel sürümü yeniden okuma",
        "decision": "Cortex pilot kararını korudu ve incelemeye işaretledi.",
        "comparison": "Değişim ve bağlı kayıt", "inspection": "Ayrıntılı inceleme",
        "possible_conflict": "İncelemeye değer olası uyuşmazlık",
        "counts": "Keşif / inceleme / çıkarım", "context": "JSON kanıt defteri tüm okuyucu çıktılarını içerir.",
    },
}
_TR_TOPICS = {"Price in USD": "Fiyat (USD)", "Quantity": "Sipariş miktarı",
              "Capacity in mL": "Kapasite (mL)", "Delivery": "Teslim süresi"}
_TR_LABELS = {
    "Workbook price": "Çalışma kitabı fiyatı", "Workbook quantity": "Çalışma kitabı miktarı",
    "PDF offer": "PDF teklif", "Meeting quantity": "Toplantı kaydı", "Video capacity": "Video kapasitesi",
    "Pack label": "Ambalaj etiketi", "Campaign delivery": "Sunumdaki teslim süresi", "Web price": "Web fiyatı",
}
_TR_STATUS = {"conflict": "çelişki", "agreement": "uyum", "insufficient": "yetersiz"}


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _status(result):
    return str(len(result["observations"])) if result.get("ok") else result.get("error", {}).get("code", "unavailable")


def snapshot_url(path, row):
    """Link only to a generated fixture snapshot and its optional native fragment."""
    if not _SNAPSHOT.fullmatch(path):
        raise ValueError("Unexpected snapshot path")
    location = row["location"]
    if type(location.get("page")) is int:
        return f"{path}#page={location['page']}"
    if type(location.get("frame_ms")) in (int, float):
        return f"{path}#t={location['frame_ms'] / 1000:g}"
    if type(location.get("start_ms")) in (int, float):
        end = location.get("end_ms")
        suffix = f",{end / 1000:g}" if type(end) in (int, float) else ""
        return f"{path}#t={location['start_ms'] / 1000:g}{suffix}"
    if path.endswith(".html") and isinstance(location.get("id"), str):
        return f"{path}#{quote(location['id'], safe='')}"
    return path


def _observation(identifier, item, path, language):
    details = [(language["location"], _json(item["location"])),
               (language["method"], f"{item['method']} · {item['method_version']}"),
               (language["revision"], item["source"]["revision"]),
               (language["observed"], item["observed_at"]),
               (language["limits"], _json(item["limitations"])),
               (language["uncertainty"], _json(item["uncertainty"]))]
    native = "".join(f"<dt>{escape(key)}</dt><dd><code>{escape(value)}</code></dd>" for key, value in details)
    value = escape(_json(item["value"]))
    loc = escape(snapshot_url(path, item), quote=True)
    filename = escape(PurePosixPath(path).name)
    playback = ""
    if path.endswith(".mp3") and "#t=" in loc:
        playback = f'<audio controls preload="metadata" src="{loc}"></audio>'
    if path.endswith(".mp4") and "#t=" in loc:
        playback = f'<video controls preload="metadata" src="{loc}"></video>'
    return (f'<article id="{identifier}"><p><strong>{value}</strong> · {escape(item["kind"])} · '
            f'<a href="{loc}">{filename}</a></p><details><summary>{escape(language["location"])} · '
            f'{escape(language["revision"])}</summary><dl>{native}</dl>{playback}</details></article>')


def render(data, *, lang="en"):
    language = _TEXT[lang]
    labels = _TR_LABELS if lang == "tr" else {}
    topics = _TR_TOPICS if lang == "tr" else {}
    statuses = _TR_STATUS if lang == "tr" else {}
    title = language["title"]
    evidence = []
    links = {}
    for case_number, (label, entry) in enumerate(data["cases"].items(), 1):
        counts = " / ".join(_status(entry[stage]) for stage in ("discover", "inspect", "extract"))
        native = []
        for row_number, row in enumerate(entry["extract"].get("observations", []), 1):
            identifier = f"observation-{case_number}-{row_number}"
            links[label, row["id"]] = identifier
            native.append(_observation(identifier, row, entry["path"], language))
        detailed = entry.get("header", {}).get("observations", []) + entry["inspect"].get("observations", [])
        inspection = "".join(_observation(f"inspection-{case_number}-{number}", row, entry["path"], language)
                             for number, row in enumerate(detailed, 1))
        evidence.append(f'<h3>{escape(labels.get(label, label))}</h3><p>{language["counts"]} · {escape(counts)}</p>'
                        + ("".join(native) or f'<p>{language["no_data"]}</p>')
                        + (f'<details><summary>{language["inspection"]}</summary>{inspection}</details>' if inspection else ""))
    annotations = []
    for group in data["comparisons"]:
        topic = group["metric"]
        status = statuses.get(group["status"], group["status"])
        lines = []
        for source in group["sources"]:
            label = source["case"]
            display = escape(labels.get(label, label))
            tentative = source.get("tentative", [])
            readings = source["readings"] + tentative
            if not readings:
                lines.append(f'<li>{display} · {language["missing"]}</li>')
                continue
            rows = {row["id"]: row for row in data["cases"][label]["extract"]["observations"]}
            matches = []
            for reading in readings:
                key = reading["observation"]
                candidate = rows[key]
                qualifier = (f' · {language["estimate"]}' if candidate["uncertainty"] is not None
                             or candidate["method"].startswith(("video-ocr", "faster-whisper")) else "")
                if reading in tentative:
                    qualifier = f' · {language["candidate"]}'
                value = escape(f"{reading['value']} {group['unit']}")
                matches.append(f'<a href="#{links[label, key]}">{value}</a>{qualifier}')
            lines.append(f'<li>{display} · {", ".join(matches)}</li>')
        review = f" · {language['possible_conflict']}" if group.get("review") else ""
        heading = escape(f"{topics.get(topic, topic)} · {status}{review}")
        annotations.append(f'<div class="card"><h3>{heading}</h3><ul>{"".join(lines)}</ul></div>')
    changes, prices = [], data["prices"]
    for label in ("before", "after"):
        changes.append(f"<h3>{language[label]}</h3>")
        for row in prices[label].get("observations", []):
            changes.append(_observation(f"price-{label}", row, f"sources/{label}/prices.html", language))
    for key, label in (("current_revision_replay", "current"), ("old_revision_replay", "old")):
        if key in prices:
            changes.append(f'<p>{language[label]} · {escape(_status(prices[key]))}</p>')
    for row in prices.get("change", {}).get("observations", []):
        value = row["value"]
        entries = [value["status"], *value["dependencies"]]
        changes.append(f'<p>{language["comparison"]} · {escape(" · ".join(entries))}</p>')
    if data.get("approval"):
        alert = ", ".join(data["approval"]["decision"]["alerts"])
        changes.append(f'<p>{language["decision"]} <code>{escape(alert)}</code></p>')
    return (
        f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
        f'<meta http-equiv="Content-Security-Policy" content="{escape(_POLICY, quote=True)}">'
        f'<meta name="viewport" content="width=device-width, initial-scale=1"><title>{title}</title>'
        f"<style>{_STYLE}</style></head><body><header><h1>{title}</h1><p>{language['intro']}</p>"
        f'<nav><a href="#interpretation">{language["questions"]}</a>'
        f'<a href="#native">{language["native"]}</a><a href="#change">{language["change"]}</a>'
        f'<a href="evidence.json">{language["ledger"]}</a></nav></header><main>'
        f'<section id="interpretation"><h2>{language["questions"]}</h2><p>{language["summary"]}</p>'
        f'<div class="grid">{"".join(annotations)}</div></section><section id="native"><h2>{language["native"]}</h2>'
        f'{"".join(evidence)}</section><section id="change"><h2>{language["change"]}</h2>'
        f'{"".join(changes)}</section></main><footer><p>{language["context"]}</p></footer></body></html>\n'
    )
