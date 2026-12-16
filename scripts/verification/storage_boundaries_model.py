#!/usr/bin/env python3
"""Small state model of the r8 rules in design/storage-layer-boundaries-design.md.

r8 takes recovery and versioning from the reference implementations
(fjall / lsm-tree, RocksDB; section 3.6.1 A1-A11) and adds three deviations
(D1-D3, section 3.6.2) and the root rule (section 3.3). The model checks the
deviations, the root rule, and the reference steps the deviations lean on:
the version persist with an atomic CURRENT replace and reused orphan version
ids (A1), recovery that makes the new WAL segment durable before the recovery
version (A6), and the ingest commit whose version install happens after the
WAL record (D3). Inside the work directory the database is a handful of files:
CURRENT, version files v<id>, WAL segments w<n>, SSTs s<n> / c<n>, the ingest
file f1, the moved base and legacy originals. Flush, WAL rotation while
running, deleting old version files while running (Vp5), locks (see
lock_protocol.py) and the record format inside one segment are not modelled.

Fault model (section 5.9): every file has the content a process reads
(volatile) and the content that survives power loss (durable). fsync makes the
content durable. Directory operations are visible at once and become durable
when every directory they touch has been synced; a rename across two
directories survives power loss whole or not at all (premise 2). K kills the
process and keeps everything. P keeps the durable state plus ANY subset of the
directory operations that are not yet durable (no order between them is
assumed, also inside one directory), and for each file any state between its
durable and its volatile content (a WAL keeps a prefix of its records, other
files may be torn). W makes one fsync fail: a file keeps its pages clean in
the cache so the content never reaches the disk; a directory keeps its
operations pending.

Run: python3 -B storage_boundaries_model.py [scenario ...]
"""

import itertools
import pickle
import sys
from collections import deque

TORN = "TORN"
PARENT = "P"
INF = 10 ** 9

RULES = (
    "ready_before_move",       # Op3: CURRENT durable before Op4 moves the base in
    "resume_sync",             # Op4: a found preparing dir is synced before the base moves in
    "atomic_current_replace",  # Vp3: CURRENT is replaced by one rename (A1)
    "reuse_orphan_version",    # Vp1: an orphan v<id> above CURRENT is overwritten (A1)
    "wal_before_version",      # Rc5: the new WAL segment is durable before the recovery version (A6)
    "installed_skips_file",    # Rc4: an installed ingest does not need its original file (D3)
    "legacy_wal_copied",       # Lg1: legacy WAL records after the checkpoint go into w1 (D2)
    "x_durable_first",         # Cl5: new X durable before Cl6 retires the work dir
    "retire_durable_first",    # Cl7: sync the parent before emptying a found retire dir
    "sync_before_publish",     # Cl3: sync close.tmp before Cl4 renames it to X
    "cl6_failure_fails",       # Cl6: a failed parent sync fails the close
    "close_waits_pins",        # Cl1: close waits for pinned exports and refuses new pins
    "ingest_durable_first",    # In2: ingest file name durable before the In4 record
    "export_sync",             # Ex3: sync the export file before Ex4/Ex5
    "export_bounded",          # Ex2: the export holds the records up to the pinned L only
    "dest_roots_checked",      # Ex4: no root of any kind exists at the destination
    "ro_refuses_run",          # read-only open refuses a work dir or a preparing dir
    "poison",                  # A9: a failed fsync is fatal, nothing is acknowledged
)
R8_RULES = frozenset(RULES)

# Labels the model prints. Each is a row id of the section 5.9 tables.
STEP_IDS = {
    "open": ("Op1", "Op2", "Op3", "Op4", "Op5", "Op6", "Op7"),
    "legacy": ("Lg1", "Lg2", "Lg3", "Lg4"),
    "recovery": ("Rc5", "Rc6", "Rc7"),
    "version": ("Vp1", "Vp2", "Vp3", "Vp4"),
    "commit": ("Tx2", "Tx3"),
    "ingest": ("In2", "In4", "In6"),
    "compaction": ("Cp2", "Cp5"),
    "close": ("Cl1", "Cl2", "Cl3", "Cl4", "Cl5", "Cl6", "Cl7", "Cl8"),
    "export": ("Ex1", "Ex2", "Ex3", "Ex4", "Ex5", "Ex6"),
}
ALL_STEPS = frozenset(s for steps in STEP_IDS.values() for s in steps)
# Rows that contain an fsync of a file or a directory, so W is injected there too.
SYNC_STEPS = frozenset({"Op2", "Op3", "Lg1", "Lg2", "Rc5", "Rc6", "Vp1", "Vp2",
                        "Tx3", "In2", "In4", "Cp2", "Cl3", "Cl6", "Ex3", "Ex5"})
# Labels that are not rows: the model's own bookkeeping.
AUTO_LABELS = ("", "open-done", "reopen", "RO")

INVARIANTS = (
    "acked_visible",        # (1) every acknowledged commit and ingest is visible
    "ingest_complete",      # (2) an ingest record never names a missing file
    "recovery_succeeds",    # (3) open never fails from a state the rules produce
    "export_complete",      # (4) a reported export holds the pinned rows, no later ones
    "close_leaves_x",       # (5) after close only X (and export names) remain
    "close_final",          # (6) after a reported close the root is X, not a work dir
    "export_reads_pinned",  # (7) an export finds the version and WAL it pinned
    "dest_single_root",     # (8) the export never adds a second root beside another DB
    "ro_observed_durable",  # (9) what a read-only open returned survives the next open
)


