#!/usr/bin/env python3
"""The r8 lock protocol of design/storage-layer-boundaries-design.md (section 5.7),
run with real flock(2) on a temporary directory.

Two locks:

* the root lock: flock on the parent directory, opened read-only. It is held
  only while a process looks at which root exists and renames roots (Op1-Op6,
  Op7, Cl4-Cl6, the export destination check and publish);
* the DB lock, held for as long as the database is open. While a work dir
  exists it is flock on X.alopex.run/LOCK, a file created inside the preparing
  dir and never unlinked: it leaves with the work dir. While only the closed
  file exists it is flock on X.alopex itself (shared for a reader, exclusive
  for a writer).

A DB lock is taken only under the root lock and always without blocking (a
taken lock means Locked). The only lock a process blocks on is the root lock,
and a holder of the root lock never waits for anything, so there is no
deadlock.

flock locks belong to the open file description, so two open() calls in one
process conflict like two processes. Each actor below opens its own
descriptors. The scheduler runs every interleaving of the actors' steps, each
from a fresh directory, and checks that at no point two writers, or a writer
and a reader, hold the same database. The r7 protocol (a lock file beside the
database, unlinked at close, no root lock) is kept as a negative control: the
same scheduler finds two holders there.

Run: python3 -B lock_protocol.py
"""

import errno
import fcntl
import os
import shutil
import sys
import tempfile

BLOCKED = "blocked"


def _try(fd, mode):
    try:
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
        return True
    except OSError as err:
        if err.errno in (errno.EWOULDBLOCK, errno.EAGAIN):
            return False
        raise


def _rm_tree(path):
    """Cl7 / Op1: removes a garbage dir; another process may remove it too."""
    try:
        for name in os.listdir(path):
            try:
                os.unlink(os.path.join(path, name))
            except FileNotFoundError:
                pass
        os.rmdir(path)
    except FileNotFoundError:
        pass


class Shared:
    """What every actor sees: the parent dir and who holds the database."""

    def __init__(self, parent):
        self.parent = parent
        self.x = os.path.join(parent, "X.alopex")
        self.run = os.path.join(parent, "X.alopex.run")
        self.tmp = os.path.join(parent, "X.alopex.run.tmp")
        self.retire = os.path.join(parent, "X.alopex.run.retire")
        self.holders = {}     # actor -> "writer" | "reader"
        self.violation = None
        self.fds = set()

    def open(self, path, flags, mode=0o644):
        fd = os.open(path, flags, mode)
        self.fds.add(fd)
        return fd

    def close(self, fd):
        self.fds.discard(fd)
        os.close(fd)

    def close_all(self):
        for fd in list(self.fds):
            self.close(fd)

    def hold(self, actor, kind):
        self.holders[actor] = kind
        writers = [a for a, k in self.holders.items() if k == "writer"]
        readers = [a for a, k in self.holders.items() if k == "reader"]
        if len(writers) > 1 or (writers and readers):
            self.violation = f"held together: {sorted(self.holders.items())}"

    def drop(self, actor):
        self.holders.pop(actor, None)


# ---------------------------------------------------------------- r8 protocol

def root_lock(sh, fds):
    """Steps until the root lock is taken (blocks only on this lock)."""
    fd = sh.open(sh.parent, os.O_RDONLY)
    while not _try(fd, fcntl.LOCK_EX):
        yield BLOCKED
    fds["root"] = fd


def root_unlock(sh, fds):
    sh.close(fds.pop("root"))


def r8_open_writer(sh, name, out, make_run=True):
    fds = {}
    yield from root_lock(sh, fds)
    yield "root taken"
    if os.path.isdir(sh.run):
        fd = sh.open(os.path.join(sh.run, "LOCK"), os.O_RDWR)
        if not _try(fd, fcntl.LOCK_EX):
            sh.close(fd)
            root_unlock(sh, fds)
            out[name] = "Locked"
            return
        fds["db"] = fd          # no live writer: recover the work dir and go on
    else:
        fx = sh.open(sh.x, os.O_RDONLY)
        if not _try(fx, fcntl.LOCK_EX):
            sh.close(fx)
            root_unlock(sh, fds)
            out[name] = "Locked"
            return
        if os.path.isdir(sh.retire):
            _rm_tree(sh.retire)
        os.mkdir(sh.tmp)                                       # Op1
        fd = sh.open(os.path.join(sh.tmp, "LOCK"), os.O_RDWR | os.O_CREAT, 0o644)
        assert _try(fd, fcntl.LOCK_EX)                         # Op2: a new file
        yield "preparing dir"
        os.rename(sh.x, os.path.join(sh.tmp, "base.alopex"))  # Op4
        os.rename(sh.tmp, sh.run)                              # Op6
        sh.close(fx)
        fds["db"] = fd
    sh.hold(name, "writer")
    root_unlock(sh, fds)
    out[name] = "Opened"
    out[name + ".fds"] = fds
    yield "opened"


