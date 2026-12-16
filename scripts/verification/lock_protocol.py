#!/usr/bin/env python3
"""The r9 lock protocol of design/storage-layer-boundaries-design.md (section 5.7),
run with real flock(2) on a temporary directory.

Two locks:

* the root lock: flock on the parent directory, opened read-only. It is held
  only while a process looks at which root exists and renames or removes
  roots: Op1-Op6, Op7, Cl4-Cl7 (the close removes its retire dir before it
  lets go, so no later process can meet it), the export destination check and
  publish;
* the DB lock, held for as long as the database is open. While a work dir
  exists it is flock on X.alopex.run/LOCK, a file created inside the preparing
  dir and never unlinked: recovery's garbage scan (Rc7) keeps it and it leaves
  with the work dir. While no work dir exists it is flock on X.alopex itself,
  or, when only the v0.8 sidecar X.alopex.d exists, on that directory (shared
  for a reader, exclusive for a writer).

A DB lock is taken only under the root lock and always without blocking (a
taken lock means Locked). The only lock a process blocks on is the root lock,
and a holder of the root lock never waits for anything, so there is no
deadlock. A read-only open that finds a work dir tries LOCK shared: taken by a
writer means Locked, free means the work dir is left by a stopped process
(RecoveryRequired); it never reads the work dir.

flock locks belong to the open file description, so two open() calls in one
process conflict like two processes. Each actor below opens its own
descriptors; a crash closes every descriptor of the actor, as the kernel does
for a dead process. The scheduler runs every interleaving of the actors'
steps, each from a fresh directory, and checks that

* at no point two writers, or a writer and a reader, hold the same database;
* a close removes only the retire dir it made itself;
* recovery leaves LOCK in place;
* no schedule leaves every live actor waiting.

What is run is fixed by SCHEDULES: the actors and the initial directory of
each. It covers a close against writers and a reader, a writer that opens
and closes, a writer that dies between Cl4 and Cl6 and the writer that
recovers after it, and the v0.8 sidecar alone. A crash inside Op1-Op6 and the
recovery contents are checked by storage_boundaries_model.py, not here. Two
negative controls run in the same scheduler: r8 (Cl7 after the root lock is
released) removes the next close's retire dir (review r8 B1), and r7 (a lock
file beside the database, unlinked at close, no root lock) gives two writers
(review r7 B3).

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
    """Removes a garbage dir and everything in it (a name already gone is
    ignored)."""
    try:
        for name in os.listdir(path):
            sub = os.path.join(path, name)
            if os.path.isdir(sub) and not os.path.islink(sub):
                _rm_tree(sub)
            else:
                try:
                    os.unlink(sub)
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
        self.xd = os.path.join(parent, "X.alopex.d")
        self.run = os.path.join(parent, "X.alopex.run")
        self.tmp = os.path.join(parent, "X.alopex.run.tmp")
        self.retire = os.path.join(parent, "X.alopex.run.retire")
        self.holders = {}     # actor -> "writer" | "reader"
        self.violation = None
        self.fds = {}         # fd -> actor

    def open(self, actor, path, flags, mode=0o644):
        fd = os.open(path, flags, mode)
        self.fds[fd] = actor
        return fd

    def close(self, fd):
        self.fds.pop(fd, None)
        os.close(fd)

    def crash(self, actor):
        """The process dies: the kernel closes its descriptors."""
        for fd, who in list(self.fds.items()):
            if who == actor:
                self.close(fd)
        self.drop(actor)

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


# ---------------------------------------------------------------- r9 protocol

def root_lock(sh, name, fds):
    """Steps until the root lock is taken (blocks only on this lock)."""
    fd = sh.open(name, sh.parent, os.O_RDONLY)
    while not _try(fd, fcntl.LOCK_EX):
        yield BLOCKED
    fds["root"] = fd


def root_unlock(sh, fds):
    sh.close(fds.pop("root"))


def db_lock_target(sh):
    """Section 5.7: X when it exists, else the v0.8 sidecar dir."""
    return sh.x if os.path.exists(sh.x) else sh.xd


RC7_KEEP = {"LOCK", "base.alopex", "legacy.alopex.d"}


def open_writer(sh, name, out):
    fds = {}
    yield from root_lock(sh, name, fds)
    yield "root taken"
    _rm_tree(sh.retire)                                        # a found retire dir is garbage
    if os.path.isdir(sh.run):
        fd = sh.open(name, os.path.join(sh.run, "LOCK"), os.O_RDWR)
        if not _try(fd, fcntl.LOCK_EX):
            sh.close(fd)
            root_unlock(sh, fds)
            out[name] = "Locked"
            return
        fds["db"] = fd
        sh.hold(name, "writer")
        root_unlock(sh, fds)                                   # recovery runs outside the root lock
        yield "recovering"
        for n in sorted(os.listdir(sh.run)):                   # Rc7: LOCK is in the keep set
            if n not in RC7_KEEP:
                os.unlink(os.path.join(sh.run, n))
        if not os.path.exists(os.path.join(sh.run, "LOCK")):
            sh.violation = "recovery removed LOCK"
        yield "recovered"
        yield from root_lock(sh, name, fds)
        if os.path.exists(sh.x):
            os.unlink(sh.x)                                    # Op7
        root_unlock(sh, fds)
    else:
        fx = sh.open(name, db_lock_target(sh), os.O_RDONLY)
        if not _try(fx, fcntl.LOCK_EX):
            sh.close(fx)
            root_unlock(sh, fds)
            out[name] = "Locked"
            return
        os.mkdir(sh.tmp)                                       # Op1
        fd = sh.open(name, os.path.join(sh.tmp, "LOCK"), os.O_RDWR | os.O_CREAT, 0o644)
        assert _try(fd, fcntl.LOCK_EX)                         # Op2: a new file
        yield "preparing dir"
        if os.path.exists(sh.x):
            os.rename(sh.x, os.path.join(sh.tmp, "base.alopex"))      # Op4
        if os.path.isdir(sh.xd):
            os.rename(sh.xd, os.path.join(sh.tmp, "legacy.alopex.d"))  # Lg3
        os.rename(sh.tmp, sh.run)                              # Op6
        sh.close(fx)
        fds["db"] = fd
        sh.hold(name, "writer")
        root_unlock(sh, fds)
    out[name] = "Opened"
    out[name + ".fds"] = fds
    yield "opened"


def close(sh, name, out, cl7_under_root=True, crash_after_cl4=False):
    fds = out[name + ".fds"]
    with open(os.path.join(sh.run, "close.tmp"), "w") as f:  # Cl2-Cl3
        f.write("X")
    yield "close.tmp"
    yield from root_lock(sh, name, fds)
    yield "root taken"
    os.rename(os.path.join(sh.run, "close.tmp"), sh.x)        # Cl4
    if crash_after_cl4:
        sh.crash(name)
        out[name] = "Crashed"
        return
    _rm_tree(sh.retire)                                        # Cl6: a leftover retire dir first
    os.rename(sh.run, sh.retire)                               # Cl6
    mine = os.stat(sh.retire).st_ino
    sh.drop(name)
    if not cl7_under_root:
        root_unlock(sh, fds)
        yield "retired"
    if os.path.isdir(sh.retire) and os.stat(sh.retire).st_ino != mine:
        sh.violation = f"{name} removed a retire dir another close made"
    _rm_tree(sh.retire)                                        # Cl7
    if cl7_under_root:
        root_unlock(sh, fds)
    yield "removed"
    sh.close(fds.pop("db"))                                    # Cl8: the LOCK file left with the dir
    out[name] = "Closed"


def open_reader(sh, name, out):
    fds = {}
    yield from root_lock(sh, name, fds)
    yield "root taken"
    if os.path.isdir(sh.run):
        fd = sh.open(name, os.path.join(sh.run, "LOCK"), os.O_RDONLY)
        free = _try(fd, fcntl.LOCK_SH)
        sh.close(fd)
        out[name] = "RecoveryRequired" if free else "Locked"
        root_unlock(sh, fds)
        return
    if os.path.isdir(sh.tmp):
        out[name] = "RecoveryRequired"
        root_unlock(sh, fds)
        return
    fd = sh.open(name, db_lock_target(sh), os.O_RDONLY)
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


def writer_life(sh, name, out, **kw):
    """Opens, and when that succeeded, closes."""
    yield from open_writer(sh, name, out)
    if out.get(name) == "Opened":
        yield from close(sh, name, out, **kw)


# ---------------------------------------------------------------- r7 protocol (negative control)

def r7_open_writer(sh, name, out):
    path = os.path.join(sh.parent, "X.alopex.lock")
    fd = sh.open(name, path, os.O_RDWR | os.O_CREAT, 0o644)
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

def _init(sh, kind):
    if kind in ("x", "x-open"):
        with open(sh.x, "w") as f:
            f.write("X")
    else:                                   # "xd": the v0.8 sidecar alone
        os.mkdir(sh.xd)
        with open(os.path.join(sh.xd, "lsm.wal"), "w") as f:
            f.write("W")


ACTORS = {
    "r9": {"A": lambda sh, out: close(sh, "A", out),
           "B": lambda sh, out: writer_life(sh, "B", out),
           "C": lambda sh, out: open_writer(sh, "C", out),
           "K": lambda sh, out: writer_life(sh, "K", out, crash_after_cl4=True),
           "R": lambda sh, out: open_reader(sh, "R", out)},
    "r8": {"A": lambda sh, out: close(sh, "A", out, cl7_under_root=False),
           "B": lambda sh, out: writer_life(sh, "B", out, cl7_under_root=False),
           "C": lambda sh, out: open_writer(sh, "C", out),
           "R": lambda sh, out: open_reader(sh, "R", out)},
    "r7": {"A": lambda sh, out: r7_close(sh, "A", out),
           "B": lambda sh, out: r7_open_writer(sh, "B", out),
           "C": lambda sh, out: r7_open_writer(sh, "C", out)},
}

# (protocol, actors, initial directory). "x-open": A has the database open.
SCHEDULES = (
    ("r9", "ABC", "x-open"),   # a close against a writer life and a second writer
    ("r9", "ABR", "x-open"),   # a close against a writer life and a reader
    ("r9", "BCR", "x"),        # the closed file: a writer life, a writer, a reader
    ("r9", "KBR", "x"),        # a writer dies after Cl4; a writer recovers and closes
    ("r9", "BCR", "xd"),       # the v0.8 sidecar alone
)


def run_schedule(protocol, names, schedule, init="x-open"):
    """Runs one schedule (a list of actor names). Returns (result, violation,
    which actors could still step, whether every live actor is blocked)."""
    parent = tempfile.mkdtemp(prefix="alopex-lock-")
    sh = Shared(parent)
    out = {}
    try:
        _init(sh, init)
        if init == "x-open":
            opener = open_writer if protocol != "r7" else r7_open_writer
            for _ in opener(sh, "A", out):
                pass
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


def explore(protocol, names, init="x-open", limit=400_000):
    """Every interleaving of the named actors. Returns (schedules, first
    violation as (message, schedule) or None, set of final results)."""
    todo = [[]]
    done, results = 0, set()
    while todo:
        sched = todo.pop()
        res, bad, able, stuck = run_schedule(protocol, names, sched, init)
        if bad:
            return done, (bad, sched), results
        if stuck:
            return done, ("every live actor waits: deadlock", sched), results
        if not able:
            results.add(tuple(sorted(res.items())))
            done += 1
            continue
        for n in able:
            todo.append(sched + [n])
        if done > limit:
            raise RuntimeError("too many schedules")
    return done, None, results


def main():
    runs = list(SCHEDULES) + [("r8", "ABC", "x-open"), ("r7", "ABC", "x-open")]
    for protocol, names, init in runs:
        n, bad, _ = explore(protocol, list(names), init)
        print(f"{protocol} {names} from {init}: {n} schedules, "
              f"{'no violation' if bad is None else bad}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
