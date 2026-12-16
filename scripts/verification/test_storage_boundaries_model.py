"""Exhaustive checks of the r9 rules in design/storage-layer-boundaries-design.md.

Every scenario is explored under the r8 rules and must have no counterexample.
Each rule is switched off in turn and the scenario tied to it must break the
invariant the rule protects, so the model is shown to find the failure the
rule prevents. This shows that the exploration detects each failure; it does
not prove that no other rule would do. Every invariant is fed a bad input
(negative control). Every row the model prints must be a row of the design's
section 5.9 tables and must be reached with a kill (K) and a power loss (P)
right after it, and every fsync call in SYNC_IDS (file and directory) with a
failed fsync (W). Fixed traces from section 13.6 (W25-W30) are replayed with the
exact power-loss outcome, and crafted disks check the recovery errors
(MissingWal, CorruptWal, TailBelowIngest), the WAL tail rule and the legacy
selection.
"""

import os
import re
import unittest

from storage_boundaries_model import (ALL_STEPS, FORBIDDEN, PARENT, DESIGN_RULES,
                                      RULE_CHECKS, RULES, SCENARIOS, STEP_IDS,
                                      SYNC_IDS, TORN_REC, X0, X8, XD, XD0,
                                      RecoveryError, child, d_create, d_dsync,
                                      d_fsync, d_mkdir, explore,
                                      inv_acked_visible, inv_close_final,
                                      inv_close_leaves_x, inv_dest_single_root,
                                      inv_durable_visible, inv_export_complete,
                                      inv_export_reads_pinned,
                                      inv_ingest_complete, inv_record_atomic,
                                      inv_recovery_succeeds,
                                      inv_ro_observed_durable,
                                      inv_unselected_absent, new_disk,
                                      origin_rows, power_loss, read, recover, replay,
                                      ro_observe, selected, shown, vdirs)

DESIGN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..",
                      "design", "storage-layer-boundaries-design.md")

OPEN = "Op1 Op1 Op2 Op2 Op2 Op3 Op3 Op3 Op4 Op5 Op5 Op6 Op6".split()
RECOVER = "Rc6 Rc6 Vp1 Vp1 Vp2 Vp3 Vp4 Rc7 Rc7".split()
CLOSE = "Tx2 Tx3 Cl1 Cl2 Cl3 Cl4".split()
INGEST = "In2 In2 In4 In4 Vp1 Vp1 Vp2".split()


def lost(op):
    """A power loss that loses the named pending directory operation."""
    return lambda label: label.startswith("P[lost") and op in label.split("]")[0]


def kept(op):
    """A power loss that keeps the named pending directory operation."""
    return lambda label: label.startswith("P") and not (
        label.startswith("P[lost") and op in label.split("]")[0])


def names(st):
    return sorted(vdirs(st["disk"])[PARENT])


class DesignRules(unittest.TestCase):
    def test_no_counterexample_under_the_design_rules(self):
        for name in SCENARIOS:
            with self.subTest(scenario=name):
                states, cex = explore(name, DESIGN_RULES)
                self.assertIsNone(cex, "%s: %s" % (name, cex))
                self.assertGreater(states, 100)

    def test_each_rule_is_needed(self):
        self.assertEqual(set(RULE_CHECKS), set(RULES))
        for rule, (scenario, invariant) in RULE_CHECKS.items():
            with self.subTest(rule=rule):
                _, cex = explore(scenario, DESIGN_RULES - {rule})
                self.assertIsNotNone(cex, "%s off: %s found nothing" % (rule, scenario))
                self.assertEqual(cex[0], invariant, cex)

    def test_poison_counterexample_is_a_later_ack(self):
        # Without A9 the failed request is still not acknowledged; the process
        # goes on, a later request on the same segment is acknowledged, and a
        # power loss takes it (section 13.6).
        _, cex = explore("wbfail", DESIGN_RULES - {"poison"})
        steps = shown(cex[2])
        w = steps.index("Tx3!W")
        self.assertEqual(steps[w + 1:w + 4], ["Tx2", "Tx3", "P"])
        self.assertEqual(cex[1], "acknowledged ['r0b'] not visible")

    def test_forbidden_rows_are_named_per_scenario(self):
        self.assertEqual(set(FORBIDDEN) - set(SCENARIOS), set())
        for name, rows in FORBIDDEN.items():
            self.assertFalse(set(rows) & set(SCENARIOS[name][1]))


