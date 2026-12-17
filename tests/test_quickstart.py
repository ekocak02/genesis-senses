import json
import unittest
from unittest.mock import patch

from examples import quickstart
from genesis_senses import run


class QuickstartTests(unittest.TestCase):
    def test_consumer_rejects_prefix_even_if_it_contains_the_required_text(self):
        def prefix(command, request, *, root):
            if command != "extract":
                return run(command, request, root=root)
            full = run(command, {"source": request["source"]}, root=root)
            first = full["observations"][:1]
            budget = len(json.dumps(first, ensure_ascii=False, separators=(",", ":")).encode())
            result = run(command, {"source": request["source"], "budget": budget}, root=root)
            self.assertTrue(result["ok"] and result["truncated"])
            self.assertEqual([row["location"] for row in result["observations"]], [{"line": 1}])
            # The same words could appear in the heading.
            result["observations"][0]["value"] = "Flow: 12 litres per minute"
            return result

        with patch.object(quickstart, "run", side_effect=prefix), self.assertRaisesRegex(RuntimeError, "Incomplete"):
            quickstart.main()
