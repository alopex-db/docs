"""The r9 lock protocol (design section 5.7) run with real flock(2).

Every interleaving of the actors in lock_protocol.SCHEDULES is run from a
fresh directory: no two writers, and no writer and reader, ever hold the same
database; a close removes only the retire dir it made; recovery leaves LOCK;
no schedule leaves every actor waiting. Two negative controls run in the same
scheduler: r8 (Cl7 after the root lock is released) removes another close's
retire dir (review r8 B1), and r7 (lock file beside the database, unlinked at
close) gives two writers (review r7 B3). These tests cover the locks only;
file contents and power loss are storage_boundaries_model.py's.
"""

import unittest

from lock_protocol import SCHEDULES, explore


def outcomes(results):
    return {pair for r in results for pair in r}


class R9Locks(unittest.TestCase):
    def check(self, names, init, must):
        self.assertIn(("r9", names, init), SCHEDULES)
        n, bad, results = explore("r9", list(names), init)
        self.assertIsNone(bad, bad)
        self.assertGreater(n, 100)
        got = outcomes(results)
        for want in must:
            self.assertIn(want, got, "%s from %s: no schedule ends with %s" % (names, init, want))
        return results

    def test_close_against_writer_life_and_writer(self):
        self.check("ABC", "x-open", [("B", "Closed"), ("C", "Opened"),
                                     ("B", "Locked"), ("C", "Locked")])

    def test_close_against_writer_life_and_reader(self):
        self.check("ABR", "x-open", [("R", "Read"), ("R", "Locked"), ("B", "Closed")])

    def test_closed_file_writer_writer_reader(self):
        self.check("BCR", "x", [("B", "Closed"), ("C", "Opened"), ("R", "Read"),
                                ("R", "Locked")])

    def test_writer_dies_after_cl4_and_next_writer_recovers(self):
        self.check("KBR", "x", [("K", "Crashed"), ("B", "Closed"),
                                ("R", "RecoveryRequired"), ("R", "Locked")])

    def test_legacy_sidecar_alone_has_a_db_lock(self):
        self.check("BCR", "xd", [("B", "Closed"), ("C", "Locked"), ("R", "Locked"),
                                 ("R", "Read")])


class Controls(unittest.TestCase):
    def test_r8_cl7_outside_root_lock_removes_next_retire_dir(self):
        _, bad, _ = explore("r8", list("ABC"), "x-open")
        self.assertIsNotNone(bad)
        self.assertIn("removed a retire dir another close made", bad[0])

    def test_r7_lock_file_unlink_gives_two_writers(self):
        _, bad, _ = explore("r7", list("ABC"), "x-open")
        self.assertIsNotNone(bad)
        self.assertIn("('B', 'writer'), ('C', 'writer')", bad[0])


if __name__ == "__main__":
    unittest.main()
