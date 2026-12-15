"""Small state model for design/storage-layer-boundaries-design.md (r5).

This is a verification appendix for the design document, not an implementation.
It explores every interleaving of a few concurrent procedures (commit, flush,
compaction, manifest switch, ingest, close) and every crash point, and checks
that acknowledged commits survive and that recovery never adopts a state that
a later power loss can take back.

Fault model
-----------
* Each file has a current content (what the process reads, kept by the page
  cache) and a durable content (what survives power loss). ``fsync(file)``
  makes the current content durable. It does not make the file's *name*
  durable.
* Directory operations (create, rename, unlink) change the visible names at
  once. ``dirsync()`` makes all of them durable.
* ``K`` (process kill) loses memory only. The disk keeps the current content
  and the visible names.
* ``P`` (power loss) keeps the durable names plus any prefix of the pending
  directory operations, and for each file any content between the durable
  content and the current content (any prefix of the appended records, or
  either version after a truncation).
* A write may be torn: a partial WAL record (``T``) is written and the call
  fails. Records are otherwise atomic, as with length and CRC framing.
* An ``fsync`` failure is not modelled separately. Under rule R2 a sync
  failure halts the process, so its outcomes are "kill before the sync" and
  "kill after the sync", which are already crash points of the model.

Rules (design section 3.6)
--------------------------
* ``serial_queue`` (R1): every change to the version record, including the
  manifest switch, goes through one serialized queue. The snapshot written to
  a new manifest is taken inside the queue.
* ``adopt_sync`` (R2): before recovery installs, deletes, prunes or accepts
  writes on the basis of a record it read, it syncs that record and the
  directory (WAL, manifest, CURRENT, usage slot).
* ``wal_owner`` (R2): the new WAL segment's name and header are durable
  before an older segment can be retired, and the active segment is never
  retired.
* ``wal_poison`` (R2): after a torn or failed WAL write, no record is appended
  until recovery has re-established the tail.

Run ``python3 -B scripts/verification/storage_boundaries_model.py`` to
explore every scenario under the r5 rules and, for each rule, show the
counterexample found when that rule alone is switched off.
"""

from __future__ import annotations

import copy
import sys
from collections import deque

