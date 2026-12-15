"""Small state model for design/storage-layer-boundaries-design.md (r6).

This is a verification appendix for the design document, not an implementation.
It explores every interleaving of a few concurrent procedures (commit, ingest,
flush, compaction, manifest switch, close), every crash point and two I/O
faults, and checks that acknowledged commits survive and are visible when they
are acknowledged, that an ingest is never partly visible, and that recovery
never depends on a state that a later power loss can take back.

Each step of each procedure carries the step ID of the design's stop-point
table (section 5.9); ``STEP_IDS`` lists them and the design's table says which
rows are executed here.

Fault model
-----------
* There are three directories: ``meta`` (SLOT, CURRENT, manifests), ``wal``
  (WAL segments) and ``data`` (SST files and temporary files). Each file has a
  current content (what the process reads; the page cache) and a durable
  content (what survives power loss).
* ``fsync(file)`` makes the current content of that file durable. It does not
  make the file's *name* durable. ``dirsync(dir)`` makes the pending name
  changes of that one directory durable and nothing else.
* ``K`` (process kill) loses memory only. The disk keeps the current content,
  the visible names and the page-cache state, including pages left clean by a
  failed writeback (below).
* ``P`` (power loss) keeps the durable names plus any subset of the pending
  name changes, applied in their original order (so each directory loses an
  arbitrary subset of its unsynced changes, independently of the others); and
  for each file any content between its durable content and its current
  content (any prefix of the appended records, or either version after a
  truncation). Names and contents are chosen independently.
* A WAL write may be torn: a partial record (``T``) is written and the call
  fails. Records are otherwise atomic, as with length and CRC framing; this is
  a framing assumption that the implementation checks with corruption and
  short-write tests (design 13.1 and 13.3), not something this model proves.
* A sync may fail with a writeback error (``W``): the data does not reach the
  disk, but the pages stay readable in the cache and are no longer dirty, so a
  later sync of the same file does not write them again (Linux reports a
  writeback error once per open file description and later syncs return 0;
  Documentation/filesystems/vfs.rst, v6.12, lines 760-784). If the file is
  extended and synced later, the lost range becomes a hole (``X``) on the disk.
  After ``W`` the process halts (design 3.6, rule R2) and only a crash
  follows. A power loss clears the cache.

Rules (design section 3.6)
--------------------------
* ``serial_queue`` (R1): every change to the version record, including the
  manifest switch, goes through one serialized queue.
* ``fifo_install`` (R1): Flush edits are installed in the order in which their
  memtables were switched.
* ``ack_after_install`` (R1): an ingest commit is installed into the version
  before it is acknowledged and before the commit section is released.
* ``rewrite`` (R2, r6): recovery never depends on pages it only read. It writes
  the WAL records it adopts into a new sealed copy segment, the version into a
  new manifest and CURRENT, and the usage slot again, syncs them, and only then
  installs, deletes or retires anything. Without it (and without the r5 rule
  ``adopt_sync``) recovery depends on cached pages directly.
* ``adopt_sync`` (r5 rule, kept to show why it is not enough): recovery syncs
  the records it read before depending on them. A sync cannot rewrite pages
  whose writeback already failed.
* ``wal_owner`` (R2): the new WAL segment's name and header are durable
  before an older segment can be retired, and the active segment is never
  retired.
* ``wal_poison`` (R2): after a torn or failed WAL write, no record is appended
  until recovery has re-established the tail.

Run ``python3 -B scripts/verification/storage_boundaries_model.py`` to
explore every scenario under the r6 rules and, for each rule, show the
counterexample found when that rule is switched off.
"""

from __future__ import annotations

import copy
import sys
from collections import deque

R6_RULES = {
    "serial_queue": True,
    "fifo_install": True,
    "ack_after_install": True,
    "rewrite": True,
    "adopt_sync": True,
    "wal_owner": True,
    "wal_poison": True,
}

# design 5.9 step IDs for each (actor, pc); see the stop-point table.
STEP_IDS = {
    # (actor, pc) -> row of the design's section 5.9 tables. "F2.S3" means
    # common publish step S3 (fsync) of row F2. A row that two pcs share is the
    # same row split into a disk step and an in-memory step.
    "writer": {0: "T2", 1: "T3", 2: "T5"},
    "flusher": {0: "F1", 1: "F1b", 2: "F1c", 3: "F1d", 4: "F1e",
                5: "F2.S1", 6: "F2.S2", 7: "F2.S3", 8: "F2.S4", 9: "F2.S5",
                10: "F7", 11: "F8", 12: "F9", 13: "F10", 14: "F11"},
    "compactor": {0: "C1", 1: "C2.S1", 2: "C2.S2", 3: "C2.S3", 4: "C2.S4",
                  5: "C2.S5", 6: "C7", 7: "C8", 8: "C8", 9: "C9", 10: "C9",
                  11: "C10"},
    "switcher": {0: "M1", 1: "M2a", 2: "M2b", 3: "M2c", 4: "M2d", 5: "M3a",
                 6: "M3b", 7: "M3c", 8: "M4", 9: "M5", 10: "M6", 11: "M7",
                 12: "M8"},
    "ingester": {0: "I2.S1", 1: "I2.S2", 2: "I2.S3", 3: "I2.S4", 4: "I2.S5",
                 5: "I7", 6: "I8", 7: "I8", 8: "I9", 9: "I10", 10: "I11"},
    "closer": {0: "P5", 1: "P6", 2: "P9", 3: "P9", 4: "P10"},
}


class RecoveryError(Exception):
    pass


# ---------------------------------------------------------------- utilities

def freeze(value):
    if isinstance(value, dict):
        return tuple(sorted((k, freeze(v)) for k, v in value.items()))
    if isinstance(value, (list, tuple)):
        return tuple(freeze(v) for v in value)
    if isinstance(value, set):
        return tuple(sorted(freeze(v) for v in value))
    return value


def seg_no(name):
    return int(name.split(".")[1])


def dir_of(name):
    if name.startswith("wal."):
        return "wal"
    if name.startswith("sst.") or name.startswith("tmp."):
        return "data"
    return "meta"


def bad(rec):
    return rec[0] in ("T", "X")


# ---------------------------------------------------------------- disk model

def disk_new():
    return {"ino": {}, "names": {}, "dnames": {}, "pend": [], "nino": 0}