class Reach(unittest.TestCase):
    def test_every_row_is_hit_by_each_fault(self):
        reach = set()
        for name in SCENARIOS:
            explore(name, DESIGN_RULES, reach)
        for step in sorted(ALL_STEPS):
            need = {"K", "P"} | {w for s, w in SYNC_IDS if s == step}
            with self.subTest(step=step):
                self.assertLessEqual(need, {f for s, f in reach if s == step})
        # Every fsync call is listed, and nothing else fails.
        self.assertEqual({x for x in reach if x[1].startswith("W")}, set(SYNC_IDS))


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
        want = (("a",), ("a", "r0"), "E1")
        self.assertIsNotNone(inv_export_complete(want, None))
        self.assertIsNotNone(inv_export_complete(want, ("X", "E", None, (), "E1")))
        self.assertIsNotNone(inv_export_complete(want, ("X", "E", None, ("a", "r1"), "E1")))
        self.assertIsNotNone(inv_export_complete(want, ("X", "E", None, ("a", "r0"), "E2")))
        # A part of the pinned state is not an export of it (r9).
        self.assertIsNotNone(inv_export_complete(want, ("X", "E", None, ("a",), "E1")))
        self.assertIsNone(inv_export_complete(want, ("X", "E", None, ("a", "r0"), "E1")))
        self.assertIsNone(inv_export_complete(None, None))

    def test_durable_visible(self):
        self.assertIsNotNone(inv_durable_visible(("i1", "u1"), ("a",)))
        self.assertIsNone(inv_durable_visible(("r0",), ("a", "r0")))

    def test_record_atomic(self):
        self.assertIsNotNone(inv_record_atomic((("i1", "u1"),), ("a", "i1")))
        self.assertIsNone(inv_record_atomic((("i1", "u1"),), ("a",)))
        self.assertIsNone(inv_record_atomic((("i1", "u1"),), ("a", "i1", "u1")))

    def test_unselected_absent(self):
        self.assertIsNotNone(inv_unselected_absent(("a",), ("a", "b")))
        self.assertIsNone(inv_unselected_absent(("a",), ("b", "c")))

    def test_close_leaves_x(self):
        x = ("X", "U", "R0", ("a", "r0"))
        self.assertIsNotNone(inv_close_leaves_x({"X": 1, "retire": 2}, x, ("r0",)))
        self.assertIsNotNone(inv_close_leaves_x({"X": 1}, "TORN", ()))
        self.assertIsNotNone(inv_close_leaves_x({"X": 1}, x, ("r1",)))
        self.assertIsNone(inv_close_leaves_x({"X": 1, "dest": 2}, x, ("r0",)))

    def test_close_final(self):
        self.assertIsNotNone(inv_close_final(True, {"run": 1, "X": 2}))
        self.assertIsNone(inv_close_final(True, {"retire": 1, "X": 2}))
        self.assertIsNone(inv_close_final(False, {"run": 1}))

    def test_export_reads_pinned(self):
        self.assertIsNotNone(inv_export_reads_pinned("the work dir"))
        self.assertIsNone(inv_export_reads_pinned(None))

    def test_dest_single_root(self):
        self.assertIsNotNone(inv_dest_single_root({"dest": 1, "dest.run": 2}))
        self.assertIsNone(inv_dest_single_root({"dest.run": 2}))

    def test_ro_observed_durable(self):
        self.assertIsNotNone(inv_ro_observed_durable(("r0",), ("a",)))
        self.assertIsNone(inv_ro_observed_durable(("a",), ("a", "r0")))


