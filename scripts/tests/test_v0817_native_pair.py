import copy
import importlib.util
import json
import unittest
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("native_reports", Path(__file__).parents[1] / "import-release-reports.py")
REPORTS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(REPORTS)


class NativePairTests(unittest.TestCase):
    def test_current_native_pair_and_rejected_mutations(self):
        payload = json.loads((Path(__file__).parent / "fixtures/v0817-native-pair.json").read_text())
        markdown = REPORTS.render_public_pair(payload).encode()
        REPORTS.strict_public_pair(payload, markdown, "0.8.17")
        for group, key, value in [
            ("environment", "rust", "rustc arbitrary"),
            ("environment", "nim", "private machine"),
            ("identity", "responsibility", "Public package scenarios"),
        ]:
            bad = copy.deepcopy(payload)
            bad[group][key] = value
            with self.assertRaises(ValueError):
                REPORTS.strict_public_pair(bad, REPORTS.render_public_pair(bad).encode(), "0.8.17")
        for step in payload["steps"]:
            bad = copy.deepcopy(payload)
            bad["steps"][payload["steps"].index(step)]["description"] += " arbitrary text"
            with self.assertRaises(ValueError):
                REPORTS.strict_public_pair(bad, REPORTS.render_public_pair(bad).encode(), "0.8.17")
        with self.assertRaises(ValueError):
            REPORTS.strict_public_pair(payload, markdown + b"extra", "0.8.17")