def d_create(d, name):
    assert name not in d["names"], name
    i = d["nino"]
    d["nino"] += 1
    d["ino"][i] = {"cur": [], "dur": [], "clean": None}
    d["names"][name] = i
    d["pend"].append(("link", name, i))


def d_append(d, name, rec):
    d["ino"][d["names"][name]]["cur"].append(rec)


def d_fsync(d, name):
    node = d["ino"][d["names"][name]]
    c = node["clean"]
    if c is None:
        node["dur"] = list(node["cur"])
    elif len(node["cur"]) > c:
        # pages after the failed range are dirty and reach the disk; the range
        # whose writeback failed is not written again and stays a hole
        dur = node["dur"]
        node["dur"] = dur + [("X",)] * max(0, c - len(dur)) + node["cur"][c:]


def d_wbfail(d, name):
    node = d["ino"][d["names"][name]]
    node["clean"] = len(node["cur"])


def d_trunc(d, name, n):
    node = d["ino"][d["names"][name]]
    node["cur"] = node["cur"][:n]
    if node["clean"] is not None:
        node["clean"] = min(node["clean"], n)


def d_rename(d, a, b):
    i = d["names"].pop(a)
    d["names"][b] = i
    d["pend"].append(("ren", a, b, i))


def d_unlink(d, name):
    d["names"].pop(name)
    d["pend"].append(("unl", name))


def d_dirsync(d, dname):
    mine = [op for op in d["pend"] if dir_of(op[1]) == dname]
    d["dnames"] = apply_dirops(d["dnames"], mine)
    d["pend"] = [op for op in d["pend"] if dir_of(op[1]) != dname]


def d_read(d, name):
    return list(d["ino"][d["names"][name]]["cur"])


def d_has(d, name):
    return name in d["names"]


def d_gc(d):
    live = set(d["names"].values()) | set(d["dnames"].values())
    for op in d["pend"]:
        if op[0] in ("link", "ren"):
            live.add(op[-1])
    d["ino"] = {i: n for i, n in d["ino"].items() if i in live}


def apply_dirops(names, ops):
    names = dict(names)
    for op in ops:
        if op[0] == "link":
            names[op[1]] = op[2]
        elif op[0] == "ren":
            # a durable rename binds the target name to the renamed inode
            if names.get(op[1]) == op[3]:
                names.pop(op[1])
            names[op[2]] = op[3]
        elif op[0] == "unl":
            names.pop(op[1], None)
    return names


def content_options(node):
    cur, dur, c = node["cur"], node["dur"], node["clean"]
    if c is not None and len(dur) < c:
        tail = cur[c:]
        return [dur] + [dur + [("X",)] * (c - len(dur)) + tail[:j]
                        for j in range(1, len(tail) + 1)]
    if cur[: len(dur)] == dur:
        return [cur[:j] for j in range(len(dur), len(cur) + 1)]
    return [dur, cur]


def power_loss_outcomes(d):
    """Every disk that can be found after a power loss."""
    pend = d["pend"]
    outs = []
    seen = set()
    for mask in range(1 << len(pend)):
        ops = [op for j, op in enumerate(pend) if mask >> j & 1]
        names = apply_dirops(d["dnames"], ops)
        key = freeze(names)
        if key in seen:
            continue
        seen.add(key)
        inos = sorted(set(names.values()))
        combos = [[]]
        for i in inos:
            combos = [c + [o] for c in combos for o in content_options(d["ino"][i])]
        for combo in combos:
            nd = {"ino": {}, "names": dict(names), "dnames": dict(names),
                  "pend": [], "nino": d["nino"]}
            for i, content in zip(inos, combo):
                nd["ino"][i] = {"cur": list(content), "dur": list(content),
                                "clean": None}
            outs.append(nd)
    return outs


# ---------------------------------------------------------------- recovery

def valid_prefix(recs):
    out = []
    for r in recs:
        if bad(r):
            break
        out.append(r)
    return out


def read_version(d, man):
    """Fold a manifest into a version: files, flushed lsn, ingested files."""
    ver = None
    for rec in valid_prefix(d_read(d, man)):
        if rec[0] == "snap":
            ver = {"files": list(rec[1]), "flushed": rec[2],
                   "ing": [list(x) for x in rec[3]]}
        elif rec[0] == "add":
            ver["files"] = sorted(set(ver["files"]) | {rec[1]})
            ver["flushed"] = max(ver["flushed"], rec[2])
        elif rec[0] == "cmp":
            ver["files"] = sorted((set(ver["files"]) - set(rec[1])) | {rec[2]})
        elif rec[0] == "ing":
            if [rec[1], rec[2]] not in ver["ing"]:
                ver["ing"] = sorted(ver["ing"] + [[rec[1], rec[2]]])
    if ver is None:
        raise RecoveryError("manifest without snapshot")
    return ver


def wal_segments(d):
    return sorted((n for n in d["names"] if n.startswith("wal.")), key=seg_no)


def last_lsn(recs):
    lsns = [r[1] for r in recs[1:] if r[0] in ("C", "I", "E")]
    return max(lsns) if lsns else recs[0][1] - 1


def select_wal(d):
    """Pick the authoritative WAL segments (design 5.5.1).

    A recovery copy (header ``R``) counts only with its seal (``E``). The
    newest sealed copy supersedes every segment of an older epoch.
    Returns (authoritative, garbage, epoch of the newest sealed copy).
    """
    segs = wal_segments(d)
    heads = {}
    for s in segs:
        recs = d_read(d, s)
        heads[s] = None if not recs or bad(recs[0]) else recs[0]
    # a segment with no bytes holds nothing (its header is written and synced
    # before any record), wherever it is; a damaged header is accepted only on
    # the newest segment
    garbage = [s for s in segs if not d_read(d, s)]
    segs = [s for s in segs if s not in garbage]
    damaged = [s for s in segs if heads[s] is None]
    if damaged:
        if damaged != segs[-1:]:
            raise RecoveryError("WAL segment with a damaged header before the tail")
        garbage += damaged
        segs = segs[:-1]
    sealed = [s for s in segs if heads[s][0] == "R"
              and any(r[0] == "E" for r in valid_prefix(d_read(d, s)))]
    top = max([heads[s][2] for s in sealed] + [0])
    keep = []
    for s in segs:
        h = heads[s]
        if h[0] == "R" and s not in sealed:
            garbage.append(s)          # unfinished recovery copy
        elif h[2] < top:
            garbage.append(s)          # superseded by a newer sealed copy
        else:
            keep.append(s)
    return keep, garbage, top