class Replay(unittest.TestCase):
    def go(self, scenario, trace, finish=True):
        bad, st = replay(scenario, trace, finish=finish)
        self.assertIsNone(bad)
        return st

    def test_w27_power_loss_after_cl4(self):
        # The rename of close.tmp to X may or may not survive. Either way the
        # work dir stays the root and the same run continues with r0.
        for label, pick in (("lost", lost("close.tmp>P:X")), ("kept", kept("close.tmp>P:X"))):
            with self.subTest(rename=label):
                st = self.go("open-close", OPEN + RECOVER + CLOSE + [pick], finish=False)
                self.assertIn("run", names(st))
                self.assertEqual("X" in names(st), label == "kept")
                st = self.go("open-close", OPEN + RECOVER + CLOSE + [pick])
                self.assertEqual(st["proc"]["run_id"], "R0")
                self.assertEqual(names(st), ["run"])
                self.assertIn("r0", st["proc"]["vis"])

    def test_w27_power_loss_between_cl6_rename_and_sync(self):
        trace = OPEN + RECOVER + CLOSE + "Cl5 Cl5 Cl6".split()
        # Rename lost: the work dir is the root, Op7 removes the new X.
        st = self.go("open-close", trace + [lost("P:run>P:retire")])
        self.assertEqual(st["proc"]["run_id"], "R0")
        self.assertEqual(names(st), ["run"])
        self.assertIn("r0", st["proc"]["vis"])
        # Rename kept: X is the root, the retire dir is garbage, a new run starts from X.
        st0 = self.go("open-close", trace + [kept("P:run>P:retire")], finish=False)
        self.assertEqual(names(st0), ["X", "retire"])
        st = self.go("open-close", trace + [kept("P:run>P:retire")])
        self.assertEqual(st["proc"]["run_id"], "R1")
        self.assertEqual(read(st["disk"], child(st["disk"], "run"), "base"),
                         ("X", "U", "R0", ("a", "r0")))

    def test_w28_power_loss_during_cl7(self):
        # P keeps some of the unlinks inside the retire dir and loses others.
        def partial(label):
            if not label.startswith("P[lost "):
                return False
            return sorted(label[len("P[lost "):].split("]")[0].split(", ")) == \
                ["-retire:base", "-retire:w2"]
        trace = OPEN + RECOVER + CLOSE + "Cl5 Cl5 Cl6 Cl6 Cl7".split() + [partial]
        st0 = self.go("open-close", trace, finish=False)
        self.assertEqual(names(st0), ["X", "retire"])
        self.assertEqual(sorted(vdirs(st0["disk"])[child(st0["disk"], "retire")]), ["base", "w2"])
        st = self.go("open-close", trace)
        self.assertEqual(st["proc"]["run_id"], "R1")
        self.assertNotIn("retire", names(st))

    def test_w25_ingest_version_split(self):
        # Before Vp3 and with the Vp3 rename lost, CURRENT is the old version and
        # recovery installs the ingest again from its WAL record and file. With
        # the rename kept, or after Vp4, the new version has it installed.
        cases = [("before Vp3", INGEST + ["P"], 2),
                 ("Vp3 lost", INGEST + ["Vp3", lost("cur.tmp>run:CURRENT")], 2),
                 ("Vp3 kept", INGEST + ["Vp3", kept("cur.tmp>run:CURRENT")], 3),
                 ("after Vp4", INGEST + ["Vp3", "Vp4", "P"], 3)]
        for name, tail, cur in cases:
            with self.subTest(case=name):
                st0 = self.go("ingest", OPEN + RECOVER + tail, finish=False)
                self.assertEqual(read(st0["disk"], child(st0["disk"], "run"), "CURRENT"),
                                 ("CUR", cur))
                st = self.go("ingest", OPEN + RECOVER + tail)
                self.assertEqual(st["proc"]["phase"], "closed")
                self.assertEqual(read(st["disk"], PARENT, "X")[3], ("a", "i1", "u1"))

    def test_w26_recovery_stops(self):
        # A kill after Rc6 (new segment durable, version not switched), two such
        # kills in a row, and a kill after Vp4 (version switched, garbage not
        # removed) all recover. The torn-record cases are in CraftedRecovery.
        for tail in (["Rc6", "Rc6", "K"], ["Rc6", "Rc6", "K", "Rc6", "Rc6", "K"],
                     ["Rc6", "Rc6", "Vp1", "Vp1", "Vp2", "Vp3", "Vp4", "K"]):
            with self.subTest(tail=tail):
                st = self.go("open-close", OPEN + tail)
                self.assertEqual(st["proc"]["phase"], "stop")
                self.assertEqual(st["proc"]["vis"], ("a",))

    def test_w30_power_loss_during_op3(self):
        # CURRENT rename lost: the preparing dir is incomplete garbage, X is the
        # root and open starts again. Kept: open goes on with Op4.
        head = OPEN[:7]
        st0 = self.go("open-close", head + [lost("tmp:cur.tmp>tmp:CURRENT")], finish=False)
        self.assertEqual(names(st0), ["X", "tmp"])
        st = self.go("open-close", head + [lost("tmp:cur.tmp>tmp:CURRENT")])
        self.assertEqual(st["proc"]["run_id"], "R1")
        st = self.go("open-close", head + [kept("tmp:cur.tmp>tmp:CURRENT")])
        self.assertEqual(st["proc"]["run_id"], "R0")

    def test_close_and_export_both_orders(self):
        # Export pinned first: close waits until the export is done.
        st = self.go("export", OPEN + RECOVER + "Ex1 Ex2 Ex3 Ex4 Ex5 Ex6 Tx2 Tx3 Cl1".split())
        self.assertEqual(st["ghost"]["outcome"], "Done")
        self.assertEqual(st["proc"]["phase"], "closed")
        # Close first: a new pin is refused.
        st = self.go("export", OPEN + RECOVER + "Tx2 Tx3 Cl1 Ex1".split())
        self.assertEqual(st["ghost"]["outcome"], "Closed")
        self.assertEqual(st["proc"]["phase"], "closed")

    def test_export_publish_has_two_outcomes(self):
        # Ex4 is one rename: after P either the export is at the destination
        # or the temporary file is still there, never both (r9, no link).
        trace = OPEN + RECOVER + "Ex1 Ex2 Ex3 Ex4".split()
        st = self.go("export", trace + [kept("dtmp>P:dest")], finish=False)
        self.assertEqual(st["ghost"]["outcome"], "Unknown")
        self.assertEqual(read(st["disk"], PARENT, "dest"), ("X", "E", None, ("a",), "E1"))
        self.assertNotIn("dtmp", names(st))
        def rename_lost_link_kept(label):
            return lost("dtmp>P:dest")(label) and "+P:dtmp" not in label.split("]")[0]
        st = self.go("export", trace + [rename_lost_link_kept], finish=False)
        self.assertNotIn("dest", names(st))
        self.assertIn("dtmp", names(st))
        # No power-loss outcome has both names.
        _, st = replay("export", trace, finish=False)
        for label, disk in power_loss(st["disk"]):
            with self.subTest(p=label):
                self.assertFalse({"dest", "dtmp"} <= set(vdirs(disk)[PARENT]))

    def test_unknown_label_is_rejected(self):
        with self.assertRaises(ValueError):
            replay("open-close", ["Zz9"])


