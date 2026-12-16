#!/usr/bin/env python3
"""Small state model of the r7 rules in design/storage-layer-boundaries-design.md.

r7 takes recovery and versioning as-is from the reference implementations
(fjall / lsm-tree, RocksDB; section 3.6.1 A1-A11). This model checks only what
the design adds itself: the three deviations D1-D3 (section 3.6.2) and the root
rule (section 3.3). Inside the work directory the database is abstracted to the
files the deviations touch: CURRENT (standing for v1 and its pointer), the
moved base files, one WAL file and one ingest file. Flush, Compaction, later
version files and WAL rotation follow A1-A11 and are not modelled. Recovery
Rc5-Rc6 (A6) is one step whose result is durable: the records recovery read
become a new durable WAL (standing for the recovery flush, the recovery version
and the new segment).

Fault model (section 5.9): every file has the content a process reads
(volatile) and the content that survives power loss (durable). fsync makes the
content durable. Directory operations are visible at once and become durable
when every directory they touch has been synced; a rename across two
directories survives power loss whole or not at all (premise 2). K kills the
process and keeps everything. P keeps the durable state plus, independently per
directory, any prefix of the directory operations that are not yet durable, and
for each file any state between its durable and its volatile content (a torn
state for files other than the WAL). W makes one fsync fail and leaves its
pages clean in the cache, so the content never reaches the disk.

Run: python3 -B storage_boundaries_model.py [scenario ...]
"""

import copy
import itertools
import sys
from collections import deque

TORN = "TORN"
PARENT = "P"

RULES = (
    "ready_before_move",     # Op3: CURRENT durable before Op4 moves the base in
    "x_durable_first",       # Cl5: new X durable before Cl6 retires the work dir
    "retire_durable_first",  # Cl7: sync the parent before emptying a found retire dir
    "sync_before_publish",   # Cl3: sync close.tmp before Cl4 renames it to X
    "ingest_durable_first",  # In2: ingest file name durable before the In4 record
    "export_sync",           # Ex3: sync the export file before Ex4/Ex5
    "poison",                # A9: a failed fsync is fatal, nothing is acknowledged
)
R7_RULES = frozenset(RULES)

# Labels the model prints. Each is a row id of the section 5.9 tables.
STEP_IDS = {
    "open": ("Op1", "Op2", "Op3", "Op4", "Op5", "Op6", "Op7"),
    "legacy": ("Lg1", "Lg2", "Lg3", "Lg4"),
    "commit": ("Tx2", "Tx3"),
    "ingest": ("In2", "In4"),
    "close": ("Cl1", "Cl2", "Cl3", "Cl4", "Cl5", "Cl6", "Cl7", "Cl8"),
    "export": ("Ex1", "Ex2", "Ex3", "Ex4", "Ex5", "Ex6"),
}
ALL_STEPS = frozenset(s for steps in STEP_IDS.values() for s in steps)
# Rows that contain an fsync, so W is injected there too.
SYNC_STEPS = frozenset({"Op2", "Op3", "Lg1", "Lg2", "Tx3", "In2", "In4", "Cl3", "Ex3"})
# Labels that are not rows: the model's own bookkeeping and recovery Rc1-Rc6.
AUTO_LABELS = ("", "open-done", "Rc", "reopen")