def check_contiguous(d, segs, flushed):
    """Every authoritative segment starts right after the previous one ends."""
    prev = None
    for s in segs:
        recs = valid_prefix(d_read(d, s))
        head = recs[0][1]
        if prev is None:
            if head > flushed + 1:
                raise RecoveryError("WAL starts after flushed_lsn + 1 (gap)")
        elif head != prev + 1:
            raise RecoveryError("WAL segments are not contiguous (gap)")
        prev = last_lsn(recs)


def recovery_plan(d, rules):
    """Return (ops, mem) for recovery, or raise RecoveryError.

    With ``rewrite`` the order is design 5.5.1 steps R1-R9: read slot, version
    and WAL from whatever the page cache holds; check them; write the adopted
    WAL records into a sealed copy; write the version into a new manifest and
    CURRENT; write the slot; only then retire old WAL segments and manifests
    and delete unreferenced files.
    """
    ops = []
    slot_recs = [r for r in d_read(d, "SLOT") if not bad(r)] if d_has(d, "SLOT") else []
    slot = slot_recs[-1][0] if slot_recs else "attached"
    if not d_has(d, "CURRENT"):
        raise RecoveryError("no CURRENT")
    ptrs = valid_prefix(d_read(d, "CURRENT"))
    if not ptrs:
        raise RecoveryError("CURRENT is empty")
    man = ptrs[-1][1]
    if not d_has(d, man):
        raise RecoveryError("CURRENT points to a missing manifest")
    ver = read_version(d, man)
    for f in ver["files"] + [f for f, _ in ver["ing"]]:
        if not d_has(d, f):
            raise RecoveryError("version references missing file " + f)
    old_sync = rules["adopt_sync"] and not rules["rewrite"]
    if old_sync:
        ops += [("fsync", man), ("fsync", "CURRENT"), ("fsync", "SLOT"),
                ("dirsync", "meta")]

    segs, wal_garbage, top = select_wal(d)
    commits = []
    for s in list(segs):
        recs = d_read(d, s)
        stop = False
        for j, rec in enumerate(recs):
            if j == 0:
                continue
            if bad(rec):
                if not rules["rewrite"]:
                    ops.append(("trunc", s, j))
                i = segs.index(s)
                wal_garbage += segs[i + 1:]
                segs = segs[: i + 1]
                stop = True
                break
            if rec[0] in ("C", "I"):
                commits.append(rec)
        if stop:
            break
    # segments whose every record is already flushed are obsolete; the order
    # in which a crash left their unlinks does not matter (design 5.5.1 R3)
    obsolete = [s for s in segs[:-1]
                if last_lsn(valid_prefix(d_read(d, s))) <= ver["flushed"]]
    if obsolete:
        wal_garbage += obsolete
        segs = [s for s in segs if s not in obsolete]
        commits = [r for r in commits if r[1] > ver["flushed"]]
    if slot != "standalone":
        if not segs:
            raise RecoveryError("attached container without WAL (IncompleteBase)")
        check_contiguous(d, segs, ver["flushed"])
    elif any(r[1] > ver["flushed"] for r in commits):
        raise RecoveryError("standalone container with newer WAL commits")
    max_lsn = max([r[1] for r in commits] + [ver["flushed"]]
                  + [l for _, l in ver["ing"]] + [0])
    epoch = top + 1 if rules["rewrite"] else 0
    max_seg = max([seg_no(s) for s in wal_segments(d)] + [0])
    tail = [r for r in commits if r[1] > ver["flushed"]] if slot != "standalone" else []

    mt = []
    max_ing = max([l for _, l in ver["ing"]] + [0])
    new_ing = []
    for rec in tail:
        mt.append([rec[2], rec[1]])
        if rec[0] == "I" and rec[1] > max_ing:
            if not d_has(d, rec[3]):
                raise RecoveryError("committed ingest file missing " + rec[3])
            new_ing.append([rec[3], rec[1]])
    ver["ing"] = sorted(ver["ing"] + new_ing)

    mem_man = man
    if rules["rewrite"]:
        # R4: the version as read (without ingests found only in the WAL),
        # written again into a new manifest and CURRENT
        base_ing = [x for x in ver["ing"] if x not in new_ing]
        nm = "MANIFEST.%d" % (max(seg_no(n) for n in d["names"]
                                  if n.startswith("MANIFEST.")) + 1)
        ops += [("create", nm), ("append", nm, ("snap", tuple(ver["files"]),
                                                 ver["flushed"],
                                                 tuple(map(tuple, base_ing)))),
                ("fsync", nm), ("dirsync", "meta")]
        if d_has(d, "CURRENT.tmp"):
            ops += [("unlink", "CURRENT.tmp")]
        ops += [("create", "CURRENT.tmp"), ("append", "CURRENT.tmp", ("ptr", nm)),
                ("fsync", "CURRENT.tmp"), ("rename", "CURRENT.tmp", "CURRENT"),
                ("dirsync", "meta")]
        mem_man = nm
        # R5: the WAL records after that version, written again into a
        # sealed copy that supersedes every older segment
        new = "wal.%d" % (max_seg + 1)
        first = valid_prefix(d_read(d, segs[0]))[0][1] if segs and slot != "standalone" \
            else ver["flushed"] + 1
        copied = commits if slot != "standalone" else []
        ops += [("create", new), ("append", new, ("R", first, epoch))]
        ops += [("append", new, r) for r in copied]
        ops += [("append", new, ("E", max_lsn)), ("fsync", new), ("dirsync", "wal")]
        mem_wal = new
        # R6: ingests committed in the WAL, installed through the new manifest
        for f, l in new_ing:
            ops += [("append", nm, ("ing", f, l))]
        if new_ing:
            ops += [("fsync", nm)]
        # R7: the usage slot, written again
        ops += [("append", "SLOT", ("attached",)), ("fsync", "SLOT")]
        # R8: only now retire what the new records replace
        dead = [s for s in wal_segments(d)]
        ops += [("unlink", s) for s in dead]
        if dead:
            ops.append(("dirsync", "wal"))
        old = sorted(n for n in d["names"] if n.startswith("MANIFEST.") and n != nm)
        ops += [("unlink", n) for n in old]
        if old:
            ops.append(("dirsync", "meta"))
    else:
        if wal_garbage:
            ops += [("unlink", s) for s in wal_garbage] + [("dirsync", "wal")]
        if old_sync:
            ops += [("fsync", s) for s in segs] + [("dirsync", "wal")]
        mem_wal = segs[-1] if segs else None
        if slot == "standalone":
            ops += [("unlink", s) for s in segs] + [("dirsync", "wal")]
            new = "wal.%d" % (max_seg + 1)
            ops += [("create", new), ("append", new, ("H", max_lsn + 1, epoch)),
                    ("fsync", new), ("dirsync", "wal")]
            mem_wal = new
        for f, l in new_ing:
            ops += [("append", man, ("ing", f, l)), ("fsync", man)]
        if slot == "standalone":
            ops += [("append", "SLOT", ("attached",)), ("fsync", "SLOT")]

    # R9: delete files that no version references
    keep = set(ver["files"]) | {f for f, _ in ver["ing"]}
    garbage = sorted(n for n in d["names"] if dir_of(n) == "data" and n not in keep)
    ops += [("unlink", g) for g in garbage]
    if garbage:
        ops.append(("dirsync", "data"))

    mem = {"mode": "run", "ver": ver, "mt": sorted(mt), "next_lsn": max_lsn + 1,
           "man": mem_man, "wal": mem_wal, "poison": False, "epoch": epoch,
           "locks": {"commit": None, "queue": None}, "pend_ing": [], "imm": []}
    return ops, mem