R5_RULES = {
    "serial_queue": True,
    "adopt_sync": True,
    "wal_owner": True,
    "wal_poison": True,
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


# ---------------------------------------------------------------- disk model

def disk_new():
    return {"ino": {}, "names": {}, "dnames": {}, "pend": [], "nino": 0}


def d_create(d, name):
    assert name not in d["names"], name
    i = d["nino"]
    d["nino"] += 1
    d["ino"][i] = {"cur": [], "dur": []}
    d["names"][name] = i
    d["pend"].append(("link", name, i))


def d_append(d, name, rec):
    d["ino"][d["names"][name]]["cur"].append(rec)


def d_fsync(d, name):
    node = d["ino"][d["names"][name]]
    node["dur"] = list(node["cur"])


def d_trunc(d, name, n):
    node = d["ino"][d["names"][name]]
    node["cur"] = node["cur"][:n]


def d_rename(d, a, b):
    d["names"][b] = d["names"].pop(a)
    d["pend"].append(("ren", a, b))


def d_unlink(d, name):
    d["names"].pop(name)
    d["pend"].append(("unl", name))


def d_dirsync(d):
    d["dnames"] = dict(d["names"])
    d["pend"] = []


def d_read(d, name):
    return list(d["ino"][d["names"][name]]["cur"])


def d_has(d, name):
    return name in d["names"]


def d_gc(d):
    live = set(d["names"].values()) | set(d["dnames"].values())
    for _, *rest in d["pend"]:
        if len(rest) == 2 and isinstance(rest[1], int):
            live.add(rest[1])
    d["ino"] = {i: n for i, n in d["ino"].items() if i in live}


def apply_dirops(names, ops):
    names = dict(names)
    for op in ops:
        if op[0] == "link":
            names[op[1]] = op[2]
        elif op[0] == "ren":
            if op[1] in names:
                names[op[2]] = names.pop(op[1])
        elif op[0] == "unl":
            names.pop(op[1], None)
    return names


def power_loss_outcomes(d):
    """Every disk that can be found after a power loss."""
    outs = []
    for k in range(len(d["pend"]) + 1):
        names = apply_dirops(d["dnames"], d["pend"][:k])
        inos = sorted(set(names.values()))
        choices = []
        for i in inos:
            cur, dur = d["ino"][i]["cur"], d["ino"][i]["dur"]
            if cur[: len(dur)] == dur:
                opts = [cur[:j] for j in range(len(dur), len(cur) + 1)]
            else:
                opts = [dur, cur]
            choices.append(opts)
        combos = [[]]
        for opts in choices:
            combos = [c + [o] for c in combos for o in opts]
        for combo in combos:
            nd = {"ino": {}, "names": dict(names), "dnames": dict(names),
                  "pend": [], "nino": d["nino"]}
            for i, content in zip(inos, combo):
                nd["ino"][i] = {"cur": list(content), "dur": list(content)}
            outs.append(nd)
    return outs


# ---------------------------------------------------------------- recovery

def read_version(d, man):
    """Fold a manifest into a version: files, flushed lsn, ingested files."""
    ver = None
    for rec in d_read(d, man):
        if rec[0] == "snap":
            ver = {"files": list(rec[1]), "flushed": rec[2], "ing": list(rec[3])}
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


def recovery_plan(d, rules):
    """Return (ops, mem) for recovery, or raise RecoveryError.

    Order (design 5.5.1): usage slot and base -> version -> WAL check and
    truncation -> file check -> replay -> classify and delete -> start.
    Under R2 every record adopted from the disk is synced before the first
    action that depends on it.
    """
    ops = []
    slot = d_read(d, "SLOT")[-1][0] if d_has(d, "SLOT") else "attached"
    if not d_has(d, "CURRENT"):
        raise RecoveryError("no CURRENT")
    man = d_read(d, "CURRENT")[-1][1]
    if not d_has(d, man):
        raise RecoveryError("CURRENT points to a missing manifest")
    ver = read_version(d, man)
    for f in ver["files"] + [f for f, _ in ver["ing"]]:
        if not d_has(d, f):
            raise RecoveryError("version references missing file " + f)
    if rules["adopt_sync"]:
        ops += [("fsync", man), ("fsync", "CURRENT"), ("fsync", "SLOT"),
                ("dirsync",)]

    segs = wal_segments(d)
    empty = [s for s in segs if not d_read(d, s)]
    if empty:
        # A segment whose header never reached the disk holds no record. Only
        # the newest segment can be in that state (it is being created).
        if empty != segs[-1:]:
            raise RecoveryError("WAL segment without header before the tail")
        ops += [("unlink", empty[0]), ("dirsync",)]
        segs = segs[:-1]
    records = []
    torn = False
    for s in segs:
        recs = d_read(d, s)
        for j, rec in enumerate(recs):
            if rec[0] == "T":
                ops.append(("trunc", s, j))
                torn = True
                break
            records.append(rec)
        if torn:
            break
    if torn:
        # Segments after a torn record cannot be trusted as a contiguous tail.
        later = segs[segs.index(s) + 1:]
        for s2 in later:
            ops.append(("unlink", s2))
        segs = segs[: segs.index(s) + 1]
        ops.append(("dirsync",))
    if rules["adopt_sync"]:
        ops += [("fsync", s) for s in segs]

    commits = [r for r in records if r[0] in ("C", "I")]
    max_lsn = max([r[1] for r in commits] + [ver["flushed"]]
                  + [l for _, l in ver["ing"]] + [0])
    mem_wal = segs[-1] if segs else None

    if slot == "standalone":
        if any(r[1] > ver["flushed"] for r in commits):
            raise RecoveryError("standalone container with newer WAL commits")
        for s in segs:
            ops.append(("unlink", s))
        ops.append(("dirsync",))
        new = "wal.%d" % ((seg_no(segs[-1]) if segs else 0) + 1)
        ops += [("create", new), ("append", new, ("H", max_lsn + 1)),
                ("fsync", new), ("dirsync",),
                ("append", "SLOT", ("attached",)), ("fsync", "SLOT")]
        mem_wal = new
        commits = []
    else:
        if not segs:
            raise RecoveryError("attached container without WAL (IncompleteBase)")
        heads = [d_read(d, s)[0][1] for s in segs]
        if heads[0] > ver["flushed"] + 1:
            raise RecoveryError("WAL starts after flushed_lsn + 1 (gap)")

    mt = []
    max_ing = max([l for _, l in ver["ing"]] + [0])
    for rec in commits:
        if rec[1] > ver["flushed"]:
            mt.append([rec[2], rec[1]])
        if rec[0] == "I" and rec[1] > max_ing:
            if not d_has(d, rec[3]):
                raise RecoveryError("committed ingest file missing " + rec[3])
            ops += [("append", man, ("ing", rec[3], rec[1])), ("fsync", man)]
            ver["ing"] = sorted(ver["ing"] + [[rec[3], rec[1]]])

    keep = set(ver["files"]) | {f for f, _ in ver["ing"]}
    keep |= {"SLOT", "CURRENT", man} | set(segs)
    if slot == "standalone":
        keep.add(mem_wal)
    garbage = sorted(n for n in d["names"] if n not in keep
                     and not n.startswith("wal."))
    for g in garbage:
        ops.append(("unlink", g))
    if garbage:
        ops.append(("dirsync",))

    mem = {"mode": "run", "ver": ver, "mt": sorted(mt), "next_lsn": max_lsn + 1,
           "man": man, "wal": mem_wal, "poison": False,
           "locks": {"commit": None, "queue": None}, "pend_ing": []}
    return ops, mem


def run_op(d, op):
    kind = op[0]
    if kind == "fsync":
        if d_has(d, op[1]):
            d_fsync(d, op[1])
    elif kind == "dirsync":
        d_dirsync(d)
    elif kind == "trunc":
        d_trunc(d, op[1], op[2])
    elif kind == "unlink":
        d_unlink(d, op[1])
    elif kind == "create":
        d_create(d, op[1])
    elif kind == "append":
        d_append(d, op[1], op[2])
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
    """Append a WAL record to the active segment, creating it lazily (r4)."""
    d, m = S["disk"], S["mem"]
    if not d_has(d, m["wal"]):
        d_create(d, m["wal"])
        d_append(d, m["wal"], ("H", rec[1]))
    d_append(d, m["wal"], rec)


def step_actor(S, aid, rules, choice):
    """Advance actor ``aid`` by one atomic step.

    Returns a list of (label, new_state) or [] when the actor is blocked.
    ``choice`` is used only for fault injection on WAL writes.
    """
    a = S["actors"][aid]
    m, d = S["mem"], S["disk"]
    k, pc = a["k"], a["pc"]
    name = "%s#%d" % (k, aid)

    def nxt(label, pc_to=None, done=False):
        a["pc"] = pc_to if pc_to is not None else pc + 1
        if done:
            a["pc"] = "done"
        return [(name + ": " + label, S)]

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
                rec = d["ino"][d["names"][m["wal"]]]["cur"]
                rec[-1] = ("T",)
                S["ghost"]["faults"] += 1
                if rules["wal_poison"]:
                    m["poison"] = True
                unlock(m, "commit", aid)
                a["i"] += 1
                return nxt("torn WAL write for lsn %d fails" % a["lsn"], pc_to=0)
            wal_append(S, ("C", a["lsn"], a["keys"][a["i"]]))
            return nxt("append WAL commit lsn %d" % a["lsn"])
        if pc == 1:
            d_fsync(d, m["wal"])
            return nxt("fsync %s" % m["wal"])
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
            a["new"] = "wal.%d" % (seg_no(m["wal"]) + 1)
            m["wal"] = a["new"]
            if not a["imm"]:
                unlock(m, "commit", aid)
                return nxt("nothing to flush", done=True)
            if rules["wal_owner"]:
                return nxt("switch memtable up to lsn %d" % a["upto"])
            unlock(m, "commit", aid)
            return nxt("switch memtable up to lsn %d (new WAL created lazily)"
                       % a["upto"], pc_to=5)
        if pc == 1:
            d_create(d, a["new"])
            return nxt("create %s" % a["new"])
        if pc == 2:
            d_append(d, a["new"], ("H", a["upto"] + 1))
            return nxt("write header of %s" % a["new"])
        if pc == 3:
            d_fsync(d, a["new"])
            return nxt("fsync %s" % a["new"])
        if pc == 4:
            d_dirsync(d)
            unlock(m, "commit", aid)
            return nxt("dirsync (new WAL segment owns the tail)")
        if pc == 5:
            d_create(d, tmp)
            return nxt("create %s" % tmp)
        if pc == 6:
            d_append(d, tmp, ("rows", tuple(map(tuple, a["imm"]))))
            return nxt("write rows to %s" % tmp)
        if pc == 7:
            d_fsync(d, tmp)
            return nxt("fsync %s" % tmp)
        if pc == 8:
            d_rename(d, tmp, sst)
            return nxt("rename %s -> %s" % (tmp, sst))
        if pc == 9:
            d_dirsync(d)
            return nxt("dirsync")
        if pc == 10:
            if not lock(m, "queue", aid):
                return []
            d_append(d, m["man"], ("add", sst, a["upto"]))
            a["man"] = m["man"]
            return nxt("append Flush edit to %s" % m["man"])
        if pc == 11:
            d_fsync(d, a["man"])
            return nxt("fsync %s" % a["man"])
        if pc == 12:
            m["ver"]["files"] = sorted(set(m["ver"]["files"]) | {sst})
            m["ver"]["flushed"] = max(m["ver"]["flushed"], a["upto"])
            unlock(m, "queue", aid)
            keep = min([m["ver"]["flushed"] + 1] + m["pend_ing"])
            dead = []
            for s in wal_segments(d):
                if s == m["wal"]:
                    continue
                recs = d_read(d, s)
                last = max([r[1] for r in recs if r[0] in ("C", "I")]
                           + [recs[0][1] - 1])
                if last < keep:
                    dead.append(s)
            a["dead"] = dead
            return nxt("install version (flushed_lsn %d)" % a["upto"])
        if pc == 13:
            if not a["dead"]:
                return nxt("no WAL segment to retire", done=True)
            s = a["dead"].pop(0)
            d_unlink(d, s)
            return nxt("retire %s" % s, pc_to=13 if a["dead"] else 14)
        if pc == 14:
            d_dirsync(d)
            return nxt("dirsync", done=True)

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
            d_fsync(d, tmp)
            return nxt("fsync %s" % tmp)
        if pc == 4:
            d_rename(d, tmp, out)
            return nxt("rename %s -> %s" % (tmp, out))
        if pc == 5:
            d_dirsync(d)
            return nxt("dirsync")
        if pc == 6:
            if not lock(m, "queue", aid):
                return []
            d_append(d, m["man"], ("cmp", tuple(a["inputs"]), out))
            a["man"] = m["man"]
            return nxt("append Compaction edit to %s" % m["man"])
        if pc == 7:
            d_fsync(d, a["man"])
            return nxt("fsync %s" % a["man"])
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
            d_dirsync(d)
            return nxt("dirsync", done=True)

    if k == "switcher":
        if pc == 0:
            if rules["serial_queue"] and not lock(m, "queue", aid):
                return []
            a["snap"] = copy.deepcopy(m["ver"])
            a["old"] = m["man"]
            a["new"] = "MANIFEST.%d" % (seg_no(m["man"]) + 1)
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
            d_fsync(d, a["new"])
            return nxt("fsync %s" % a["new"])
        if pc == 4:
            d_dirsync(d)
            return nxt("dirsync")
        if pc == 5:
            d_create(d, "CURRENT.tmp")
            return nxt("create CURRENT.tmp")
        if pc == 6:
            d_append(d, "CURRENT.tmp", ("ptr", a["new"]))
            return nxt("write pointer")
        if pc == 7:
            d_fsync(d, "CURRENT.tmp")
            return nxt("fsync CURRENT.tmp")
        if pc == 8:
            d_rename(d, "CURRENT.tmp", "CURRENT")
            return nxt("rename CURRENT.tmp -> CURRENT")
        if pc == 9:
            d_dirsync(d)
            return nxt("dirsync (CURRENT published)")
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
            d_dirsync(d)
            return nxt("dirsync", done=True)

    if k == "ingester":
        sst = "sst.I%d" % aid
        tmp = "tmp.I%d" % aid
        if pc == 0:
            d_create(d, tmp)
            return nxt("create %s" % tmp)
        if pc == 1:
            d_append(d, tmp, ("rows", (("x", None),)))
            return nxt("write rows")
        if pc == 2:
            d_fsync(d, tmp)
            return nxt("fsync %s" % tmp)
        if pc == 3:
            d_rename(d, tmp, sst)
            return nxt("rename %s -> %s" % (tmp, sst))
        if pc == 4:
            d_dirsync(d)
            return nxt("dirsync (IngestReady)")
        if pc == 5:
            if rules["wal_poison"] and m["poison"]:
                return nxt("refuses commit: WAL writer is poisoned", done=True)
            if not lock(m, "commit", aid):
                return []
            a["lsn"] = m["next_lsn"]
            m["next_lsn"] += 1
            wal_append(S, ("I", a["lsn"], "i", sst))
            S["ghost"]["ingests"].append([sst, a["lsn"]])
            return nxt("append WAL ingest commit lsn %d" % a["lsn"])
        if pc == 6:
            d_fsync(d, m["wal"])
            return nxt("fsync %s" % m["wal"])
        if pc == 7:
            m["mt"] = sorted(m["mt"] + [["i", a["lsn"]]])
            m["pend_ing"] = sorted(m["pend_ing"] + [a["lsn"]])
            S["ghost"]["acked"].append(["I", sst, a["lsn"]])
            unlock(m, "commit", aid)
            return nxt("apply and ack ingest lsn %d" % a["lsn"])
        if pc == 8:
            if not lock(m, "queue", aid):
                return []
            d_append(d, m["man"], ("ing", sst, a["lsn"]))
            a["man"] = m["man"]
            return nxt("append Ingest edit to %s" % m["man"])
        if pc == 9:
            d_fsync(d, a["man"])
            return nxt("fsync %s" % a["man"])
        if pc == 10:
            m["ver"]["ing"] = sorted(m["ver"]["ing"] + [[sst, a["lsn"]]])
            m["pend_ing"].remove(a["lsn"])
            unlock(m, "queue", aid)
            return nxt("install version", done=True)

    if k == "closer":
        if pc == 0:
            others = [b for j, b in enumerate(S["actors"])
                      if j != aid and b["pc"] != "done"]
            # close quiesces first: background work ends and the memtable is
            # flushed before the usage slot changes (design 5.7 close step 1-4)
            if others or m["mt"] or not lock(m, "commit", aid):
                return []
            d_append(d, "SLOT", ("standalone",))
            return nxt("write Standalone usage slot")
        if pc == 1:
            d_fsync(d, "SLOT")
            return nxt("fsync SLOT")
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
            d_dirsync(d)
            m["mode"] = "down"
            return nxt("dirsync (closed)", done=True)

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
    return rows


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
    for kind, a, b in S["ghost"]["acked"]:
        if kind == "C" and (a, b) not in rows:
            return "acknowledged commit lost: key %s lsn %d" % (a, b)
        if kind == "I" and (("x", b) not in rows or ("i", b) not in rows):
            return "acknowledged ingest lsn %d not fully visible" % b
    for f, lsn in S["ghost"]["ingests"]:
        if (("x", lsn) in rows) != (("i", lsn) in rows):
            return "ingest lsn %d only partly visible" % lsn
    if rows and mem["next_lsn"] <= max(l for _, l in rows):
        return "next lsn %d would reuse a visible lsn" % mem["next_lsn"]
    return None


# ---------------------------------------------------------------- explorer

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
                out.append(("recovery: open for writes", T))
    elif m["mode"] == "run":
        for aid, a in enumerate(S["actors"]):
            if a["pc"] == "done":
                continue
            choices = [None]
            if (a["k"] == "writer" and a["pc"] == 0
                    and S["ghost"]["faults"] < cfg["faults"]):
                choices.append("torn")
            for c in choices:
                T = copy.deepcopy(S)
                out += step_actor(T, aid, rules, c)
    if can_crash and m["mode"] in ("run", "recover", "down"):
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


def explore(scenario, rules, limit=2_000_000):
    """Breadth-first search. Returns (states, trace or None, message)."""
    S0 = scenario["init"]()
    cfg = {"crashes": scenario.get("crashes", 2), "faults": scenario.get("faults", 0)}
    k0 = freeze(S0)
    parent = {k0: None}
    queue = deque([S0])
    while queue:
        S = queue.popleft()
        key = freeze(S)
        msg = None
        if S["mem"]["mode"] == "failed":
            msg = "recovery fails on a healthy history: %s" % S["ghost"]["error"]
        succ = [] if msg else successors(S, rules, cfg)
        if not msg:
            active = [a for a in S.get("actors", []) if a["pc"] != "done"]
            progress = [x for x in succ if not x[0].startswith("CRASH")]
            if S["mem"]["mode"] in ("run", "down") and not progress:
                if active:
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

def base(files=(), rows=None, flushed=0, acked=(), next_lsn=None):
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
    d_append(d, "wal.1", ("H", flushed + 1))
    for name in list(d["names"]):
        d_fsync(d, name)
    d_dirsync(d)
    mem = {"mode": "run",
           "ver": {"files": sorted(files), "flushed": flushed, "ing": []},
           "mt": [], "next_lsn": next_lsn or flushed + 1, "man": "MANIFEST.1",
           "wal": "wal.1", "poison": False,
           "locks": {"commit": None, "queue": None}, "pend_ing": []}
    return {"disk": d, "mem": mem, "actors": [],
            "ghost": {"acked": [list(a) for a in acked], "ingests": [],
                      "crashes": 0, "faults": 0, "error": None}}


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

SCENARIOS = {
    "ingest-adoption": {
        "doc": "Blocker r4537: kill, recovery adopts an unsynced ingest commit, power loss",
        "rule": "adopt_sync",
        "init": lambda: with_actors(base(), actor_ingester()),
    },
    "recovery-delete": {
        "doc": "Blocker r4551(a): recovery deletes inputs of an unsynced Compaction edit",
        "rule": "adopt_sync",
        "init": lambda: with_actors(base(**TWO_FILES), actor_compactor()),
    },
    "close-prune": {
        "doc": "Blocker r4551(b): recovery prunes the WAL on an unsynced Standalone slot",
        "rule": "adopt_sync",
        "init": lambda: with_actors(base(), actor_closer()),
    },
    "switch-vs-flush": {
        "doc": "Blocker r4559: manifest switch copies the version while Flush retires the WAL",
        "rule": "serial_queue",
        "crashes": 1,
        "init": lambda: with_actors(committed(base(), "a"), actor_flusher(),
                                    actor_switcher()),
    },
    "active-wal": {
        "doc": "High r4584: Flush retires the only WAL segment before the next one exists",
        "rule": "wal_owner",
        "crashes": 1,
        "init": lambda: with_actors(committed(base(), "a"), actor_flusher()),
    },
    "torn-write": {
        "doc": "High r4638: a commit is acked after a torn WAL record",
        "rule": "wal_poison",
        "crashes": 1,
        "faults": 1,
        "init": lambda: with_actors(base(), actor_writer(["a", "b"])),
    },
    "ingest-flush": {
        "doc": "Ingest and Flush in parallel with two crashes",
        "rule": None,
        "init": lambda: with_actors(committed(base(), "c"), actor_ingester(),
                                    actor_flusher()),
    },
    "compact-ingest": {
        "doc": "Compaction and ingest in parallel with two crashes",
        "rule": None,
        "init": lambda: with_actors(base(**TWO_FILES), actor_compactor(),
                                    actor_ingester()),
    },
    "writer-ingest-switch": {
        "doc": "Commits, ingest and manifest switch in parallel with two crashes",
        "rule": None,
        "init": lambda: with_actors(base(), actor_writer(["a"]), actor_ingester(),
                                    actor_switcher()),
    },
    "flush-switch-close": {
        "doc": "Flush and manifest switch in parallel, then close, with two crashes",
        "rule": None,
        "init": lambda: with_actors(committed(base(), "a"), actor_flusher(),
                                    actor_switcher(), actor_closer()),
    },
}


def main(argv):
    names = argv[1:] or list(SCENARIOS)
    failed = False
    for name in names:
        sc = SCENARIOS[name]
        states, trace, msg = explore(sc, R5_RULES)
        status = "no counterexample" if trace is None else "COUNTEREXAMPLE"
        print("%-22s r5 rules: %s (%d states) - %s" % (name, status, states, sc["doc"]))
        if trace is not None:
            failed = True
            print("    " + msg)
            for line in trace:
                print("      " + line)
        if sc["rule"]:
            off = dict(R5_RULES, **{sc["rule"]: False})
            states, trace, msg = explore(sc, off)
            print("%-22s without %s: %s (%d states)" % (
                "", sc["rule"], msg or "no counterexample", states))
            for line in trace or []:
                print("      " + line)
            if trace is None:
                failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