class RecoveryError(Exception):
    def __init__(self, kind, detail=""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind
        self.detail = detail


# ---------------------------------------------------------------- invariants
# One function each, so a test can feed each a bad input (negative control).

def inv_acked_visible(acked, rows):
    missing = sorted(set(acked) - set(rows))
    return f"acknowledged {missing} not visible" if missing else None


def inv_ingest_complete(error):
    if error is not None and error.kind == "IngestMissing":
        return f"ingest record without its file ({error.detail})"
    return None


def inv_recovery_succeeds(error):
    if error is not None and error.kind != "IngestMissing":
        return f"open failed: {error}"
    return None


def inv_export_complete(expected, dest_content):
    """expected = (rows acknowledged at the pin, rows visible at the pin, export id)."""
    if expected is None:
        return None
    acked, visible, eid = expected
    ok = (isinstance(dest_content, tuple) and len(dest_content) == 5 and
          dest_content[:3] == ("X", "E", None) and dest_content[4] == eid and
          set(acked) <= set(dest_content[3]) <= set(visible))
    return None if ok else f"export reported done but the destination is {dest_content!r}"


def inv_close_leaves_x(names, x_content, acked):
    extra = sorted(set(names) - {"X", "dest", "dtmp", "dest.run"})
    if extra:
        return f"after close the parent still holds {extra}"
    if not (isinstance(x_content, tuple) and x_content[0] == "X"):
        return f"after close X is {x_content!r}"
    return inv_acked_visible(acked, x_content[3])


def inv_close_final(close_ok, names):
    if close_ok and "run" in names:
        return "close reported success but the work dir is still the root"
    return None


def inv_export_reads_pinned(missing):
    return f"export could not read what it pinned ({missing})" if missing else None


def inv_dest_single_root(names):
    if "dest" in names and "dest.run" in names:
        return "the export put a closed file beside an open work dir"
    return None


def inv_ro_observed_durable(observed, rows):
    lost = sorted(set(observed) - set(rows))
    return f"a read-only open returned {lost}, which the next open does not have" if lost else None


# ---------------------------------------------------------------- disk

def new_disk():
    return {"dirs": {PARENT: {}}, "pend": [], "files": {}, "next": 0}


def _new_id(disk, prefix):
    disk["next"] += 1
    return f"{prefix}{disk['next']}"


def _apply(dirs, op):
    kind = op["k"]
    if kind == "link":
        dirs[op["d"]][op["n"]] = op["o"]
    elif kind == "unlink":
        if dirs[op["d"]].get(op["n"]) == op["o"]:
            del dirs[op["d"]][op["n"]]
    else:
        if dirs[op["d1"]].get(op["n1"]) == op["o"]:
            del dirs[op["d1"]][op["n1"]]
        dirs[op["d2"]][op["n2"]] = op["o"]


def _touch(op):
    if op["k"] == "rename":
        return (op["d1"],) if op["d1"] == op["d2"] else (op["d1"], op["d2"])
    return (op["d"],)


def vdirs(disk):
    dirs = {d: dict(m) for d, m in disk["dirs"].items()}
    for op in disk["pend"]:
        _apply(dirs, op)
    return dirs


def lookup(disk, d, name):
    if d is None:
        return None
    return vdirs(disk).get(d, {}).get(name)


def d_create(disk, d, name, content, overwrite=False):
    """Creates a file. With overwrite, an existing name is truncated and
    rewritten in place (File::create): its durable content stays until fsync."""
    old = lookup(disk, d, name)
    if old is not None and overwrite and old in disk["files"]:
        disk["files"][old].update(vol=content, lost=False)
        return old
    oid = _new_id(disk, "f")
    disk["files"][oid] = {"dur": None, "vol": content, "lost": False}
    disk["pend"].append({"k": "link", "d": d, "n": name, "o": oid, "s": []})
    return oid


def d_mkdir(disk, d, name):
    oid = _new_id(disk, "d")
    disk["dirs"][oid] = {}
    disk["pend"].append({"k": "link", "d": d, "n": name, "o": oid, "s": []})
    return oid


def d_append(disk, oid, record):
    disk["files"][oid]["vol"] = (disk["files"][oid]["vol"] or ()) + (record,)


def d_fsync(disk, oid, fail=False):
    f = disk["files"][oid]
    if fail:
        f["lost"] = True
        return False
    if not f["lost"]:
        f["dur"] = f["vol"]
    return True


def d_rename(disk, d1, n1, d2, n2, replace=False):
    """rename(2). Without replace it fails when the destination exists (section 5.8)."""
    view = vdirs(disk)
    if n2 in view[d2] and not replace:
        return False
    disk["pend"].append({"k": "rename", "d1": d1, "n1": n1, "d2": d2, "n2": n2,
                         "o": view[d1][n1], "s": []})
    return True


def d_link(disk, d1, n1, d2, n2):
    view = vdirs(disk)
    if n2 in view[d2]:
        return False
    disk["pend"].append({"k": "link", "d": d2, "n": n2, "o": view[d1][n1], "s": []})
    return True


def d_unlink(disk, d, name):
    oid = vdirs(disk)[d][name]
    disk["pend"].append({"k": "unlink", "d": d, "n": name, "o": oid, "s": []})


def d_dsync(disk, d, fail=False):
    if fail:
        return False
    for op in disk["pend"]:
        if d in _touch(op) and d not in op["s"]:
            op["s"].append(d)
    keep = []
    for op in disk["pend"]:
        if set(_touch(op)) <= set(op["s"]):
            _apply(disk["dirs"], op)
        else:
            keep.append(op)
    disk["pend"] = keep
    return True


def _reachable(dirs):
    seen, todo = set(), [PARENT]
    while todo:
        d = todo.pop()
        if d in seen:
            continue
        seen.add(d)
        for oid in dirs.get(d, {}).values():
            if oid in dirs:
                todo.append(oid)
            else:
                seen.add(oid)
    return seen


def _names(disk):
    """oid -> path for labels."""
    out = {PARENT: "P"}
    for dirs in (disk["dirs"], vdirs(disk)):
        todo = [PARENT]
        while todo:
            d = todo.pop()
            for name, oid in sorted(dirs.get(d, {}).items()):
                if oid not in out:
                    out[oid] = name if d == PARENT else f"{out[d]}/{name}"
                    if oid in dirs:
                        todo.append(oid)
    return out


def _op_text(op, names):
    if op["k"] == "rename":
        return f"{names.get(op['d1'], '?')}:{op['n1']}>{names.get(op['d2'], '?')}:{op['n2']}"
    return f"{'+' if op['k'] == 'link' else '-'}{names.get(op['d'], '?')}:{op['n']}"


def _is_wal(content):
    return isinstance(content, tuple) and (content == () or isinstance(content[0], tuple))


def power_loss(disk):
    """Every state P can leave, as (label, disk). Any subset of the pending
    directory operations survives (section 13.7, r8)."""
    pend = disk["pend"]
    names = _names(disk)
    out = []
    for mask in range(1 << len(pend)):
        kept = [bool(mask >> i & 1) for i in range(len(pend))]
        dirs = {d: dict(m) for d, m in disk["dirs"].items()}
        for i, op in enumerate(pend):
            if kept[i]:
                _apply(dirs, op)
        live = _reachable(dirs)
        lost_ops = [_op_text(op, names) for i, op in enumerate(pend) if not kept[i]]
        choices = []
        for oid in sorted(f for f in disk["files"] if f in live):
            f = disk["files"][oid]
            if f["dur"] == f["vol"] or f["lost"]:
                continue
            if _is_wal(f["vol"]) and (f["dur"] is None or _is_wal(f["dur"])):
                start = len(f["dur"]) if f["dur"] else 0
                opts = ([None] if f["dur"] is None else []) + \
                    [f["vol"][:k] for k in range(start, len(f["vol"]) + 1)]
            else:
                opts = [f["dur"], f["vol"], TORN]
            choices.append((oid, opts))
        for combo in itertools.product(*[opts for _, opts in choices]):
            files = {oid: {"dur": f["dur"], "vol": f["dur"], "lost": False}
                     for oid, f in disk["files"].items() if oid in live}
            text = []
            for (oid, _), val in zip(choices, combo):
                files[oid]["dur"] = files[oid]["vol"] = val
                if val != disk["files"][oid]["dur"]:
                    what = (f"{len(val)} records" if _is_wal(val) else
                            "torn" if val == TORN else "written" if val is not None else "empty")
                    text.append(f"{names.get(oid, oid)} {what}")
            nd = {"dirs": {d: m for d, m in dirs.items() if d in live},
                  "pend": [], "files": files, "next": disk["next"]}
            label = "P"
            if lost_ops:
                label += "[lost " + ", ".join(lost_ops) + "]"
            if text:
                label += "[" + ", ".join(text) + "]"
            out.append((label, nd))
    return out


def normalize(disk):
    """Renames objects in a canonical order and drops unreachable ones."""
    order = []

    def visit(dirs, d):
        for name in sorted(dirs.get(d, {})):
            oid = dirs[d][name]
            if oid not in order:
                order.append(oid)
                if oid in dirs:
                    visit(dirs, oid)

    visit(disk["dirs"], PARENT)
    visit(vdirs(disk), PARENT)
    for op in disk["pend"]:
        for key in ("o", "d", "d1", "d2"):
            if key in op and op[key] != PARENT and op[key] not in order:
                order.append(op[key])
                if op[key] in disk["dirs"]:
                    visit(disk["dirs"], op[key])
    ren = {PARENT: PARENT}
    for i, oid in enumerate(order):
        ren[oid] = ("d" if oid in disk["dirs"] else "f") + str(i)
    out = {"dirs": {}, "pend": [], "files": {}, "next": len(order)}
    for d, m in disk["dirs"].items():
        if d in ren:
            out["dirs"][ren[d]] = {n: ren[o] for n, o in m.items() if o in ren}
    for oid, f in disk["files"].items():
        if oid in ren:
            out["files"][ren[oid]] = dict(f)
    for op in disk["pend"]:
        nop = dict(op)
        for key in ("o", "d", "d1", "d2"):
            if key in nop:
                nop[key] = ren[nop[key]]
        nop["s"] = sorted(ren[d] for d in op["s"])
        out["pend"].append(nop)
    return out


def freeze(x):
    if isinstance(x, dict):
        return tuple(sorted((k, freeze(v)) for k, v in x.items()))
    if isinstance(x, (list, tuple)):
        return tuple(freeze(v) for v in x)
    return x


def clone(x):
    return pickle.loads(pickle.dumps(x, pickle.HIGHEST_PROTOCOL))


# ---------------------------------------------------------------- reading

def read(disk, d, name):
    oid = lookup(disk, d, name)
    if oid is None:
        return None
    if oid in disk["dirs"]:
        return "DIR"
    return disk["files"][oid]["vol"]


def child(disk, name):
    return lookup(disk, PARENT, name)


def valid_db_file(content):
    return isinstance(content, tuple) and len(content) >= 4 and content[0] in ("X", "X8")


def rows_of(ident):
    """Rows held by a moved original: a single file (X / X8) or a legacy dir."""
    if ident[0] == "L":
        return set(ident[1])
    return set(ident[3])


def read_version(disk, d):
    """Rc1 (A1): CURRENT names a version file whose content carries the same id."""
    cur = read(disk, d, "CURRENT")
    if not (isinstance(cur, tuple) and len(cur) == 2 and cur[0] == "CUR"):
        raise RecoveryError("NoCurrent", repr(cur))
    ver = read(disk, d, f"v{cur[1]}")
    if not (isinstance(ver, tuple) and ver[0] == "V" and ver[1] == cur[1]):
        raise RecoveryError("BadVersion", f"v{cur[1]} is {ver!r}")
    return ver


def tmp_complete(disk):
    try:
        read_version(disk, child(disk, "tmp"))
        return True
    except RecoveryError:
        return False


def _segments(names):
    return sorted(int(n[1:]) for n in names if n[0] == "w" and n[1:].isdigit())


def wal_records(disk, d, floor):
    """Rc2: the records of the segments from floor on. A segment whose header
    is not complete counts as empty only when no later segment has records."""
    live = [n for n in _segments(vdirs(disk)[d]) if n >= floor]
    if not live:
        raise RecoveryError("MissingWal", f"no segment from w{floor}")
    recs, hole = [], None
    for n in live:
        c = read(disk, d, f"w{n}")
        if c is None:
            hole = hole or n
            continue
        if not _is_wal(c):
            raise RecoveryError("CorruptWal", f"w{n} is {c!r}")
        if c and hole is not None:
            raise RecoveryError("CorruptWal", f"w{hole} has no header but w{n} has records")
        recs.extend(c)
    return live, recs


def recover(disk, rules):
    """Rc1-Rc4 on the work dir. Returns the result or raises RecoveryError."""
    run = child(disk, "run")
    ver = read_version(disk, run)
    _, vid, run_id, origin, files, floor, flushed, maxing = ver
    rows = set()
    for name, ident in zip(("base", "legacy"), origin):
        if ident is None:
            continue
        got = read(disk, run, name)
        if got != ident:
            raise RecoveryError("MissingFile", f"{name} is {got!r}")
        rows |= rows_of(ident)
    for name, content in files:
        got = read(disk, run, name)
        if got != content:
            raise RecoveryError("MissingFile", f"{name} is {got!r}")
        rows |= set(content[1])
    _, recs = wal_records(disk, run, floor)
    replay, expect = [], flushed + 1
    for r in recs:
        if r[1] <= flushed:
            continue
        if r[1] != expect:
            raise RecoveryError("CorruptWal", f"record {r[1]} where {expect} was due")
        replay.append(r)
        expect += 1
    last = expect - 1
    if maxing > flushed and last < maxing:
        raise RecoveryError("TailBelowIngest",
                            f"WAL ends at {last}, an ingest at {maxing} is installed")
    new_files, new_rows = list(files), set()
    for r in replay:
        if r[0] == "row":
            new_rows.add(r[2])
            continue
        _, lsn, fname, frows, urows = r
        new_rows |= set(urows)
        if lsn > maxing:
            if read(disk, run, fname) != ("F", frows):
                raise RecoveryError("IngestMissing", fname)
            new_files.append((fname, ("F", frows)))
            rows |= set(frows)
            maxing = lsn
        elif "installed_skips_file" not in rules:
            if read(disk, run, fname) != ("F", frows):
                raise RecoveryError("MissingFile", f"{fname} of the installed ingest {lsn}")
    x = read(disk, PARENT, "X")
    if x is not None and not (isinstance(x, tuple) and x[0] == "X" and x[1] == "U" and x[2] == run_id):
        raise RecoveryError("AmbiguousRun", f"X beside the work dir is {x!r}")
    segs = _segments(vdirs(disk)[run])
    m = segs[-1] + 1
    sst = None
    if new_rows:
        sst = (f"s{m}", ("S", tuple(sorted(new_rows))))
        new_files.append(sst)
    new_ver = ("V", vid + 1, run_id, origin, tuple(sorted(new_files)), m, last, maxing)
    return {"rows": tuple(sorted(rows | new_rows)), "ver": new_ver, "m": m, "sst": sst,
            "run_id": run_id, "last": last}


def build_rows(disk, d, ver, upto):
    """Ex2 / Cl2: rows of a pinned version plus its WAL records up to `upto`,
    read from the disk. Returns (rows, missing)."""
    if d is None:
        return None, "the work dir"
    _, vid, _, origin, files, floor, flushed, maxing = ver
    rows = set()
    for name, ident in zip(("base", "legacy"), origin):
        if ident is not None:
            if read(disk, d, name) != ident:
                return None, name
            rows |= rows_of(ident)
    for name, content in files:
        if read(disk, d, name) != content:
            return None, name
        rows |= set(content[1])
    try:
        _, recs = wal_records(disk, d, floor)
    except RecoveryError as err:
        return None, str(err)
    for r in recs:
        if r[1] <= flushed or r[1] > upto:
            continue
        if r[0] == "row":
            rows.add(r[2])
        else:
            rows |= set(r[4])
            if r[1] > maxing:
                rows |= set(r[3])
    return tuple(sorted(rows)), None


# ---------------------------------------------------------------- scenarios

def _init(files, dirs=()):
    disk = new_disk()
    for name, content in files:
        d_fsync(disk, d_create(disk, PARENT, name, content))
    for name in dirs:
        d_mkdir(disk, PARENT, name)
    d_dsync(disk, PARENT)
    return disk


X0 = ("X", "U", "Rold", ("a",))
X8 = ("X8", "U", None, ("a",))
XD = ("L", ("b",), (("row", "c"),))   # v0.8 sidecar: one SST row and one WAL record after the checkpoint


def init_single():
    return _init([("X", X0)])


def init_legacy():
    return _init([("X", X8), ("Xd", XD)])


def init_legacy_d_only():
    return _init([("Xd", XD)])


def init_dest_busy():
    return _init([("X", X0)], dirs=("dest.run",))


# name: (initial disk, expected rows, actors per process life, reopen after close,
#        K/P budget, W budget, options, what it checks)
# The expected rows are written here by hand, independent of the code that builds the disk.
SCENARIOS = {
    "open-close": (init_single, ("a",), [("writer", "closer")], False, 2, 0, (),
                   "D1: Op1-Op7, recovery Rc5-Rc7 and Vp1-Vp4, Cl1-Cl8 and the root rule"),
    "close-reopen": (init_single, ("a",), [("writer", "closer"), ("closer",)], True, 1, 0, (),
                     "D1: open and close again the file the first close wrote"),
    "legacy": (init_legacy, ("a", "b", "c"), [("closer",)], False, 2, 1, (),
               "D2: the v0.8 X and X.d with a WAL-only row (Lg1-Lg4), then close"),
    "legacy-d-only": (init_legacy_d_only, ("b", "c"), [("closer",)], False, 2, 0, (),
                      "D2: a v0.8 sidecar without a single file"),
    "ingest": (init_single, ("a",), [("ingester",), ("closer",)], False, 2, 1, (),
               "D3: In2, In4, In5 (Vp1-Vp4), In6, then close"),
    "ingest-compact": (init_single, ("a",), [("ingester", "compactor")], False, 1, 1, (),
                       "D3: an installed ingest whose file a compaction replaced"),
    "export": (init_single, ("a",), [("writer", "exporter", "closer")], False, 1, 1, (),
               "A11 with the D1 file: Ex1-Ex6 beside a commit and close"),
    "export-busy": (init_dest_busy, ("a",), [("exporter",)], False, 1, 0, (),
                    "D1: the export destination already has an open work dir"),
    "export-link": (init_single, ("a",), [("writer", "exporter")], False, 1, 1, ("link",),
                    "D1: Ex4 by link and unlink where no-replace rename is missing"),
    "wbfail": (init_single, ("a",), [("writer",), ("writer", "closer")], False, 2, 1, ("ro",),
               "A9: a failed fsync, a read-only open, a restart, commits and close"),
}

# Rule switched off -> (scenario, invariant its counterexample breaks)
RULE_CHECKS = {
    "ready_before_move": ("open-close", "recovery_succeeds"),
    "resume_sync": ("open-close", "recovery_succeeds"),
    "atomic_current_replace": ("open-close", "recovery_succeeds"),
    "reuse_orphan_version": ("open-close", "recovery_succeeds"),
    "wal_before_version": ("open-close", "recovery_succeeds"),
    "x_durable_first": ("open-close", "recovery_succeeds"),
    "retire_durable_first": ("open-close", "recovery_succeeds"),
    "sync_before_publish": ("open-close", "recovery_succeeds"),
    "legacy_wal_copied": ("legacy", "acked_visible"),
    "ingest_durable_first": ("ingest", "ingest_complete"),
    "installed_skips_file": ("ingest-compact", "recovery_succeeds"),
    "export_sync": ("export", "export_complete"),
    "export_bounded": ("export", "export_complete"),
    "close_waits_pins": ("export", "export_reads_pinned"),
    "dest_roots_checked": ("export-busy", "dest_single_root"),
    "cl6_failure_fails": ("wbfail", "close_final"),
    "poison": ("wbfail", "acked_visible"),
    "ro_refuses_run": ("wbfail", "ro_observed_durable"),
}


def new_proc(life, ro=False):
    return {"phase": "ro" if ro else "open", "life": life, "o": {}, "acts": {}, "jobs": {},
            "vis": (), "poison": False, "run_id": None, "ver": None, "seg": None,
            "lsn": 0, "applied": 0, "closing": False, "pin": None}


def initial_state(name):
    sc = SCENARIOS[name]
    return {"disk": normalize(sc[0]()),
            "proc": new_proc(0),
            "ghost": {"acked": tuple(sorted(sc[1])), "observed": (), "export": None,
                      "outcome": None, "close_ok": False, "bad": None, "crash": 0, "w": 0}}


def stop(s):
    s["proc"]["phase"] = "stop"


def create_synced(s, d, name, content, fail, sync=True):
    oid = d_create(s["disk"], d, name, content, overwrite=True)
    if not sync:
        return True
    return d_fsync(s["disk"], oid, fail)


# ---------------------------------------------------------------- version persist (A1)

def vp_step(st, rules, job, on_done):
    """Vp1-Vp4 for the version in proc.jobs[job]. Returns (label, has_fsync, fn)."""
    j = st["proc"]["jobs"][job]
    pc, ver = j["pc"], j["ver"]
    vname = f"v{ver[1]}"

    def run(s):
        return child(s["disk"], "run")

    def to(s, n):
        s["proc"]["jobs"][job]["pc"] = n

    if pc == 0:
        if "reuse_orphan_version" not in rules and lookup(st["disk"], run(st), vname) is not None:
            raise RecoveryError("VersionNameTaken", vname)

        def fn(s, fail):
            if create_synced(s, run(s), vname, ver, fail):
                to(s, 1)
            else:
                stop(s)
        return "Vp1", True, fn
    if pc == 1:
        return "Vp1", False, lambda s, f: (d_dsync(s["disk"], run(s)), to(s, 2))
    if pc == 2:
        def fn(s, fail):
            if create_synced(s, run(s), "cur.tmp", ("CUR", ver[1]), fail):
                to(s, 3)
            else:
                stop(s)
        return "Vp2", True, fn
    if pc == 3:
        if "atomic_current_replace" in rules:
            return "Vp3", False, lambda s, f: (d_rename(s["disk"], run(s), "cur.tmp", run(s), "CURRENT",
                                                        replace=True), to(s, 5))
        return "Vp3", False, lambda s, f: (d_unlink(s["disk"], run(s), "CURRENT"), to(s, 4))
    if pc == 4:
        return "Vp3", False, lambda s, f: (d_rename(s["disk"], run(s), "cur.tmp", run(s), "CURRENT"),
                                           to(s, 5))

    def fn(s, fail):
        d_dsync(s["disk"], run(s))
        del s["proc"]["jobs"][job]
        s["proc"]["ver"] = ver
        on_done(s)
    return "Vp4", False, fn


# ---------------------------------------------------------------- open (root rule)

def opener_step(st, rules):
    """Next step of the open. Returns (label, has_fsync, fn(state, fail)),
    None when open is done, or raises RecoveryError."""
    disk, o = st["disk"], st["proc"]["o"]
    P = PARENT

    if o.get("need_psync"):
        def fn(s, fail):
            d_dsync(s["disk"], P)
            s["proc"]["o"]["need_psync"] = None
        return o["need_psync"], False, fn

    if o.get("creating"):
        return create_step(st, rules)

    if o.get("rq") is not None:
        return recovery_step(st, rules)

    names = vdirs(disk)[P]

    # The retire name is always garbage (section 3.3, Cl7).
    if "retire" in names:
        if "retire_durable_first" in rules and not o.get("rs"):
            def fn(s, fail):
                d_dsync(s["disk"], P)
                s["proc"]["o"]["rs"] = True
            return "Cl7", False, fn
        inner = sorted(vdirs(disk)[names["retire"]])
        if inner:
            def fn(s, fail, inner=inner):
                for n in inner:
                    d_unlink(s["disk"], child(s["disk"], "retire"), n)
            return "Cl7", False, fn

        def fn(s, fail):
            d_unlink(s["disk"], P, "retire")
            s["proc"]["o"].update(rs=False, need_psync="Cl7")
        return "Cl7", False, fn

    x = read(disk, P, "X")
    if "Xd" in names and isinstance(x, tuple) and x and x[0] == "X":
        raise RecoveryError("AmbiguousLegacy")

    # A work dir is always the root.
    if "run" in names:
        if "tmp" in names:
            raise RecoveryError("AmbiguousRun", "work dir and preparing dir")
        if not o.get("rec"):
            res = recover(disk, rules)
            order = (["rc5a", "rc5b"] if "wal_before_version" in rules else []) + \
                (["rc6a", "rc6b"] if res["sst"] else []) + ["vp"] + \
                ([] if "wal_before_version" in rules else ["rc5a", "rc5b"]) + ["rc7a", "rc7b"]

            def fn(s, fail, res=res, order=order):
                s["proc"]["o"].update(rq=order, res=res)
            return "", False, fn
        if "X" in names:  # Op7: a close output written before Cl6
            def fn(s, fail):
                d_unlink(s["disk"], P, "X")
                s["proc"]["o"]["need_psync"] = "Op7"
            return "Op7", False, fn
        return None

    if "tmp" in names:
        tmp = names["tmp"]
        if tmp_complete(disk):
            v1 = read_version(disk, tmp)
            legacy = v1[3][1] is not None
            if "resume_sync" in rules and not o.get("tsync"):
                def fn(s, fail):
                    d_dsync(s["disk"], child(s["disk"], "tmp"))
                    s["proc"]["o"]["tsync"] = True
                return ("Lg3" if legacy else "Op4"), False, fn
            inner = vdirs(disk)[tmp]
            for outer, inside, ident in (("X", "base", v1[3][0]), ("Xd", "legacy", v1[3][1])):
                if ident is None or inside in inner:
                    continue
                if outer not in names:
                    raise RecoveryError("MissingBase", outer)
                if read(disk, P, outer) != ident:
                    raise RecoveryError("AmbiguousRun", f"{outer} differs from v1")

                def fn(s, fail, outer=outer, inside=inside):
                    d_rename(s["disk"], P, outer, child(s["disk"], "tmp"), inside)
                return ("Lg3" if legacy else "Op4"), False, fn
            lab5, lab6 = ("Lg4", "Lg4") if legacy else ("Op5", "Op6")
            if not o.get("s5a"):
                def fn(s, fail):
                    d_dsync(s["disk"], child(s["disk"], "tmp"))
                    s["proc"]["o"]["s5a"] = True
                return lab5, False, fn
            if not o.get("s5b"):
                def fn(s, fail):
                    d_dsync(s["disk"], P)
                    s["proc"]["o"]["s5b"] = True
                return lab5, False, fn

            def fn(s, fail):
                d_rename(s["disk"], P, "tmp", P, "run")
                s["proc"]["o"].update(need_psync=lab6, s5a=False, s5b=False, tsync=False)
            return lab6, False, fn
        # Not complete: garbage while the original is still outside (Op1 clears it).
        if "X" not in names and "Xd" not in names:
            raise RecoveryError("MissingBase", "incomplete preparing dir and no original outside")
        inner = sorted(vdirs(disk)[tmp])
        if inner:
            def fn(s, fail, inner=inner):
                for n in inner:
                    d_unlink(s["disk"], child(s["disk"], "tmp"), n)
            return "Op1", False, fn

        def fn(s, fail):
            d_unlink(s["disk"], P, "tmp")
            s["proc"]["o"]["need_psync"] = "Op1"
        return "Op1", False, fn

    if "X" in names or "Xd" in names:
        if "X" in names and not valid_db_file(x):
            raise RecoveryError("Unreadable", f"X is {x!r}")
        xd = read(disk, P, "Xd") if "Xd" in names else None
        if "Xd" in names and not (isinstance(xd, tuple) and xd[0] == "L"):
            raise RecoveryError("Unreadable", f"X.d is {xd!r}")
        life = st["proc"]["life"]

        def fn(s, fail, x=x, xd=xd, life=life):
            run_id = f"R{life}"
            recs = ()
            if xd is not None and "legacy_wal_copied" in rules:
                recs = tuple(("row", i + 1, r[1]) for i, r in enumerate(xd[2]))
            v1 = ("V", 1, run_id, (x, xd), (), 1, 0, 0)
            s["proc"]["o"].update(creating=True, cs=0, legacy=xd is not None, v1=v1, w1=recs)
            s["ghost"]["close_ok"] = False
        return "", False, fn

    raise RecoveryError("NoDatabase")


def create_step(st, rules):
    """Op1-Op3 (Lg1-Lg2): make the preparing dir complete."""
    o = st["proc"]["o"]
    cs = o["cs"]
    lg = o["legacy"]
    l1, l2, l3 = ("Lg1", "Lg1", "Lg2") if lg else ("Op1", "Op2", "Op3")
    P = PARENT
    strict = "ready_before_move" in rules

    def nxt(s, step=1):
        s["proc"]["o"]["cs"] = cs + step

    def tmp(s):
        return child(s["disk"], "tmp")

    def make(name, content, sync=True):
        def fn(s, fail):
            if create_synced(s, tmp(s), name, content, fail, sync):
                nxt(s)
            else:
                stop(s)
        return fn

    if cs == 0:
        return l1, False, lambda s, f: (d_mkdir(s["disk"], P, "tmp"), nxt(s))
    if cs == 1:
        return l1, False, lambda s, f: (d_dsync(s["disk"], P), nxt(s))
    if cs == 2:
        return l2, True, make("w1", o["w1"])
    if cs == 3:
        return l2, True, make("v1", o["v1"])
    if cs == 4:
        return l2, False, lambda s, f: (d_dsync(s["disk"], tmp(s)), nxt(s))
    if cs == 5:
        return l3, strict, make("cur.tmp", ("CUR", 1), strict)
    if cs == 6:
        return l3, False, lambda s, f: (d_rename(s["disk"], tmp(s), "cur.tmp", tmp(s), "CURRENT"),
                                        nxt(s, 1 if strict else 2))
    if cs == 7:
        return l3, False, lambda s, f: (d_dsync(s["disk"], tmp(s)), nxt(s))

    def done(s, fail):
        s["proc"]["o"].update(creating=False, tsync=True)
    return "", False, done


def recovery_step(st, rules):
    """Rc5-Rc7 and the recovery version Vp1-Vp4 (A6: new WAL segment before the version)."""
    o = st["proc"]["o"]
    res = o["res"]
    stage = o["rq"][0]

    def run(s):
        return child(s["disk"], "run")

    def pop(s):
        s["proc"]["o"]["rq"] = s["proc"]["o"]["rq"][1:]

    if stage == "rc5a":
        def fn(s, fail):
            if create_synced(s, run(s), f"w{res['m']}", (), fail):
                pop(s)
            else:
                stop(s)
        return "Rc5", True, fn
    if stage == "rc5b":
        return "Rc5", False, lambda s, f: (d_dsync(s["disk"], run(s)), pop(s))
    if stage == "rc6a":
        def fn(s, fail):
            if create_synced(s, run(s), res["sst"][0], res["sst"][1], fail):
                pop(s)
            else:
                stop(s)
        return "Rc6", True, fn
    if stage == "rc6b":
        return "Rc6", False, lambda s, f: (d_dsync(s["disk"], run(s)), pop(s))
    if stage == "vp":
        if "rec" not in st["proc"]["jobs"]:
            def fn(s, fail):
                s["proc"]["jobs"]["rec"] = {"pc": 0, "ver": res["ver"]}
            return "", False, fn
        return vp_step(st, rules, "rec", pop)
    if stage == "rc7a":
        ver = res["ver"]
        keep = {"CURRENT", f"v{ver[1]}", "base", "legacy", f"w{ver[5]}"} | {n for n, _ in ver[4]}
        garbage = sorted(set(vdirs(st["disk"])[run(st)]) - keep)
        if not garbage:
            return "", False, lambda s, f: pop(s)

        def fn(s, fail):
            for n in garbage:
                d_unlink(s["disk"], run(s), n)
            pop(s)
        return "Rc7", False, fn

    def fn(s, fail):
        d_dsync(s["disk"], run(s))
        p = s["proc"]
        p["o"].update(rq=None, rec=True)
        p["vis"] = res["rows"]
        p["run_id"] = res["run_id"]
        p["seg"] = f"w{res['m']}"
        p["lsn"] = p["applied"] = res["last"]
    return "Rc7", False, fn


# ---------------------------------------------------------------- read-only open

def ro_observe(disk, rules):
    """What a read-only open returns, or None when it refuses (section 5.7)."""
    names = vdirs(disk)[PARENT]
    if "run" in names or "tmp" in names:
        if "ro_refuses_run" in rules or "run" not in names:
            return None  # RecoveryRequired
        try:
            return recover(disk, rules)["rows"]
        except RecoveryError:
            return None
    x = read(disk, PARENT, "X")
    if valid_db_file(x):
        return tuple(x[3])
    return None


# ---------------------------------------------------------------- actors

def ack(s, rows, lsn):
    s["ghost"]["acked"] = tuple(sorted(set(s["ghost"]["acked"]) | set(rows)))
    s["proc"]["vis"] = tuple(sorted(set(s["proc"]["vis"]) | set(rows)))
    s["proc"]["applied"] = lsn


def in_commit_section(proc):
    """The ingester holds the commit serialization from In4 to In6 (section 5.3)."""
    pc = proc["acts"].get("ingester")
    return pc is not None and pc >= 2


def actor_step(st, name, rules, opts):
    """Next step of one actor: (label, has_fsync, fn), or None when blocked or done."""
    proc = st["proc"]
    pc = proc["acts"][name]
    if pc is None:
        return None
    P = PARENT
    run = child(st["disk"], "run")

    def go(s, to):
        s["proc"]["acts"][name] = to

    def seg(s):
        return lookup(s["disk"], run, s["proc"]["seg"])

    def synced_or_poison(s, fail, oid):
        ok = d_fsync(s["disk"], oid, fail)
        if not ok and "poison" in rules:
            s["proc"]["poison"] = True
            go(s, None)
        return ok or "poison" not in rules

    if name == "writer":
        row = f"r{proc['life']}"
        if proc["poison"]:
            return None
        if pc == 0:
            if in_commit_section(proc):
                return None

            def fn(s, fail):
                s["proc"]["lsn"] += 1
                d_append(s["disk"], seg(s), ("row", s["proc"]["lsn"], row))
                s["proc"]["o"]["wlsn"] = s["proc"]["lsn"]
                go(s, 1)
            return "Tx2", False, fn
        if pc == 1:
            def fn(s, fail):
                if synced_or_poison(s, fail, seg(s)):
                    ack(s, (row,), s["proc"]["o"]["wlsn"])
                    go(s, None)
            return "Tx3", True, fn

    if name == "ingester":
        if proc["poison"]:
            return None
        if pc == 0:
            def fn(s, fail):
                if create_synced(s, run, "f1", ("F", ("i1",)), fail):
                    go(s, 1 if "ingest_durable_first" in rules else 2)
                elif "poison" in rules:
                    s["proc"]["poison"] = True
                    go(s, None)
            return "In2", True, fn
        if pc == 1:
            return "In2", False, lambda s, f: (d_dsync(s["disk"], run), go(s, 2))
        if pc == 2:
            def fn(s, fail):
                s["proc"]["lsn"] += 1
                lsn = s["proc"]["lsn"]
                d_append(s["disk"], seg(s), ("ing", lsn, "f1", ("i1",), ("u1",)))
                s["proc"]["o"]["ilsn"] = lsn
                go(s, 3)
            return "In4", False, fn
        if pc == 3:
            def fn(s, fail):
                if synced_or_poison(s, fail, seg(s)):
                    go(s, 4)
            return "In4", True, fn
        if pc == 4:
            if "ing" not in proc["jobs"]:
                def fn(s, fail):
                    v = s["proc"]["ver"]
                    lsn = s["proc"]["o"]["ilsn"]
                    files = tuple(sorted(v[4] + (("f1", ("F", ("i1",))),)))
                    s["proc"]["jobs"]["ing"] = {
                        "pc": 0, "ver": v[:1] + (v[1] + 1,) + v[2:4] + (files,) + v[5:7] + (lsn,)}
                return "", False, fn
            return vp_step(st, rules, "ing", lambda s: go(s, 5))
        if pc == 5:
            def fn(s, fail):
                ack(s, ("i1", "u1"), s["proc"]["o"]["ilsn"])
                go(s, None)
            return "In6", False, fn

    if name == "compactor":
        if proc["acts"].get("ingester") is not None or proc["poison"]:
            return None
        if pc == 0:
            def fn(s, fail):
                if create_synced(s, run, "c1", ("S", ("i1",)), fail):
                    go(s, 1)
                else:
                    stop(s)
            return "Cp2", True, fn
        if pc == 1:
            return "Cp2", False, lambda s, f: (d_dsync(s["disk"], run), go(s, 2))
        if pc == 2:
            if "cp" not in proc["jobs"]:
                def fn(s, fail):
                    v = s["proc"]["ver"]
                    files = tuple(sorted([x for x in v[4] if x[0] != "f1"] + [("c1", ("S", ("i1",)))]))
                    s["proc"]["jobs"]["cp"] = {"pc": 0, "ver": v[:1] + (v[1] + 1,) + v[2:4] + (files,) + v[5:]}
                return "", False, fn
            return vp_step(st, rules, "cp", lambda s: go(s, 3))
        if pc == 3:
            return "Cp5", False, lambda s, f: (d_unlink(s["disk"], run, "f1"), go(s, 4))
        if pc == 4:
            return "Cp5", False, lambda s, f: (d_dsync(s["disk"], run), go(s, None))

    if name == "exporter":
        if pc == 0:
            if in_commit_section(proc):
                return None

            def fn(s, fail):
                p = s["proc"]
                if p["closing"] and "close_waits_pins" in rules:
                    s["ghost"]["outcome"] = "Closed"
                    go(s, None)
                    return
                p["pin"] = (p["ver"], p["applied"], s["ghost"]["acked"], p["vis"])
                go(s, 1)
            return "Ex1", False, fn
        if pc == 1:
            def fn(s, fail):
                ver, L, _, _ = s["proc"]["pin"]
                upto = L if "export_bounded" in rules else INF
                rows, missing = build_rows(s["disk"], child(s["disk"], "run"), ver, upto)
                if missing:
                    s["ghost"]["bad"] = ("export_reads_pinned", inv_export_reads_pinned(missing))
                    return
                d_create(s["disk"], P, "dtmp", ("X", "E", None, rows, "E1"))
                go(s, 2 if "export_sync" in rules else 3)
            return "Ex2", False, fn
        if pc == 2:
            def fn(s, fail):
                if d_fsync(s["disk"], lookup(s["disk"], P, "dtmp"), fail):
                    go(s, 3)
                else:
                    s["ghost"]["outcome"] = "NotPublished"
                    go(s, 7)
            return "Ex3", True, fn
        if pc == 3:
            names = vdirs(st["disk"])[P]
            busy = [n for n in ("dest", "dest.run", "dest.tmp", "dest.retire", "dest.d") if n in names]
            if "dest_roots_checked" not in rules:
                busy = [n for n in busy if n == "dest"]

            def fn(s, fail, busy=busy):
                if busy:
                    s["ghost"]["outcome"] = "NotPublished"
                    go(s, 7)
                elif "link" in opts:
                    d_link(s["disk"], P, "dtmp", P, "dest")
                    go(s, 4)
                else:
                    d_rename(s["disk"], P, "dtmp", P, "dest")
                    go(s, 5)
            return "Ex4", False, fn
        if pc == 4:
            return "Ex4", False, lambda s, f: (d_unlink(s["disk"], P, "dtmp"), go(s, 5))
        if pc == 5:
            def fn(s, fail):
                if d_dsync(s["disk"], P, fail):
                    _, _, acked, vis = s["proc"]["pin"]
                    s["ghost"]["export"] = (acked, vis, "E1")
                    s["ghost"]["outcome"] = "Done"
                else:
                    s["ghost"]["outcome"] = "Unknown"
                go(s, 7)
            return "Ex5", True, fn
        if pc == 7:
            def fn(s, fail):
                s["proc"]["pin"] = None
                go(s, None)
            return "Ex6", False, fn

    if name == "closer":
        if pc == 0:
            waiting = [a for a, p in proc["acts"].items()
                       if a not in ("closer", "exporter") and p is not None]
            exp = proc["acts"].get("exporter")
            if "close_waits_pins" in rules and exp is not None and exp > 0:
                waiting.append("exporter")
            if waiting:
                return None  # Cl1 waits for the other work and for pinned exports

            def fn(s, fail):
                p = s["proc"]
                if p["poison"]:
                    stop(s)
                    go(s, None)
                    return
                p["closing"] = True
                p["o"]["cv"] = (p["ver"], p["applied"])
                go(s, 1)
            return "Cl1", False, fn
        if pc == 1:
            def fn(s, fail):
                ver, L = s["proc"]["o"]["cv"]
                rows, _ = build_rows(s["disk"], run, ver, L)
                d_create(s["disk"], run, "close.tmp", ("X", "U", s["proc"]["run_id"], rows))
                go(s, 2 if "sync_before_publish" in rules else 3)
            return "Cl2", False, fn
        if pc == 2:
            def fn(s, fail):
                if d_fsync(s["disk"], lookup(s["disk"], run, "close.tmp"), fail):
                    go(s, 3)
                else:
                    stop(s)
                    go(s, None)
            return "Cl3", True, fn
        if pc == 3:
            return "Cl4", False, lambda s, f: (d_rename(s["disk"], run, "close.tmp", P, "X"),
                                               go(s, 4 if "x_durable_first" in rules else 6))
        if pc == 4:
            return "Cl5", False, lambda s, f: (d_dsync(s["disk"], P), go(s, 5))
        if pc == 5:
            return "Cl5", False, lambda s, f: (d_dsync(s["disk"], run), go(s, 6))
        if pc == 6:
            return "Cl6", False, lambda s, f: (d_rename(s["disk"], P, "run", P, "retire"), go(s, 7))
        if pc == 7:
            def fn(s, fail):
                if d_dsync(s["disk"], P, fail) or "cl6_failure_fails" not in rules:
                    s["ghost"]["close_ok"] = True
                    go(s, 8)
                else:
                    stop(s)
                    go(s, None)
            return "Cl6", True, fn
        if pc == 8:
            retire = child(st["disk"], "retire")
            inner = sorted(vdirs(st["disk"])[retire]) if retire else []
            if inner:
                def fn(s, fail, inner=inner):
                    for n in inner:
                        d_unlink(s["disk"], child(s["disk"], "retire"), n)
                return "Cl7", False, fn
            return "Cl7", False, lambda s, f: (d_unlink(s["disk"], P, "retire"), go(s, 9))
        if pc == 9:
            return "Cl7", False, lambda s, f: (d_dsync(s["disk"], P), go(s, 10))
        if pc == 10:
            def fn(s, fail):
                go(s, None)
                s["proc"]["phase"] = "closed"
            return "Cl8", False, fn
    raise AssertionError((name, pc))


# ---------------------------------------------------------------- exploration

def check_state(st):
    g = st["ghost"]
    if g["bad"]:
        return g["bad"]
    names = vdirs(st["disk"])[PARENT]
    e = inv_export_complete(g["export"], read(st["disk"], PARENT, "dest"))
    if e:
        return ("export_complete", e)
    e = inv_dest_single_root(names)
    if e:
        return ("dest_single_root", e)
    e = inv_close_final(g["close_ok"], names)
    if e:
        return ("close_final", e)
    if st["proc"]["phase"] == "closed":
        e = inv_close_leaves_x(names, read(st["disk"], PARENT, "X"), g["acked"])
        if e:
            return ("close_leaves_x", e)
    return None


def successors(st, scenario, rules):
    """Yields (label, new_state, violation or None)."""
    _, _, lives, reopen, kp, wmax, opts, _ = SCENARIOS[scenario]
    proc, g = st["proc"], st["ghost"]
    moves = []
    try:
        if proc["phase"] == "ro":
            def fn(s, fail):
                seen = ro_observe(s["disk"], rules)
                if seen:
                    s["ghost"]["observed"] = tuple(sorted(set(s["ghost"]["observed"]) | set(seen)))
                s["proc"]["phase"] = "open"
            moves.append(("RO", False, fn))
        elif proc["phase"] == "open":
            step = opener_step(st, rules)
            if step is None:
                v = inv_acked_visible(g["acked"], proc["vis"])
                if v:
                    yield "open-done", None, ("acked_visible", v)
                    return
                v = inv_ro_observed_durable(g["observed"], proc["vis"])
                if v:
                    yield "open-done", None, ("ro_observed_durable", v)
                    return

                def fn(s, fail):
                    p = s["proc"]
                    acts = lives[p["life"]] if p["life"] < len(lives) else ()
                    p["phase"] = "run" if acts else "stop"
                    p["acts"] = {a: 0 for a in acts}
                    p["o"] = {}
                    s["ghost"]["observed"] = ()
                moves.append(("open-done", False, fn))
            else:
                moves.append(step)
        elif proc["phase"] == "run":
            for name in sorted(proc["acts"]):
                step = actor_step(st, name, rules, opts)
                if step is not None:
                    moves.append(step)
            if not moves:
                moves.append(("", False, lambda s, f: s["proc"].__setitem__("phase", "stop")))
        elif proc["phase"] == "closed" and reopen and proc["life"] + 1 < len(lives):
            moves.append(("reopen", False,
                          lambda s, f: s.__setitem__("proc", new_proc(s["proc"]["life"] + 1))))
    except RecoveryError as err:
        v = inv_ingest_complete(err)
        yield "open", None, (("ingest_complete", v) if v else
                             ("recovery_succeeds", inv_recovery_succeeds(err)))
        return

    for label, has_fsync, fn in moves:
        for fail in ([False, True] if has_fsync and g["w"] < wmax else [False]):
            ns = clone(st)
            fn(ns, fail)
            if fail:
                ns["ghost"]["w"] += 1
            ns["disk"] = normalize(ns["disk"])
            yield label + ("!W" if fail else ""), ns, check_state(ns)

    if g["crash"] < kp:
        crashes = [("K", st["disk"])] + power_loss(st["disk"])
        for label, disk in crashes:
            ns = clone(st)
            ns["disk"] = normalize(clone(disk))
            ns["proc"] = new_proc(proc["life"] + 1, ro="ro" in opts)
            ns["ghost"]["crash"] += 1
            if ns["ghost"]["outcome"] is None and proc["pin"] is not None:
                ns["ghost"]["outcome"] = "Unknown"
            yield label, ns, check_state(ns)


def explore(scenario, rules=R8_RULES, reach=None, limit=3_000_000):
    """Breadth-first search over every interleaving and fault.

    Returns (number of states, counterexample or None); a counterexample is
    (invariant, message, trace). reach, if given, collects (row, fault) pairs."""
    start = initial_state(scenario)
    k0 = freeze(start)
    parent = {k0: None}
    queue = deque([(start, k0)])
    while queue:
        st, key = queue.popleft()
        came = parent[key][1].split("!")[0] if parent[key] else None
        for label, ns, bad in successors(st, scenario, rules):
            if reach is not None:
                if label == "K" or label.startswith("P"):
                    if came in ALL_STEPS:
                        reach.add((came, label[0]))
                elif label.endswith("!W"):
                    reach.add((label[:-2], "W"))
            if bad is not None:
                return len(parent), (bad[0], bad[1], _trace(parent, key) + [label])
            k = freeze(ns)
            if k not in parent:
                parent[k] = (key, label)
                queue.append((ns, k))
                if len(parent) > limit:
                    raise RuntimeError(f"{scenario}: more than {limit} states")
    return len(parent), None


def _trace(parent, key):
    out = []
    while parent[key] is not None:
        key, label = parent[key]
        out.append(label)
    return list(reversed(out))


def shown(trace):
    return [x for x in trace if x not in AUTO_LABELS]


def _is_fault(label):
    return label == "K" or label.startswith("P") or label.endswith("!W")


def replay(scenario, trace, rules=R8_RULES, finish=False):
    """Follows a fixed trace. Each entry is a label, or a function that picks a
    label (for the long P labels). When the next entry is not a possible step
    and exactly one step that is not a fault is possible, that step is taken.
    With finish, such steps are also taken after the trace ends, until none or
    more than one is possible. Returns (violation or None, last state). Raises
    ValueError when an entry matches no step."""
    st = initial_state(scenario)
    i = 0
    while True:
        succ = list(successors(st, scenario, rules))
        if i < len(trace):
            want = trace[i]
            match = [x for x in succ if (want(x[0]) if callable(want) else x[0] == want)]
            if match:
                label, ns, bad = match[0]
                i += 1
                if bad is not None:
                    return bad, st
                st = ns
                continue
        plain = [x for x in succ if not _is_fault(x[0])]
        if len(plain) == 1 and (i < len(trace) or finish or plain[0][0] in AUTO_LABELS):
            label, ns, bad = plain[0]
            if bad is not None:
                return bad, st
            st = ns
            continue
        if i == len(trace):
            return None, st
        raise ValueError(f"step {i}: {trace[i]!r} is not one of {[x[0] for x in succ]}")


def main(argv):
    names = argv or list(SCENARIOS)
    reach = set()
    print("scenario | states under the r8 rules | result")
    for name in names:
        n, cex = explore(name, R8_RULES, reach)
        print(f"{name} | {n} | {'no counterexample' if cex is None else cex}", flush=True)
    print()
    print("rule switched off | scenario | states | invariant broken | shortest trace")
    for rule, (scen, inv) in RULE_CHECKS.items():
        if scen not in names:
            continue
        n, cex = explore(scen, R8_RULES - {rule})
        if cex is None:
            print(f"{rule} | {scen} | {n} | NONE (expected {inv}) |", flush=True)
        else:
            print(f"{rule} | {scen} | {n} | {cex[0]}: {cex[1]} | {' > '.join(shown(cex[2]))}",
                  flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