def run_op(d, op):
    kind = op[0]
    if kind == "fsync":
        if d_has(d, op[1]):
            d_fsync(d, op[1])
    elif kind == "dirsync":
        d_dirsync(d, op[1])
    elif kind == "trunc":
        d_trunc(d, op[1], op[2])
    elif kind == "unlink":
        if d_has(d, op[1]):
            d_unlink(d, op[1])
    elif kind == "create":
        d_create(d, op[1])
    elif kind == "append":
        d_append(d, op[1], op[2])
    elif kind == "rename":
        d_rename(d, op[1], op[2])
    else:
        raise ValueError(op)


# ---------------------------------------------------------------- actors

def actor_writer(keys):
    return {"k": "writer", "pc": 0, "keys": list(keys), "i": 0, "lsn": 0}


def actor_flusher():
    return {"k": "flusher", "pc": 0}


def actor_compactor():
    return {"k": "compactor", "pc": 0}


def actor_switcher():
    return {"k": "switcher", "pc": 0}


def actor_ingester():
    return {"k": "ingester", "pc": 0}


def actor_closer():
    return {"k": "closer", "pc": 0}


def lock(m, name, aid):
    holder = m["locks"][name]
    if holder is None:
        m["locks"][name] = aid
        return True
    return holder == aid


def unlock(m, name, aid):
    assert m["locks"][name] == aid
    m["locks"][name] = None


def wal_append(S, rec):
    """Append a WAL record to the active segment, creating it lazily."""
    d, m = S["disk"], S["mem"]
    if not d_has(d, m["wal"]):
        d_create(d, m["wal"])
        d_append(d, m["wal"], ("H", rec[1], m["epoch"]))
    d_append(d, m["wal"], rec)