def r8_close(sh, name, out):
    fds = out[name + ".fds"]
    with open(os.path.join(sh.run, "close.tmp"), "w") as f:  # Cl2-Cl3
        f.write("X")
    yield "close.tmp"
    yield from root_lock(sh, fds)
    yield "root taken"
    os.rename(os.path.join(sh.run, "close.tmp"), sh.x)        # Cl4
    if os.path.isdir(sh.retire):
        _rm_tree(sh.retire)
    os.rename(sh.run, sh.retire)                               # Cl6
    sh.drop(name)
    root_unlock(sh, fds)
    yield "retired"
    _rm_tree(sh.retire)                                        # Cl7, outside the root lock
    yield "removed"
    sh.close(fds.pop("db"))                                    # Cl8: the LOCK file left with the dir
    out[name] = "Closed"


def r8_open_reader(sh, name, out):
    fds = {}
    yield from root_lock(sh, fds)
    yield "root taken"
    if os.path.isdir(sh.run) or os.path.isdir(sh.tmp):
        out[name] = "Locked or RecoveryRequired"
        root_unlock(sh, fds)
        return
    fd = sh.open(sh.x, os.O_RDONLY)
    if not _try(fd, fcntl.LOCK_SH):
        sh.close(fd)
        out[name] = "Locked"
        root_unlock(sh, fds)
        return
    sh.hold(name, "reader")
    root_unlock(sh, fds)
    yield "reading"
    sh.drop(name)
    sh.close(fd)
    out[name] = "Read"


# ---------------------------------------------------------------- r7 protocol (negative control)

def r7_open_writer(sh, name, out):
    path = os.path.join(sh.parent, "X.alopex.lock")
    fd = sh.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    yield "lock file opened"
    if not _try(fd, fcntl.LOCK_EX):
        sh.close(fd)
        out[name] = "Locked"
        return
    sh.hold(name, "writer")
    out[name] = "Opened"
    out[name + ".fds"] = {"db": fd}
    yield "opened"


def r7_close(sh, name, out):
    fds = out[name + ".fds"]
    sh.drop(name)                                              # the database is written out
    os.unlink(os.path.join(sh.parent, "X.alopex.lock"))       # r7 Cl8
    yield "lock file removed"
    sh.close(fds.pop("db"))
    out[name] = "Closed"


# ---------------------------------------------------------------- scheduler

def _setup(protocol, opened=True):
    parent = tempfile.mkdtemp(prefix="alopex-lock-")
    sh = Shared(parent)
    with open(sh.x, "w") as f:
        f.write("X")
    out = {}
    if not opened:
        return sh, out
    if protocol == "r8":
        for _ in r8_open_writer(sh, "A", out):
            pass
    else:
        for _ in r7_open_writer(sh, "A", out):
            pass
    return sh, out


ACTORS = {
    "r8": {"A": lambda sh, out: r8_close(sh, "A", out),
           "B": lambda sh, out: r8_open_writer(sh, "B", out),
           "C": lambda sh, out: r8_open_writer(sh, "C", out),
           "R": lambda sh, out: r8_open_reader(sh, "R", out)},
    "r7": {"A": lambda sh, out: r7_close(sh, "A", out),
           "B": lambda sh, out: r7_open_writer(sh, "B", out),
           "C": lambda sh, out: r7_open_writer(sh, "C", out)},
}


def run_schedule(protocol, names, schedule):
    opened = "A" in names
    """Runs one schedule (a list of actor names). Returns (result, violation,
    which actors could still step, whether every live actor is blocked)."""
    sh, out = _setup(protocol, opened)
    try:
        gens = {n: ACTORS[protocol][n](sh, out) for n in names}
        live = dict(gens)
        blocked = set()
        for n in schedule:
            if n not in live or n in blocked:
                raise ValueError(f"{n} cannot step in {schedule}")
            try:
                got = next(live[n])
            except StopIteration:
                del live[n]
                got = "done"
            if got == BLOCKED:
                blocked.add(n)
            else:
                blocked.clear()
            if sh.violation:
                return dict(out), sh.violation, [], False
        able = [n for n in live if n not in blocked]
        return ({k: v for k, v in out.items() if not k.endswith(".fds")},
                None, able, bool(live) and not able)
    finally:
        sh.close_all()
        shutil.rmtree(sh.parent, ignore_errors=True)


def explore(protocol, names, limit=200_000):
    """Every interleaving of the named actors. Returns (schedules, first
    violation as (message, schedule) or None, set of final results)."""
    todo = [[]]
    done, results = 0, set()
    while todo:
        sched = todo.pop()
        _, bad, able, stuck = run_schedule(protocol, names, sched)
        if bad:
            return done, (bad, sched), results
        if stuck:
            return done, ("every live actor waits: deadlock", sched), results
        if not able:
            res, _, _, _ = run_schedule(protocol, names, sched)
            results.add(tuple(sorted(res.items())))
            done += 1
            continue
        for n in able:
            todo.append(sched + [n])
        if done > limit:
            raise RuntimeError("too many schedules")
    return done, None, results


def main():
    for protocol, names in (("r8", "ABC"), ("r8", "ABR"), ("r8", "BCR"), ("r7", "ABC")):
        n, bad, results = explore(protocol, list(names))
        print(f"{protocol} {names}: {n} schedules, "
              f"{'no violation' if bad is None else bad}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
