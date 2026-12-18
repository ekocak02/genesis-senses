"""Example host acceptance rule for a fixed, two-view offer."""

from genesis_senses.web import TEXT_TRUNCATED


def offer_fields_match(page, *, source_revision, browser_revision, expected):
    """Check named DOM text fields against the host's reviewed evidence.

    expected maps required element IDs to the exact approved text, including units.
    Reacquire the page immediately before calling this rule at a decision boundary.
    Both revision arguments come from the host's reviewed evidence record.
    """
    if not expected or not source_revision or not browser_revision:
        return False
    if page["source_revision"] != source_revision:
        return False
    for identifier, text in expected.items():
        field = page["fields"].get(identifier)
        if not field or field["status"] != "same" or field["source_revision"] != source_revision:
            return False
        for view, revision in (("static", source_revision), ("browser", browser_revision)):
            side = field[view]
            if side["status"] != "located" or side["revision"] != revision or len(side["observations"]) != 1:
                return False
            row = side["observations"][0]
            location = row["location"]
            # An empty element can yield its href, cite or datetime as the value.
            # This fixed contract admits only unqualified DOM text locations.
            if (row["kind"] != "extraction" or location.get("view") != view
                    or location.get("id") != identifier
                    or location.keys() - {"view", "url", "tag", "line", "column", "id"}
                    or row["value"] != text
                    or TEXT_TRUNCATED in row["limitations"]):
                return False
    return True