def step_actor(S, aid, rules, choice):
    """Advance actor ``aid`` by one atomic step.

    Returns a list of (label, new_state) or [] when the actor is blocked.
    ``choice`` selects a fault: ``torn`` on a WAL append, ``wbfail`` on a sync.
    """
    a = S["actors"][aid]
    m, d = S["mem"], S["disk"]
    k, pc = a["k"], a["pc"]
    name = "%s#%d %s" % (k, aid, STEP_IDS[k].get(pc, ""))

    def nxt(label, pc_to=None, done=False):
        a["pc"] = pc_to if pc_to is not None else pc + 1
        if done:
            a["pc"] = "done"
        return [(name + ": " + label, S)]

    def sync(fname, pc_to=None):
        if choice == "wbfail":
            d_wbfail(d, fname)
            S["ghost"]["faults"] += 1
            m["mode"] = "halted"
            return [(name + ": fsync %s fails with a writeback error;"
                     " the process halts" % fname, S)]
        d_fsync(d, fname)
        return nxt("fsync %s" % fname, pc_to)

    if k == "writer":
        if pc == 0:
            if a["i"] >= len(a["keys"]):
                return nxt("finished", done=True)
            if rules["wal_poison"] and m["poison"]:
                return nxt("refuses commit: WAL writer is poisoned", done=True)
            if not lock(m, "commit", aid):
                return []
            a["lsn"] = m["next_lsn"]
            m["next_lsn"] += 1
            if choice == "torn":
                wal_append(S, ("C", a["lsn"], a["keys"][a["i"]]))
                d["ino"][d["names"][m["wal"]]]["cur"][-1] = ("T",)
                S["ghost"]["faults"] += 1
                if rules["wal_poison"]:
                    m["poison"] = True
                unlock(m, "commit", aid)
                a["i"] += 1
                return nxt("torn WAL write for lsn %d fails" % a["lsn"], pc_to=0)
            wal_append(S, ("C", a["lsn"], a["keys"][a["i"]]))
            return nxt("append WAL commit lsn %d" % a["lsn"])
        if pc == 1:
            return sync(m["wal"])
        if pc == 2:
            key = a["keys"][a["i"]]
            m["mt"] = sorted(m["mt"] + [[key, a["lsn"]]])
            S["ghost"]["acked"].append(["C", key, a["lsn"]])
            unlock(m, "commit", aid)
            a["i"] += 1
            return nxt("apply and ack lsn %d" % a["lsn"], pc_to=0)

    if k == "flusher":
        sst = "sst.F%d" % aid
        tmp = "tmp.F%d" % aid
        if pc == 0:
            if not lock(m, "commit", aid):
                return []
            a["imm"] = m["mt"]
            m["mt"] = []
            a["upto"] = m["next_lsn"] - 1
            a["new"] = "wal.%d" % (max(seg_no(s) for s in wal_segments(d) + [m["wal"]]) + 1)
            if not a["imm"]:
                unlock(m, "commit", aid)
                return nxt("nothing to flush", done=True)
            m["wal"] = a["new"]
            m["imm"] = m["imm"] + [aid]
            m["mt_imm"] = m.get("mt_imm", {})
            m["mt_imm"][str(aid)] = a["imm"]
            if rules["wal_owner"]:
                return nxt("switch memtable up to lsn %d" % a["upto"])
            unlock(m, "commit", aid)
            return nxt("switch memtable up to lsn %d (new WAL created lazily)"
                       % a["upto"], pc_to=5)
        if pc == 1:
            d_create(d, a["new"])
            return nxt("create %s" % a["new"])
        if pc == 2:
            d_append(d, a["new"], ("H", a["upto"] + 1, m["epoch"]))
            return nxt("write header of %s" % a["new"])
        if pc == 3:
            return sync(a["new"])
        if pc == 4:
            d_dirsync(d, "wal")
            unlock(m, "commit", aid)
            return nxt("dirsync wal (new WAL segment owns the tail)")
        if pc == 5:
            d_create(d, tmp)
            return nxt("create %s" % tmp)
        if pc == 6:
            d_append(d, tmp, ("rows", tuple(map(tuple, a["imm"]))))
            return nxt("write rows to %s" % tmp)
        if pc == 7:
            return sync(tmp)
        if pc == 8:
            d_rename(d, tmp, sst)
            return nxt("rename %s -> %s" % (tmp, sst))
        if pc == 9:
            d_dirsync(d, "data")
            return nxt("dirsync data")
        if pc == 10:
            if not lock(m, "queue", aid):
                return []
            if rules["fifo_install"] and m["imm"][0] != aid:
                unlock(m, "queue", aid)
                return []
            d_append(d, m["man"], ("add", sst, a["upto"]))
            a["man"] = m["man"]
            return nxt("append Flush edit to %s" % m["man"])
        if pc == 11:
            return sync(a["man"])
        if pc == 12:
            m["ver"]["files"] = sorted(set(m["ver"]["files"]) | {sst})
            m["ver"]["flushed"] = max(m["ver"]["flushed"], a["upto"])
            m["imm"] = [x for x in m["imm"] if x != aid]
            m["mt_imm"].pop(str(aid))
            unlock(m, "queue", aid)
            keep = min([m["ver"]["flushed"] + 1] + m["pend_ing"])
            dead = []
            for s in wal_segments(d):
                if s == m["wal"]:
                    continue
                recs = valid_prefix(d_read(d, s))
                if recs and last_lsn(recs) < keep:
                    dead.append(s)
            a["dead"] = dead
            return nxt("install version (flushed_lsn %d)" % a["upto"])
        if pc == 13:
            if not a["dead"]:
                return nxt("no WAL segment to retire", done=True)
            s = a["dead"].pop(0)
            if d_has(d, s):
                d_unlink(d, s)
            return nxt("retire %s" % s, pc_to=13 if a["dead"] else 14)
        if pc == 14:
            d_dirsync(d, "wal")
            return nxt("dirsync wal", done=True)

    if k == "compactor":
        out = "sst.C%d" % aid
        tmp = "tmp.C%d" % aid
        if pc == 0:
            if len(m["ver"]["files"]) < 2:
                return nxt("nothing to compact", done=True)
            a["inputs"] = m["ver"]["files"][:2]
            rows = []
            for f in a["inputs"]:
                for r in d_read(d, f):
                    rows += [list(x) for x in r[1]]
            a["rows"] = sorted(rows)
            return nxt("pick %s" % ",".join(a["inputs"]))
        if pc == 1:
            d_create(d, tmp)
            return nxt("create %s" % tmp)
        if pc == 2:
            d_append(d, tmp, ("rows", tuple(map(tuple, a["rows"]))))
            return nxt("write rows")
        if pc == 3:
            return sync(tmp)
        if pc == 4:
            d_rename(d, tmp, out)
            return nxt("rename %s -> %s" % (tmp, out))
        if pc == 5:
            d_dirsync(d, "data")
            return nxt("dirsync data")
        if pc == 6:
            if not lock(m, "queue", aid):
                return []
            d_append(d, m["man"], ("cmp", tuple(a["inputs"]), out))
            a["man"] = m["man"]
            return nxt("append Compaction edit to %s" % m["man"])
        if pc == 7:
            return sync(a["man"])
        if pc == 8:
            m["ver"]["files"] = sorted((set(m["ver"]["files"]) - set(a["inputs"]))
                                       | {out})
            unlock(m, "queue", aid)
            return nxt("install version")
        if pc in (9, 10):
            f = a["inputs"][pc - 9]
            d_unlink(d, f)
            return nxt("delete input %s" % f)
        if pc == 11:
            d_dirsync(d, "data")
            return nxt("dirsync data", done=True)

    if k == "switcher":
        if pc == 0:
            if rules["serial_queue"] and not lock(m, "queue", aid):
                return []
            a["snap"] = copy.deepcopy(m["ver"])
            a["old"] = m["man"]
            a["new"] = "MANIFEST.%d" % (max(seg_no(n) for n in d["names"]
                                            if n.startswith("MANIFEST.")) + 1)
            return nxt("take snapshot of the version for %s" % a["new"])
        if pc == 1:
            d_create(d, a["new"])
            return nxt("create %s" % a["new"])
        if pc == 2:
            s = a["snap"]
            d_append(d, a["new"], ("snap", tuple(s["files"]), s["flushed"],
                                   tuple(map(tuple, s["ing"]))))
            return nxt("write snapshot")
        if pc == 3:
            return sync(a["new"])
        if pc == 4:
            d_dirsync(d, "meta")
            return nxt("dirsync meta")
        if pc == 5:
            if d_has(d, "CURRENT.tmp"):
                d_unlink(d, "CURRENT.tmp")
            d_create(d, "CURRENT.tmp")
            return nxt("create CURRENT.tmp")
        if pc == 6:
            d_append(d, "CURRENT.tmp", ("ptr", a["new"]))
            return nxt("write pointer")
        if pc == 7:
            return sync("CURRENT.tmp")
        if pc == 8:
            d_rename(d, "CURRENT.tmp", "CURRENT")
            return nxt("rename CURRENT.tmp -> CURRENT")
        if pc == 9:
            d_dirsync(d, "meta")
            return nxt("dirsync meta (CURRENT published)")
        if pc == 10:
            if not lock(m, "queue", aid):
                return []
            m["man"] = a["new"]
            unlock(m, "queue", aid)
            return nxt("switch the append target to %s" % a["new"])
        if pc == 11:
            d_unlink(d, a["old"])
            return nxt("delete %s" % a["old"])
        if pc == 12:
            d_dirsync(d, "meta")
            return nxt("dirsync meta", done=True)

    if k == "ingester":
        sst = "sst.I%d" % aid
        tmp = "tmp.I%d" % aid
        early = not rules["ack_after_install"]
        if pc == 0:
            d_create(d, tmp)
            return nxt("create %s" % tmp)
        if pc == 1:
            d_append(d, tmp, ("rows", (("x", None),)))
            return nxt("write rows")
        if pc == 2:
            return sync(tmp)
        if pc == 3:
            d_rename(d, tmp, sst)
            return nxt("rename %s -> %s" % (tmp, sst))
        if pc == 4:
            d_dirsync(d, "data")
            return nxt("dirsync data (IngestReady)")
        if pc == 5:
            if rules["wal_poison"] and m["poison"]:
                return nxt("refuses commit: WAL writer is poisoned", done=True)
            if not lock(m, "commit", aid):
                return []
            a["lsn"] = m["next_lsn"]
            m["next_lsn"] += 1
            S["ghost"]["ingests"].append([sst, a["lsn"]])
            if choice == "torn":
                wal_append(S, ("I", a["lsn"], "i", sst))
                d["ino"][d["names"][m["wal"]]]["cur"][-1] = ("T",)
                S["ghost"]["faults"] += 1
                if rules["wal_poison"]:
                    m["poison"] = True
                unlock(m, "commit", aid)
                return nxt("torn WAL write for ingest lsn %d fails" % a["lsn"],
                           done=True)
            wal_append(S, ("I", a["lsn"], "i", sst))
            return nxt("append WAL ingest commit lsn %d" % a["lsn"])
        if pc == 6:
            r = sync(m["wal"])
            if m["mode"] == "run":
                m["pend_ing"] = sorted(m["pend_ing"] + [a["lsn"]])
            return r
        if pc == 7:
            if early:
                # r5 model order: acknowledge and release before the install
                m["mt"] = sorted(m["mt"] + [["i", a["lsn"]]])
                S["ghost"]["acked"].append(["I", sst, a["lsn"]])
                unlock(m, "commit", aid)
                return nxt("ack ingest lsn %d before install" % a["lsn"])
            return nxt("prepare rows of ingest lsn %d (not yet visible)" % a["lsn"])
        if pc == 8:
            if not lock(m, "queue", aid):
                return []
            d_append(d, m["man"], ("ing", sst, a["lsn"]))
            a["man"] = m["man"]
            return nxt("append Ingest edit to %s" % m["man"])
        if pc == 9:
            return sync(a["man"])
        if pc == 10:
            m["ver"]["ing"] = sorted(m["ver"]["ing"] + [[sst, a["lsn"]]])
            m["pend_ing"].remove(a["lsn"])
            unlock(m, "queue", aid)
            if early:
                return nxt("install version", done=True)
            m["mt"] = sorted(m["mt"] + [["i", a["lsn"]]])
            S["ghost"]["acked"].append(["I", sst, a["lsn"]])
            unlock(m, "commit", aid)
            return nxt("install version, publish and ack ingest lsn %d" % a["lsn"],
                       done=True)

    if k == "closer":
        if pc == 0:
            others = [b for j, b in enumerate(S["actors"])
                      if j != aid and b["pc"] != "done"]
            # close quiesces first: background work ends and the memtable is
            # flushed before the usage slot changes (design 5.7 close)
            if others or m["mt"] or not lock(m, "commit", aid):
                return []
            d_append(d, "SLOT", ("standalone",))
            return nxt("write Standalone usage slot")
        if pc == 1:
            return sync("SLOT")
        if pc == 2:
            a["segs"] = wal_segments(d)
            return nxt("list WAL segments")
        if pc == 3:
            if a["segs"]:
                s = a["segs"].pop(0)
                d_unlink(d, s)
                return nxt("prune %s" % s, pc_to=3)
            return nxt("all WAL segments pruned")
        if pc == 4:
            d_dirsync(d, "wal")
            m["mode"] = "down"
            return nxt("dirsync wal (closed)", done=True)

    raise AssertionError((k, pc))