def craft(files, ver):
    disk = new_disk()
    run = d_mkdir(disk, PARENT, "run")
    moved = [(n, o) for n, o in zip(("base", "legacy"), ver[3]) if o is not None]
    for name, content in [("CURRENT", ("CUR", ver[1])), ("v%d" % ver[1], ver)] + moved + files:
        d_fsync(disk, d_create(disk, run, name, content))
    d_dsync(disk, run)
    d_dsync(disk, PARENT)
    return disk


def version(floor, flushed, maxing, files=(), origin=(X0, None)):
    return ("V", 2, "R0", origin, tuple(files), floor, flushed, maxing)


def row(lsn, name):
    return ("row", lsn, name)


class CraftedRecovery(unittest.TestCase):
    def kind(self, disk, rules=DESIGN_RULES):
        with self.assertRaises(RecoveryError) as cm:
            recover(disk, rules)
        return cm.exception.kind

    def test_no_segment_from_floor(self):
        self.assertEqual(self.kind(craft([("w1", ())], version(2, 0, 0))), "MissingWal")
        # The floor segment itself is missing although a later one has records.
        self.assertEqual(self.kind(craft([("w3", (row(1, "r0"),))], version(2, 0, 0))),
                         "MissingWal")

    def test_segment_numbers_without_gap(self):
        self.assertEqual(self.kind(craft([("w2", ()), ("w4", (row(1, "r0"),))],
                                         version(2, 0, 0))), "CorruptWal")
        # A missing record inside the numbers (a lost segment) is caught by the
        # record numbers.
        self.assertEqual(self.kind(craft([("w2", (row(1, "r0"),)), ("w3", ()), ("w4", (row(3, "r2"),))],
                                         version(2, 0, 0))), "CorruptWal")

    def test_incomplete_header_only_at_the_end(self):
        self.assertEqual(self.kind(craft([("w2", None), ("w3", (row(1, "r0"),))],
                                         version(2, 0, 0))), "CorruptWal")
        res = recover(craft([("w2", (row(1, "r0"),)), ("w3", None)], version(2, 0, 0)), DESIGN_RULES)
        self.assertEqual(res["rows"], ("a", "r0"))
        # The orphan w3 is overwritten as the new segment.
        self.assertEqual(res["m"], 3)

    def test_torn_tail_survives_repeated_stops(self):
        # w2 ends with 106 and a torn 107; earlier recoveries stopped after
        # making empty segments w3 and w4 (and one with an incomplete header).
        recs = tuple(row(i, "r%d" % i) for i in range(1, 107)) + (TORN_REC,)
        for later in ([("w3", ())], [("w3", ()), ("w4", ())], [("w3", ()), ("w4", None)]):
            with self.subTest(later=[n for n, _ in later]):
                res = recover(craft([("w2", recs)] + later, version(2, 0, 0)), DESIGN_RULES)
                self.assertEqual(res["last"], 106)
                self.assertEqual(res["m"], 3)
        # A later segment with records means the torn record was not the end.
        self.assertEqual(self.kind(craft([("w2", recs), ("w3", ()), ("w4", (row(107, "x"),))],
                                         version(2, 0, 0))), "CorruptWal")
        self.assertEqual(self.kind(craft([("w2", (row(1, "r0"), TORN_REC, row(2, "r1")))],
                                         version(2, 0, 0))), "CorruptWal")

    def test_empty_recovery_keeps_version_values(self):
        res = recover(craft([("w2", ())], version(2, 5, 5)), DESIGN_RULES)
        self.assertEqual(res["ver"][5:], (3, 5, 5))
        res = recover(craft([("w2", (row(6, "r6"),))], version(2, 5, 5)), DESIGN_RULES)
        self.assertEqual(res["ver"][6:], (6, 5))

    def test_records_must_be_contiguous(self):
        self.assertEqual(self.kind(craft([("w2", (("row", 1, "r0"), ("row", 3, "r1")))],
                                         version(2, 0, 0))), "CorruptWal")

    def test_tail_below_installed_ingest(self):
        f1 = ("f1", ("F", ("i1",)))
        self.assertEqual(self.kind(craft([("w2", ()), f1], version(2, 0, 1, [f1]))),
                         "TailBelowIngest")

    def test_installed_ingest_needs_no_original(self):
        c1 = ("c1", ("S", ("i1",)))
        disk = craft([("w2", (("ing", 1, "f1", ("i1",), ("u1",)),)), c1], version(2, 0, 1, [c1]))
        self.assertEqual(recover(disk, DESIGN_RULES)["rows"], ("a", "i1", "u1"))
        self.assertEqual(self.kind(disk, DESIGN_RULES - {"installed_skips_file"}), "MissingFile")

    def test_legacy_selection(self):
        # X.d with a WAL, or X.d alone, is selected; X.d without a WAL beside X is not.
        self.assertEqual(selected((X8, XD)), "legacy")
        self.assertEqual(selected((None, XD0)), "legacy")
        self.assertEqual(selected((X8, XD0)), "base")
        self.assertEqual(origin_rows((X8, XD)), {"b"})
        self.assertEqual(origin_rows((X8, XD0)), {"a"})
        res = recover(craft([("w1", (row(1, "c"),))], version(1, 0, 0, origin=(X8, XD))), DESIGN_RULES)
        self.assertEqual(res["rows"], ("b", "c"))
        res = recover(craft([("w1", ())], version(1, 0, 0, origin=(X8, XD0))), DESIGN_RULES)
        self.assertEqual(res["rows"], ("a",))

    def test_read_only_open(self):
        disk = craft([("w2", (("row", 1, "r0"),))], version(2, 0, 0))
        self.assertIsNone(ro_observe(disk, DESIGN_RULES))
        closed = new_disk()
        d_fsync(closed, d_create(closed, PARENT, "X", ("X", "U", "R0", ("a", "r0"))))
        d_dsync(closed, PARENT)
        self.assertEqual(ro_observe(closed, DESIGN_RULES), ("a", "r0"))


class StepNames(unittest.TestCase):
    def test_model_steps_are_design_rows(self):
        with open(DESIGN, encoding="utf-8") as f:
            rows = set(re.findall(r"^\| ([A-Z][A-Za-z]?[0-9]+[a-z]?) \|", f.read(), re.M))
        self.assertIn("Vp1", rows)
        for group, steps in STEP_IDS.items():
            for step in steps:
                with self.subTest(group=group, step=step):
                    self.assertIn(step, rows)


if __name__ == "__main__":
    unittest.main()
