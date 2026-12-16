"""The r8 lock protocol (design section 5.7) run with real flock(2).

Every interleaving of a closing writer, a second writer, another writer or a
reader is run from a fresh directory; no two writers, and no writer and
reader, ever hold the same database, and no schedule leaves every actor
waiting. The r7 protocol (lock file beside the database, unlinked at close)
is the negative control: the same search finds two writers (review r7 B3).
"""

import unittest

from lock_protocol import explore


class R8Locks(unittest.TestCase):
    def check(self, names, must_include):
        n, bad, results = explore("r8", list(names))
        self.assertIsNone(bad, bad)
        self.assertGreater(n, 100)
        for want in must_include:
            self.assertTrue(any(set(want) <= set(r) for r in results),
                            "%s: no schedule ends with %s" % (names, want))

    def test_close_against_writer_and_writer(self):
        # B can open after A's close, and B and C cannot both open.
        self.check("ABC", [(("B", "Opened"), ("C", "Locked")),
                           (("B", "Locked"), ("C", "Locked"))])

    def test_close_against_writer_and_reader(self):
        self.check("ABR", [(("R", "Read"),), (("B", "Opened"),),
                           (("R", "Locked or RecoveryRequired"),)])

    def test_closed_file_writer_writer_reader(self):
        self.check("BCR", [(("B", "Opened"), ("C", "Locked")),
                           (("R", "Read"), ("B", "Locked"), ("C", "Locked"))])


class R7Control(unittest.TestCase):
    def test_r7_lock_file_unlink_gives_two_writers(self):
        _, bad, _ = explore("r7", list("ABC"))
        self.assertIsNotNone(bad)
        self.assertIn("('B', 'writer'), ('C', 'writer')", bad[0])


if __name__ == "__main__":
    unittest.main()