# ---------------------------------------------------------------- checking

def visible_rows(d, mem):
    rows = set()
    for f in mem["ver"]["files"]:
        for rec in d_read(d, f):
            rows |= {tuple(r) for r in rec[1]}
    for f, lsn in mem["ver"]["ing"]:
        for rec in d_read(d, f):
            rows |= {(r[0], lsn) for r in rec[1]}
    rows |= {tuple(r) for r in mem["mt"]}
    for imm in mem.get("mt_imm", {}).values():
        rows |= {tuple(r) for r in imm}
    return rows


def check_acked(S, rows, when):
    for kind, a, b in S["ghost"]["acked"]:
        if kind == "C" and (a, b) not in rows:
            return "acknowledged commit %s: key %s lsn %d" % (when, a, b)
        if kind == "I" and (("x", b) not in rows or ("i", b) not in rows):
            return "acknowledged ingest %s: lsn %d" % (when, b)
    return None


def check_running(S):
    """While the process runs, what was acknowledged is visible."""
    if S["mem"]["mode"] != "run":
        return None
    return check_acked(S, visible_rows(S["disk"], S["mem"]), "not visible while open")


def check_final(S, rules):
    """Open the database from the disk as it is and check the invariants."""
    d = copy.deepcopy(S["disk"])
    try:
        ops, mem = recovery_plan(d, rules)
    except RecoveryError as e:
        return "recovery fails on a healthy history: %s" % e
    for op in ops:
        run_op(d, op)
    rows = visible_rows(d, mem)
    msg = check_acked(S, rows, "lost")
    if msg:
        return msg
    for f, lsn in S["ghost"]["ingests"]:
        if (("x", lsn) in rows) != (("i", lsn) in rows):
            return "ingest lsn %d only partly visible" % lsn
    if rows and mem["next_lsn"] <= max(l for _, l in rows):
        return "next lsn %d would reuse a visible lsn" % mem["next_lsn"]
    return None


# ---------------------------------------------------------------- explorer