INVARIANTS = (
    "acked_visible",      # (1) every acknowledged commit and ingest is visible
    "ingest_complete",    # (2) an ingest record never names a missing file
    "recovery_succeeds",  # (3) open never fails from a state the rules produce
    "export_complete",    # (4) a reported export holds exactly the pinned rows
    "close_leaves_x",     # (5) after close only X (and export names) remain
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
    if expected is None:
        return None
    if dest_content != ("X", "E", None, expected):
        return f"export reported done but the destination is {dest_content!r}"
    return None


def inv_close_leaves_x(names, x_content, acked):
    extra = sorted(set(names) - {"X", "dest", "dtmp"})
    if extra:
        return f"after close the parent still holds {extra}"
    if not (isinstance(x_content, tuple) and x_content[0] == "X"):
        return f"after close X is {x_content!r}"
    return inv_acked_visible(acked, x_content[3])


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
    return vdirs(disk).get(d, {}).get(name)


def d_create(disk, d, name, content):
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
    disk["files"][oid]["vol"] = disk["files"][oid]["vol"] + (record,)


def d_fsync(disk, oid, fail=False):
    f = disk["files"][oid]
    if fail:
        f["lost"] = True
        return False
    if not f["lost"]:
        f["dur"] = f["vol"]
    return True


def d_rename(disk, d1, n1, d2, n2):
    """No-replace rename (section 5.8): fails when the destination exists."""
    view = vdirs(disk)
    if n2 in view[d2]:
        return False
    disk["pend"].append({"k": "rename", "d1": d1, "n1": n1, "d2": d2, "n2": n2,
                         "o": view[d1][n1], "s": []})
    return True


def d_unlink(disk, d, name):
    oid = vdirs(disk)[d][name]
    disk["pend"].append({"k": "unlink", "d": d, "n": name, "o": oid, "s": []})


def d_dsync(disk, d):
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
    """Every state P can leave, as (label, disk)."""
    pend = disk["pend"]
    names = _names(disk)
    touch = {}
    for i, op in enumerate(pend):
        for d in _touch(op):
            touch.setdefault(d, []).append(i)
    out = []
    for mask in range(1 << len(pend)):
        kept = [bool(mask >> i & 1) for i in range(len(pend))]
        if not all([kept[i] for i in idx] == sorted([kept[i] for i in idx], reverse=True)
                   for idx in touch.values()):
            continue  # per directory, only a prefix of its pending operations survives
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
            if _is_wal(f["vol"]):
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
    return isinstance(content, tuple) and bool(content) and content[0] in ("X", "X8")


def tmp_complete(disk):
    cur = read(disk, child(disk, "tmp"), "CURRENT")
    return isinstance(cur, tuple) and cur[0] == "CUR"


def recover_run(disk):
    """Rc1-Rc4: returns (rows, run_id, records) or raises RecoveryError."""
    run = child(disk, "run")
    cur = read(disk, run, "CURRENT")
    if not (isinstance(cur, tuple) and cur[0] == "CUR"):
        raise RecoveryError("NoCurrent", repr(cur))
    _, run_id, base_ident, legacy_ident = cur
    rows = set()
    for name, ident in (("base", base_ident), ("legacy", legacy_ident)):
        if ident is None:
            continue
        got = read(disk, run, name)
        if got != ident:
            raise RecoveryError("MissingFile", f"{name} is {got!r}")
        rows |= set(ident[-1])
    wal = read(disk, run, "wal")
    if not _is_wal(wal):
        raise RecoveryError("MissingFile", f"wal is {wal!r}")
    for rec in wal:
        if rec[0] == "row":
            rows.add(rec[1])
        else:
            if read(disk, run, rec[1]) != ("F", rec[1]):
                raise RecoveryError("IngestMissing", rec[1])
            rows.add("i1")
    x = read(disk, PARENT, "X")
    if x is not None and not (isinstance(x, tuple) and x[0] == "X" and x[2] == run_id):
        raise RecoveryError("AmbiguousRun", f"X beside the work dir is {x!r}")
    return tuple(sorted(rows)), run_id, wal


# ---------------------------------------------------------------- scenarios

def init_single():
    disk = new_disk()
    oid = d_create(disk, PARENT, "X", ("X", "U", "Rold", ("a",)))
    d_fsync(disk, oid)
    d_dsync(disk, PARENT)
    return disk


def init_legacy():
    disk = new_disk()
    a = d_create(disk, PARENT, "X", ("X8", "U", None, ("a",)))
    b = d_create(disk, PARENT, "Xd", ("L", ("b",)))
    d_fsync(disk, a)
    d_fsync(disk, b)
    d_dsync(disk, PARENT)
    return disk


# name: (initial disk, actors per process life, reopen after close,
#        K/P budget, W budget, what it checks)
SCENARIOS = {
    "open-close": (init_single, [("writer", "closer")], False, 2, 0,
                   "D1: Op1-Op7, Cl1-Cl8 and the root rule, two crashes"),
    "close-reopen": (init_single, [("writer", "closer"), ("closer",)], True, 1, 0,
                     "D1: open and close again the file the first close wrote"),
    "legacy": (init_legacy, [("closer",)], False, 2, 1,
               "D2: moving the v0.8 X and X.d in (Lg1-Lg4), then close"),
    "ingest": (init_single, [("ingester",), ("closer",)], False, 2, 1,
               "D3: ingest file before its WAL record (In2, In4), then close"),
    "export": (init_single, [("writer", "exporter")], False, 1, 1,
               "A11 with the D1 file: Ex1-Ex6 beside a commit"),
    "wbfail": (init_single, [("writer",), ("writer", "closer")], False, 2, 1,
               "A9: a failed fsync, a restart, later commits and close"),
}

# Rule switched off -> (scenario, invariant its counterexample breaks)
RULE_CHECKS = {
    "ready_before_move": ("open-close", "recovery_succeeds"),
    "x_durable_first": ("open-close", "recovery_succeeds"),
    "retire_durable_first": ("open-close", "recovery_succeeds"),
    "sync_before_publish": ("open-close", "recovery_succeeds"),
    "ingest_durable_first": ("ingest", "ingest_complete"),
    "export_sync": ("export", "export_complete"),
    "poison": ("wbfail", "acked_visible"),
}


def new_proc(life):
    return {"phase": "open", "life": life, "o": {}, "acts": {}, "vis": (),
            "poison": False, "run_id": None}


def initial_state(name):
    return {"disk": normalize(SCENARIOS[name][0]()),
            "proc": new_proc(0),
            "ghost": {"acked": (), "export": None, "crash": 0, "w": 0}}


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
            def fn(s, fail, n=inner[0]):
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
            rows, run_id, wal = recover_run(disk)

            def fn(s, fail, rows=rows, run_id=run_id, wal=wal):
                # Rc5-Rc6 (A6): what recovery read is durable from here on.
                run = child(s["disk"], "run")
                oid = _new_id(s["disk"], "f")
                s["disk"]["files"][oid] = {"dur": wal, "vol": wal, "lost": False}
                s["disk"]["dirs"][run]["wal"] = oid
                s["disk"]["pend"] = [op for op in s["disk"]["pend"]
                                     if not (op["k"] == "link" and op.get("d") == run and op["n"] == "wal")]
                s["proc"]["o"]["rec"] = True
                s["proc"]["vis"] = rows
                s["proc"]["run_id"] = run_id
            return "Rc", False, fn
        if "X" in names:  # Op7: a close output written before Cl6
            def fn(s, fail):
                d_unlink(s["disk"], P, "X")
                s["proc"]["o"]["need_psync"] = "Op7"
            return "Op7", False, fn
        return None

    if "tmp" in names:
        tmp = names["tmp"]
        if tmp_complete(disk):
            cur = read(disk, tmp, "CURRENT")
            legacy = cur[3] is not None
            inner = vdirs(disk)[tmp]
            for outer, inside, ident in (("X", "base", cur[2]), ("Xd", "legacy", cur[3])):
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
                s["proc"]["o"].update(need_psync=lab6, s5a=False, s5b=False)
            return lab6, False, fn
        # Not complete: garbage while the base is still outside (Op1 clears it).
        if "X" not in names:
            raise RecoveryError("MissingBase", "incomplete preparing dir and no X")
        inner = sorted(vdirs(disk)[tmp])
        if inner:
            def fn(s, fail, n=inner[0]):
                d_unlink(s["disk"], child(s["disk"], "tmp"), n)
            return "Op1", False, fn

        def fn(s, fail):
            d_unlink(s["disk"], P, "tmp")
            s["proc"]["o"]["need_psync"] = "Op1"
        return "Op1", False, fn

    if "X" in names:
        if not valid_db_file(x):
            raise RecoveryError("Unreadable", f"X is {x!r}")
        xd = read(disk, P, "Xd") if "Xd" in names else None
        if "Xd" in names and not (isinstance(xd, tuple) and xd[0] == "L"):
            raise RecoveryError("Unreadable", f"X.d is {xd!r}")
        life = st["proc"]["life"]

        def fn(s, fail, x=x, xd=xd, life=life):
            s["proc"]["o"].update(creating=True, cs=0, legacy=xd is not None,
                                  cur=("CUR", f"R{life}", x, xd))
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

    def fsync_or_stop(s, fail, name):
        if not d_fsync(s["disk"], lookup(s["disk"], tmp(s), name), fail):
            s["proc"]["phase"] = "stop"
        nxt(s)

    if cs == 0:
        return l1, False, lambda s, f: (d_mkdir(s["disk"], P, "tmp"), nxt(s))
    if cs == 1:
        return l1, False, lambda s, f: (d_dsync(s["disk"], P), nxt(s))
    if cs == 2:
        return l2, False, lambda s, f: (d_create(s["disk"], tmp(s), "wal", ()), nxt(s))
    if cs == 3:
        return l2, True, lambda s, f: fsync_or_stop(s, f, "wal")
    if cs == 4:
        return l2, False, lambda s, f: (d_dsync(s["disk"], tmp(s)), nxt(s))
    if cs == 5:
        return l3, False, lambda s, f: (d_create(s["disk"], tmp(s), "cur.tmp", o["cur"]),
                                        nxt(s, 1 if strict else 2))
    if cs == 6:
        return l3, True, lambda s, f: fsync_or_stop(s, f, "cur.tmp")
    if cs == 7:
        return l3, False, lambda s, f: (d_rename(s["disk"], tmp(s), "cur.tmp", tmp(s), "CURRENT"),
                                        nxt(s, 1 if strict else 2))
    if cs == 8:
        return l3, False, lambda s, f: (d_dsync(s["disk"], tmp(s)), nxt(s))

    def done(s, fail):
        s["proc"]["o"]["creating"] = False
    return "", False, done


# ---------------------------------------------------------------- actors

def ack(s, row):
    s["ghost"]["acked"] = tuple(sorted(set(s["ghost"]["acked"]) | {row}))
    s["proc"]["vis"] = tuple(sorted(set(s["proc"]["vis"]) | {row}))


def actor_step(st, name, rules):
    """Next step of one actor: (label, has_fsync, fn), or None when blocked or done."""
    proc = st["proc"]
    pc = proc["acts"][name]
    if pc is None:
        return None
    P = PARENT
    run = child(st["disk"], "run")

    def go(s, to):
        s["proc"]["acts"][name] = to

    def wal(s):
        return lookup(s["disk"], run, "wal")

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
            return "Tx2", False, lambda s, f: (d_append(s["disk"], wal(s), ("row", row)), go(s, 1))
        if pc == 1:
            def fn(s, fail):
                if synced_or_poison(s, fail, wal(s)):
                    ack(s, row)
                    go(s, None)
            return "Tx3", True, fn

    if name == "ingester":
        if proc["poison"]:
            return None
        if pc == 0:
            return "In2", False, lambda s, f: (d_create(s["disk"], run, "f1", ("F", "f1")), go(s, 1))
        if pc == 1:
            def fn(s, fail):
                if synced_or_poison(s, fail, lookup(s["disk"], run, "f1")):
                    go(s, 2 if "ingest_durable_first" in rules else 3)
            return "In2", True, fn
        if pc == 2:
            return "In2", False, lambda s, f: (d_dsync(s["disk"], run), go(s, 3))
        if pc == 3:
            return "In4", False, lambda s, f: (d_append(s["disk"], wal(s), ("ing", "f1")), go(s, 4))
        if pc == 4:
            def fn(s, fail):
                if synced_or_poison(s, fail, wal(s)):
                    ack(s, "i1")
                    go(s, None)
            return "In4", True, fn

    if name == "exporter":
        if pc == 0:
            def fn(s, fail):
                s["proc"]["o"]["pin"] = s["proc"]["vis"]
                go(s, 1)
            return "Ex1", False, fn
        if pc == 1:
            return "Ex2", False, lambda s, f: (d_create(s["disk"], P, "dtmp", ("X", "E", None, s["proc"]["o"]["pin"])),
                                               go(s, 2 if "export_sync" in rules else 3))
        if pc == 2:
            def fn(s, fail):
                go(s, 3 if d_fsync(s["disk"], lookup(s["disk"], P, "dtmp"), fail) else 5)
            return "Ex3", True, fn
        if pc == 3:
            return "Ex4", False, lambda s, f: go(s, 4 if d_rename(s["disk"], P, "dtmp", P, "dest") else 5)
        if pc == 4:
            def fn(s, fail):
                d_dsync(s["disk"], P)
                s["ghost"]["export"] = s["proc"]["o"]["pin"]
                go(s, 5)
            return "Ex5", False, fn
        if pc == 5:
            return "Ex6", False, lambda s, f: go(s, None)

    if name == "closer":
        if pc == 0:
            if any(p is not None for a, p in proc["acts"].items() if a != "closer"):
                return None  # Cl1 waits for the other work

            def fn(s, fail):
                if s["proc"]["poison"]:
                    s["proc"]["phase"] = "stop"
                    go(s, None)
                    return
                s["proc"]["o"]["rows"] = s["proc"]["vis"]
                go(s, 1)
            return "Cl1", False, fn
        if pc == 1:
            return "Cl2", False, lambda s, f: (d_create(s["disk"], run, "close.tmp",
                                                         ("X", "U", s["proc"]["run_id"], s["proc"]["o"]["rows"])),
                                               go(s, 2 if "sync_before_publish" in rules else 3))
        if pc == 2:
            def fn(s, fail):
                if d_fsync(s["disk"], lookup(s["disk"], run, "close.tmp"), fail):
                    go(s, 3)
                else:
                    s["proc"]["phase"] = "stop"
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
            return "Cl6", False, lambda s, f: (d_dsync(s["disk"], P), go(s, 8))
        if pc == 8:
            inner = sorted(vdirs(st["disk"])[child(st["disk"], "retire")])
            if inner:
                return "Cl7", False, lambda s, f, n=inner[0]: d_unlink(s["disk"], child(s["disk"], "retire"), n)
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
    e = inv_export_complete(g["export"], read(st["disk"], PARENT, "dest"))
    if e:
        return ("export_complete", e)
    if st["proc"]["phase"] == "closed":
        e = inv_close_leaves_x(vdirs(st["disk"])[PARENT], read(st["disk"], PARENT, "X"), g["acked"])
        if e:
            return ("close_leaves_x", e)
    return None


def successors(st, scenario, rules):
    """Yields (label, new_state, violation or None)."""
    _, lives, reopen, kp, wmax, _ = SCENARIOS[scenario]
    proc, g = st["proc"], st["ghost"]
    moves = []
    if proc["phase"] == "open":
        try:
            step = opener_step(st, rules)
        except RecoveryError as err:
            v = inv_ingest_complete(err)
            yield "open", None, (("ingest_complete", v) if v else
                                 ("recovery_succeeds", inv_recovery_succeeds(err)))
            return
        if step is None:
            v = inv_acked_visible(g["acked"], proc["vis"])
            if v:
                yield "open-done", None, ("acked_visible", v)
                return

            def fn(s, fail):
                p = s["proc"]
                acts = lives[p["life"]] if p["life"] < len(lives) else ()
                p["phase"] = "run" if acts else "stop"
                p["acts"] = {a: 0 for a in acts}
                p["o"] = {}
            moves.append(("open-done", False, fn))
        else:
            moves.append(step)
    elif proc["phase"] == "run":
        for name in sorted(proc["acts"]):
            step = actor_step(st, name, rules)
            if step is not None:
                moves.append(step)
        if not moves:
            moves.append(("", False, lambda s, f: s["proc"].__setitem__("phase", "stop")))
    elif proc["phase"] == "closed" and reopen and proc["life"] + 1 < len(lives):
        moves.append(("reopen", False, lambda s, f: s.__setitem__("proc", new_proc(s["proc"]["life"] + 1))))

    for label, has_fsync, fn in moves:
        for fail in ([False, True] if has_fsync and g["w"] < wmax else [False]):
            ns = copy.deepcopy(st)
            fn(ns, fail)
            if fail:
                ns["ghost"]["w"] += 1
            ns["disk"] = normalize(ns["disk"])
            yield label + ("!W" if fail else ""), ns, check_state(ns)

    if g["crash"] < kp:
        crashes = [("K", st["disk"])] + power_loss(st["disk"])
        for label, disk in crashes:
            ns = copy.deepcopy(st)
            ns["disk"] = normalize(copy.deepcopy(disk))
            ns["proc"] = new_proc(proc["life"] + 1)
            ns["ghost"]["crash"] += 1
            yield label, ns, check_state(ns)


def explore(scenario, rules=R7_RULES, reach=None, limit=3_000_000):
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


def replay(scenario, trace, rules=R7_RULES):
    """Follows a fixed trace of row labels and faults, taking the model's own
    bookkeeping steps (AUTO_LABELS) when they are the only move. Returns
    (violation or None, last state). Raises ValueError when a label is not a
    possible next step."""
    st = initial_state(scenario)
    i = 0
    while True:
        succ = list(successors(st, scenario, rules))
        if i < len(trace):
            match = [x for x in succ if x[0] == trace[i]]
            if match:
                label, ns, bad = match[0]
                i += 1
                if bad is not None:
                    return bad, st
                st = ns
                continue
        auto = [x for x in succ if x[0] in AUTO_LABELS or x[0] == "open"]
        if len(auto) == 1:
            label, ns, bad = auto[0]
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
    print("scenario | states under the r7 rules | result")
    for name in names:
        n, cex = explore(name, R7_RULES, reach)
        print(f"{name} | {n} | {'no counterexample' if cex is None else cex}", flush=True)
    print()
    print("rule switched off | scenario | states | invariant broken | shortest trace")
    for rule, (scen, inv) in RULE_CHECKS.items():
        if scen not in names:
            continue
        n, cex = explore(scen, R7_RULES - {rule})
        if cex is None:
            print(f"{rule} | {scen} | {n} | NONE (expected {inv}) |", flush=True)
        else:
            print(f"{rule} | {scen} | {n} | {cex[0]}: {cex[1]} | {' > '.join(shown(cex[2]))}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
