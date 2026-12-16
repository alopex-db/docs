"""Exhaustive checks of the r7 rules in design/storage-layer-boundaries-design.md.

The model covers only what the design adds to the reference implementations:
the deviations D1-D3 and the root rule (section 3.3). Every scenario is explored
under the r7 rules and must have no counterexample. Each rule is switched off in
turn and the scenario tied to it must break the invariant the rule protects, so
the model is shown to find the failure the rule prevents. Every invariant is fed
a bad input (negative control). Every row the model prints must be a row of the
design's section 5.9 tables and must be reached with a kill (K) and a power loss
(P) right after it, and rows with an fsync with a failed fsync (W). Two fixed
traces from section 13.6 (W27, W28) are replayed.
"""

import os
import re
import unittest

from storage_boundaries_model import (ALL_STEPS, R7_RULES, RULE_CHECKS, RULES,
                                      SCENARIOS, STEP_IDS, SYNC_STEPS,
                                      RecoveryError, explore,
                                      inv_acked_visible, inv_close_leaves_x,
                                      inv_export_complete, inv_ingest_complete,
                                      inv_recovery_succeeds, read, replay,
                                      vdirs)

DESIGN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..",
                      "design", "storage-layer-boundaries-design.md")

OPEN = "Op1 Op1 Op2 Op2 Op2 Op3 Op3 Op3 Op3 Op4 Op5 Op5 Op6 Op6".split()


class R7Rules(unittest.TestCase):
    def test_no_counterexample_under_r7_rules(self):
        for name in SCENARIOS:
            with self.subTest(scenario=name):
                states, cex = explore(name, R7_RULES)
                self.assertIsNone(cex, "%s: %s" % (name, cex))
                self.assertGreater(states, 100)

    def test_each_rule_is_needed(self):
        self.assertEqual(set(RULE_CHECKS), set(RULES))
        for rule, (scenario, invariant) in RULE_CHECKS.items():
            with self.subTest(rule=rule):
                _, cex = explore(scenario, R7_RULES - {rule})
                self.assertIsNotNone(cex, "%s off: %s found nothing" % (rule, scenario))
                self.assertEqual(cex[0], invariant, cex)


class Reach(unittest.TestCase):
    def test_every_row_is_hit_by_each_fault(self):
        reach = set()
        for name in SCENARIOS:
            explore(name, R7_RULES, reach)
        for step in sorted(ALL_STEPS):
            need = {"K", "P"} | ({"W"} if step in SYNC_STEPS else set())
            with self.subTest(step=step):
                self.assertLessEqual(need, {f for s, f in reach if s == step})


class Invariants(unittest.TestCase):
    """Each invariant reports a bad input and passes a good one."""

    def test_acked_visible(self):
        self.assertIsNotNone(inv_acked_visible(("r0",), ("a",)))
        self.assertIsNone(inv_acked_visible(("r0",), ("a", "r0")))

    def test_ingest_complete(self):
        self.assertIsNotNone(inv_ingest_complete(RecoveryError("IngestMissing", "f1")))
        self.assertIsNone(inv_ingest_complete(RecoveryError("NoCurrent")))
        self.assertIsNone(inv_ingest_complete(None))

    def test_recovery_succeeds(self):
        self.assertIsNotNone(inv_recovery_succeeds(RecoveryError("AmbiguousRun")))
        self.assertIsNone(inv_recovery_succeeds(RecoveryError("IngestMissing", "f1")))
        self.assertIsNone(inv_recovery_succeeds(None))

    def test_export_complete(self):
        self.assertIsNotNone(inv_export_complete(("a",), None))
        self.assertIsNotNone(inv_export_complete(("a",), ("X", "E", None, ())))
        self.assertIsNone(inv_export_complete(("a",), ("X", "E", None, ("a",))))
        self.assertIsNone(inv_export_complete(None, None))

    def test_close_leaves_x(self):
        x = ("X", "U", "R0", ("a", "r0"))
        self.assertIsNotNone(inv_close_leaves_x({"X": 1, "retire": 2}, x, ("r0",)))
        self.assertIsNotNone(inv_close_leaves_x({"X": 1}, "TORN", ()))
        self.assertIsNotNone(inv_close_leaves_x({"X": 1}, x, ("r1",)))
        self.assertIsNone(inv_close_leaves_x({"X": 1, "dest": 2}, x, ("r0",)))


class Replay(unittest.TestCase):
    def test_w27_stop_between_cl4_and_cl6(self):
        # X is written beside the work dir, then the process dies before Cl6:
        # the work dir stays the root and Op7 removes the X written by close.
        trace = OPEN + "Tx2 Tx3 Cl1 Cl2 Cl3 Cl4 Cl5 Cl5 K Op7 Op7".split()
        bad, st = replay("open-close", trace)
        self.assertIsNone(bad)
        self.assertEqual(sorted(vdirs(st["disk"])["P"]), ["run"])
        self.assertIn("r0", st["proc"]["vis"])

    def test_w28_retire_left_by_a_stop(self):
        # The process dies right after the Cl6 rename: the next open empties
        # the retire dir (parent synced first) and opens the new X.
        trace = OPEN + "Tx2 Tx3 Cl1 Cl2 Cl3 Cl4 Cl5 Cl5 Cl6 K".split() + ["Cl7"] * 6
        bad, st = replay("open-close", trace)
        self.assertIsNone(bad)
        self.assertEqual(sorted(vdirs(st["disk"])["P"]), ["X"])
        self.assertEqual(read(st["disk"], "P", "X")[3], ("a", "r0"))

    def test_unknown_label_is_rejected(self):
        with self.assertRaises(ValueError):
            replay("open-close", ["Cl4"])


class StepNames(unittest.TestCase):
    def test_model_steps_are_design_rows(self):
        with open(DESIGN, encoding="utf-8") as f:
            rows = set(re.findall(r"^\| ([A-Z][A-Za-z]?[0-9]+[a-z]?) \|", f.read(), re.M))
        self.assertIn("S1", rows)
        for group, steps in STEP_IDS.items():
            for step in steps:
                with self.subTest(group=group, step=step):
                    self.assertIn(step, rows)


if __name__ == "__main__":
    unittest.main()