FAULT_STEPS = {
    "writer": {0: "torn", 1: "wbfail"},
    "ingester": {5: "torn", 6: "wbfail", 9: "wbfail"},
    "compactor": {7: "wbfail"},
    "flusher": {11: "wbfail"},
}


def successors(S, rules, cfg):
    m = S["mem"]
    out = []
    if m["mode"] == "failed":
        return out
    can_crash = S["ghost"]["crashes"] < cfg["crashes"]
    if m["mode"] == "recover":
        a = S["actors"][0]
        if a["pc"] == 0:
            T = copy.deepcopy(S)
            try:
                ops, mem = recovery_plan(T["disk"], rules)
                T["actors"][0] = {"k": "rec", "pc": 1, "ops": ops, "mem": mem}
                out.append(("recovery: read and plan %d operations" % len(ops), T))
            except RecoveryError as e:
                T["mem"]["mode"] = "failed"
                T["ghost"]["error"] = str(e)
                out.append(("recovery fails: %s" % e, T))
        else:
            T = copy.deepcopy(S)
            ra = T["actors"][0]
            if ra["pc"] - 1 < len(ra["ops"]):
                op = ra["ops"][ra["pc"] - 1]
                run_op(T["disk"], op)
                ra["pc"] += 1
                out.append(("recovery: %s" % " ".join(map(str, op)), T))
            else:
                T["mem"] = ra["mem"]
                T["actors"] = []
                if not T["ghost"]["resumed"] and cfg["after"]:
                    T["ghost"]["resumed"] = True
                    T["actors"] = [copy.deepcopy(x) for x in cfg["after"]]
                out.append(("recovery: open for writes", T))
    elif m["mode"] == "run":
        for aid, a in enumerate(S["actors"]):
            if a["pc"] == "done":
                continue
            choices = [None]
            fault = FAULT_STEPS.get(a["k"], {}).get(a["pc"])
            if fault and fault in cfg["fault_kinds"] and S["ghost"]["faults"] < cfg["faults"]:
                choices.append(fault)
            for c in choices:
                T = copy.deepcopy(S)
                out += step_actor(T, aid, rules, c)
    if can_crash and m["mode"] in ("run", "recover", "down", "halted"):
        T = copy.deepcopy(S)
        T["ghost"]["crashes"] += 1
        T["mem"] = {"mode": "recover"}
        T["actors"] = [{"k": "rec", "pc": 0}]
        out.append(("CRASH K (process killed)", T))
        for i, nd in enumerate(power_loss_outcomes(S["disk"])):
            T = copy.deepcopy(S)
            T["ghost"]["crashes"] += 1
            T["disk"] = nd
            T["mem"] = {"mode": "recover"}
            T["actors"] = [{"k": "rec", "pc": 0}]
            out.append(("CRASH P (power loss, outcome %d)" % i, T))
    for _, T in out:
        d_gc(T["disk"])
    return out


def explore(scenario, rules, limit=3_000_000):
    """Breadth-first search. Returns (states, trace or None, message)."""
    S0 = scenario["init"]()
    cfg = {"crashes": scenario.get("crashes", 2), "faults": scenario.get("faults", 0),
           "fault_kinds": scenario.get("fault_kinds", ("torn", "wbfail")),
           "after": scenario.get("after", [])}
    k0 = freeze(S0)
    parent = {k0: None}
    queue = deque([S0])
    while queue:
        S = queue.popleft()
        key = freeze(S)
        msg = None
        if S["mem"]["mode"] == "failed":
            msg = "recovery fails on a healthy history: %s" % S["ghost"]["error"]
        if not msg:
            msg = check_running(S)
        succ = [] if msg else successors(S, rules, cfg)
        if not msg:
            mode = S["mem"]["mode"]
            active = [a for a in S.get("actors", []) if a["pc"] != "done"]
            progress = [x for x in succ if not x[0].startswith("CRASH")]
            if mode in ("run", "down", "halted") and not progress:
                if active and mode == "run":
                    msg = "deadlock: %s cannot proceed" % ", ".join(
                        a["k"] for a in active)
                else:
                    msg = check_final(S, rules)
        if msg:
            trace = []
            while parent[key] is not None:
                key, label = parent[key]
                trace.append(label)
            return len(parent), list(reversed(trace)), msg
        for label, T in succ:
            kt = freeze(T)
            if kt not in parent:
                parent[kt] = (key, label)
                queue.append(T)
                if len(parent) > limit:
                    raise RuntimeError("state limit exceeded")
    return len(parent), None, None


# ---------------------------------------------------------------- scenarios

def base(files=(), rows=None, flushed=0, acked=()):
    d = disk_new()
    d_create(d, "SLOT")
    d_append(d, "SLOT", ("attached",))
    for f in files:
        d_create(d, f)
        d_append(d, f, ("rows", tuple(rows[f])))
    d_create(d, "MANIFEST.1")
    d_append(d, "MANIFEST.1", ("snap", tuple(files), flushed, ()))
    d_create(d, "CURRENT")
    d_append(d, "CURRENT", ("ptr", "MANIFEST.1"))
    d_create(d, "wal.1")
    d_append(d, "wal.1", ("H", flushed + 1, 0))
    for name in list(d["names"]):
        d_fsync(d, name)
    for dname in ("meta", "wal", "data"):
        d_dirsync(d, dname)
    mem = {"mode": "run",
           "ver": {"files": sorted(files), "flushed": flushed, "ing": []},
           "mt": [], "next_lsn": flushed + 1, "man": "MANIFEST.1",
           "wal": "wal.1", "poison": False, "epoch": 0,
           "locks": {"commit": None, "queue": None}, "pend_ing": [], "imm": []}
    return {"disk": d, "mem": mem, "actors": [],
            "ghost": {"acked": [list(a) for a in acked], "ingests": [],
                      "crashes": 0, "faults": 0, "error": None, "resumed": False}}


def with_actors(S, *actors):
    S["actors"] = list(actors)
    return S


def committed(S, key):
    """Run one commit to completion during setup."""
    m, d = S["mem"], S["disk"]
    lsn = m["next_lsn"]
    m["next_lsn"] += 1
    d_append(d, m["wal"], ("C", lsn, key))
    d_fsync(d, m["wal"])
    m["mt"] = sorted(m["mt"] + [[key, lsn]])
    S["ghost"]["acked"].append(["C", key, lsn])
    return S


