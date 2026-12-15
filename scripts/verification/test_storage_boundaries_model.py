"""Exhaustive checks of the r6 rules in design/storage-layer-boundaries-design.md.

Every scenario is explored under the r6 rules and must have no counterexample.
Every scenario tied to a rule is explored again with that rule switched off and
must produce the counterexample the scenario names, so the model is shown to be
able to find the failure the rule prevents. The step names the model prints must
be rows of the design's section 5.9 tables.
"""

import os
import re
import unittest

from storage_boundaries_model import (R6_RULES, SCENARIOS, STEP_IDS, RecoveryError,
                                      check_contiguous, d_append, d_create,
                                      d_fsync, disk_new, explore, select_wal)

DESIGN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..",
                      "design", "storage-layer-boundaries-design.md")


class R6Rules(unittest.TestCase):
    def test_no_counterexample_under_r6_rules(self):
        for name, scenario in SCENARIOS.items():
            with self.subTest(scenario=name):
                states, trace, msg = explore(scenario, R6_RULES)
                self.assertIsNone(trace, "%s: %s\n%s" % (name, msg, "\n".join(trace or [])))
                self.assertGreater(states, 1)

    def test_each_rule_is_needed(self):
        for name, scenario in SCENARIOS.items():
            if "off" not in scenario:
                continue
            with self.subTest(scenario=name, off=sorted(scenario["off"])):
                rules = dict(R6_RULES, **scenario["off"])
                _, trace, msg = explore(scenario, rules)
                self.assertIsNotNone(trace, "%s without %s found nothing"
                                     % (name, sorted(scenario["off"])))
                self.assertIn(scenario["expect"], msg)


class WalSelection(unittest.TestCase):
    def wal(self, *segments):
        d = disk_new()
        for name, recs in segments:
            d_create(d, name)
            for r in recs:
                d_append(d, name, r)
            d_fsync(d, name)
        return d

    def test_gap_between_epochs_fails(self):
        # two unsealed generations: the later one starts after a missing record
        d = self.wal(("wal.1", [("H", 1, 0), ("C", 1, "a")]),
                     ("wal.2", [("H", 3, 0), ("C", 3, "c")]))
        segs, _, _ = select_wal(d)
        with self.assertRaises(RecoveryError):
            check_contiguous(d, segs, 0)

    def test_unsealed_copy_is_garbage_and_sealed_copy_supersedes(self):
        d = self.wal(("wal.1", [("H", 1, 0), ("C", 1, "a")]),
                     ("wal.2", [("R", 1, 1), ("C", 1, "a"), ("E", 1)]),
                     ("wal.3", [("R", 1, 2), ("C", 1, "a")]))
        keep, garbage, top = select_wal(d)
        self.assertEqual(keep, ["wal.2"])
        self.assertEqual(sorted(garbage), ["wal.1", "wal.3"])
        self.assertEqual(top, 1)

    def test_empty_segment_is_garbage_anywhere(self):
        d = self.wal(("wal.1", []), ("wal.2", [("H", 1, 0), ("C", 1, "a")]))
        keep, garbage, _ = select_wal(d)
        self.assertEqual((keep, garbage), (["wal.2"], ["wal.1"]))


class StepNames(unittest.TestCase):
    def test_model_steps_are_design_rows(self):
        with open(DESIGN, encoding="utf-8") as f:
            rows = set(re.findall(r"^\| ([A-Z][A-Za-z]?[0-9]+[a-z]?) \|", f.read(), re.M))
        self.assertIn("S1", rows)
        for actor, steps in STEP_IDS.items():
            for step in steps.values():
                for part in step.split("."):
                    with self.subTest(actor=actor, step=step):
                        self.assertIn(part, rows)


if __name__ == "__main__":
    unittest.main()