TWO_FILES = dict(files=("sst.A", "sst.B"),
                 rows={"sst.A": (("a", 1),), "sst.B": (("b", 2),)},
                 flushed=2, acked=(("C", "a", 1), ("C", "b", 2)))

R2_OFF = {"rewrite": False, "adopt_sync": False}

SCENARIOS = {
    "ingest-adoption": {
        "doc": "r4 Blocker: kill, recovery adopts an unsynced ingest commit, power loss",
        "off": R2_OFF, "expect": "only partly visible",
        "init": lambda: with_actors(base(), actor_ingester()),
        "after": [actor_writer(["z"])],
    },
    "recovery-delete": {
        "doc": "r4 Blocker: recovery deletes inputs of an unsynced Compaction edit",
        "off": R2_OFF, "expect": "missing file",
        "init": lambda: with_actors(base(**TWO_FILES), actor_compactor()),
    },
    "close-prune": {
        "doc": "r4 Blocker: recovery prunes the WAL on an unsynced Standalone slot",
        "off": R2_OFF, "expect": "IncompleteBase",
        "init": lambda: with_actors(base(), actor_closer()),
    },
    "wbfail-ingest": {
        "doc": "r5 Blocker 1: writeback error on the ingest commit, kill, recovery, power loss",
        "off": {"rewrite": False}, "expect": "only partly visible",
        "faults": 1, "fault_kinds": ("wbfail",),
        "init": lambda: with_actors(base(), actor_ingester()),
    },
    "wbfail-compact": {
        "doc": "r5 Blocker 1: writeback error on a Compaction edit, kill, recovery deletes inputs, power loss",
        "off": {"rewrite": False}, "expect": "missing file",
        "faults": 1, "fault_kinds": ("wbfail",),
        "init": lambda: with_actors(base(**TWO_FILES), actor_compactor()),
    },
    "wbfail-resume": {
        "doc": "r5 Blocker 1: writeback error on a commit, recovery, more commits, power loss",
        "off": {"rewrite": False}, "expect": "acknowledged commit",
        "faults": 1, "fault_kinds": ("wbfail",),
        "init": lambda: with_actors(committed(base(), "a"), actor_writer(["b"])),
        "after": [actor_writer(["c"])],
    },
    "switch-vs-flush": {
        "doc": "r4 Blocker: manifest switch copies the version while Flush retires the WAL",
        "off": {"serial_queue": False}, "expect": "gap",
        "crashes": 1,
        "init": lambda: with_actors(committed(base(), "a"), actor_flusher(),
                                    actor_switcher()),
    },
    "ingest-ack": {
        "doc": "r5 High: an ingest acknowledged before it is installed",
        "off": {"ack_after_install": False}, "expect": "acknowledged ingest not visible",
        "crashes": 0,
        "init": lambda: with_actors(base(), actor_ingester(), actor_writer(["z"])),
    },
    "two-flushes": {
        "doc": "r5 Medium: two Flushes installed out of memtable order",
        "off": {"fifo_install": False}, "expect": "acknowledged commit",
        "crashes": 1,
        "init": lambda: with_actors(committed(base(), "a"), actor_flusher(),
                                    actor_writer(["b"]), actor_flusher()),
    },
    "active-wal": {
        "doc": "r4 High: Flush retires the only WAL segment before the next one exists",
        "off": {"wal_owner": False}, "expect": "IncompleteBase",
        "crashes": 1,
        "init": lambda: with_actors(committed(base(), "a"), actor_flusher()),
    },
    "torn-write": {
        "doc": "r4 High: a commit acked after a torn WAL record; resume after recovery",
        "off": {"wal_poison": False}, "expect": "acknowledged commit",
        "crashes": 1, "faults": 1, "fault_kinds": ("torn",),
        "init": lambda: with_actors(base(), actor_writer(["a", "b"])),
        "after": [actor_writer(["c"])],
    },
    "torn-ingest": {
        "doc": "a torn WAL write of an ingest commit, then a commit",
        "crashes": 1, "faults": 1, "fault_kinds": ("torn",),
        "init": lambda: with_actors(base(), actor_ingester(), actor_writer(["b"])),
    },
    "ingest-flush": {
        "doc": "ingest and Flush in parallel with two crashes",
        "init": lambda: with_actors(committed(base(), "c"), actor_ingester(),
                                    actor_flusher()),
    },
    "compact-ingest": {
        "doc": "Compaction and ingest in parallel with two crashes",
        "init": lambda: with_actors(base(**TWO_FILES), actor_compactor(),
                                    actor_ingester()),
    },
    "writer-ingest-switch": {
        "doc": "commits, ingest and manifest switch in parallel with two crashes",
        "init": lambda: with_actors(base(), actor_writer(["a"]), actor_ingester(),
                                    actor_switcher()),
    },
    "flush-switch-close": {
        "doc": "Flush and manifest switch in parallel, then close, with two crashes",
        "init": lambda: with_actors(committed(base(), "a"), actor_flusher(),
                                    actor_switcher(), actor_closer()),
    },
}


def run(names=None, out=print):
    """Explore the scenarios; return a list of result dicts."""
    results = []
    for name in names or list(SCENARIOS):
        sc = SCENARIOS[name]
        states, trace, msg = explore(sc, R6_RULES)
        r = {"name": name, "states": states, "trace": trace, "msg": msg}
        out("%-21s r6 rules: %s (%d states) - %s" % (
            name, "no counterexample" if trace is None else "COUNTEREXAMPLE",
            states, sc["doc"]))
        if trace is not None:
            out("    " + msg)
            for line in trace:
                out("      " + line)
        if "off" in sc:
            off = dict(R6_RULES, **sc["off"])
            s2, t2, m2 = explore(sc, off)
            r.update(off_states=s2, off_trace=t2, off_msg=m2)
            out("%-21s without %s: %s (%d states)" % (
                "", "+".join(sorted(sc["off"])), m2 or "no counterexample", s2))
            for line in t2 or []:
                out("      " + line)
        results.append(r)
    return results


def main(argv):
    results = run(argv[1:] or None)
    ok = all(r["trace"] is None for r in results) and all(
        r.get("off_trace") is not None and SCENARIOS[r["name"]]["expect"] in r["off_msg"]
        for r in results if "off" in SCENARIOS[r["name"]])
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
