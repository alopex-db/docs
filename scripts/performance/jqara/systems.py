"""Three systems behind one small interface. All use the same corpus ids (1..N), same embeddings, same query terms."""
import os, sqlite3, time, struct
import numpy as np
from common import ROOT

DB = os.path.join(ROOT, "db")
def _pg_dsn():
    if os.environ.get("SR_PG_DSN"):
        return os.environ["SR_PG_DSN"]
    from psycopg.conninfo import make_conninfo
    return make_conninfo(host="127.0.0.1", port=55432, dbname="jqara", user="postgres", password=os.environ["SR_PG_PASSWORD"])


def fts_or_alopex(terms):
    return " | ".join(terms)


def fts_or_fts5(terms):
    return " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)


def fts_or_pgroonga(terms):
    # PGroonga query syntax (&@~): terms are \w+ runs (no operators); OR-joined
    return " OR ".join(terms)


# ---------------- Alopex ----------------
class Alopex:
    name = "alopex"

    def __init__(self, table=None):
        """One data directory per table (db/alopex_<table>)."""
        import alopex
        self.alopex = alopex
        self.path = os.path.join(DB, f"alopex_{table}")
        self.db = alopex.Database.open(self.path)

    BATCH = 10000  # rows per transaction

    def _batched(self, table, rows):
        tx = None; n = 0
        for row in rows:
            if tx is None:
                tx = self.db.begin(self.alopex.TxnMode.READ_WRITE)
            tx.execute_sql(f"INSERT INTO {table} VALUES (?, ?)", list(row)); n += 1
            if n % self.BATCH == 0:
                tx.commit(); tx = None  # commit per batch; flush once at the end
        if tx is not None:
            tx.commit()
        self.db.flush()

    def ingest_text(self, table, ids, docs, fts_index=True):
        self.db.execute_sql(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, body TEXT)")
        self._batched(table, [(int(i), d) for i, d in zip(ids, docs)])
        if fts_index:
            self.db.execute_sql(f"CREATE INDEX {table}_fts ON {table}(body) USING FTS")
        self.db.flush()

    def ingest_vec(self, table, ids, X):
        dim = X.shape[1]
        self.db.execute_sql(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, emb VECTOR({dim}, COSINE))")
        self._batched(table, ((int(i), v.tolist()) for i, v in zip(ids, X)))
        self.db.flush()

    def build_hnsw(self, table, m=16, efc=200):
        self.db.execute_sql(f"CREATE INDEX {table}_hnsw ON {table} (emb) USING HNSW WITH (m = {m}, ef_construction = {efc})")
        self.db.flush()

    def fts(self, table, terms):
        """all matches: [(id, score)] ; row_id -> id mapping verified separately (ids inserted 1..N in order)."""
        if not terms:
            return []
        rows = self.db.execute_sql(f"SELECT row_id, rank FROM FTS_SEARCH('{table}', 'body', ?, 'simple')", [fts_or_alopex(terms)])
        return [(int(r["row_id"]), float(r["rank"])) for r in rows]

    def vec_candidates(self, table, qv, cand_ids):
        lst = ",".join(str(int(i)) for i in cand_ids)
        rows = self.db.execute_sql(f"SELECT id, vector_similarity(emb, ?, 'cosine') AS s FROM {table} WHERE id IN ({lst})", [qv.tolist()])
        return [(int(r["id"]), float(r["s"])) for r in rows]

    def knn(self, table, qv, k=100, ef=None):
        w = f" WITH (ef_search = {int(ef)})" if ef else ""
        rows = self.db.execute_sql(f"SELECT id, vector_similarity(emb, ?, 'cosine') AS s FROM {table} ORDER BY s DESC LIMIT {k}{w}", [qv.tolist()])
        return [(int(r["id"]), float(r["s"])) for r in rows]

    def explain_knn(self, table, qv, k=100, ef=None):
        w = f" WITH (ef_search = {int(ef)})" if ef else ""
        return self.db.execute_sql(f"EXPLAIN SELECT id, vector_similarity(emb, ?, 'cosine') AS s FROM {table} ORDER BY s DESC LIMIT {k}{w}", [qv.tolist()])

    def close(self):
        self.db.close()


# ---------------- SQLite FTS5 + sqlite-vec ----------------
class SQLiteVec:
    name = "sqlite"

    def __init__(self, path=None):
        import sqlite_vec
        self.path = path or os.path.join(DB, "sqlite.db")
        self.c = sqlite3.connect(self.path)
        self.c.enable_load_extension(True)
        sqlite_vec.load(self.c)
        self.c.enable_load_extension(False)

    def ingest_text(self, table, ids, docs, tokenize="unicode61"):
        self.c.execute(f"CREATE VIRTUAL TABLE {table} USING fts5(body, tokenize='{tokenize}')")
        self.c.executemany(f"INSERT INTO {table}(rowid, body) VALUES (?, ?)", ((int(i), d) for i, d in zip(ids, docs)))
        self.c.commit()

    def ingest_vec(self, table, ids, X):
        dim = X.shape[1]
        # plain table (for exact candidate scoring) + vec0 (for KNN; brute force in sqlite-vec 0.1.x)
        self.c.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, emb BLOB)")
        self.c.executemany(f"INSERT INTO {table} VALUES (?, ?)", ((int(i), v.astype(np.float32).tobytes()) for i, v in zip(ids, X)))
        self.c.execute(f"CREATE VIRTUAL TABLE {table}_knn USING vec0(emb float[{dim}] distance_metric=cosine)")
        self.c.executemany(f"INSERT INTO {table}_knn(rowid, emb) VALUES (?, ?)", ((int(i), v.astype(np.float32).tobytes()) for i, v in zip(ids, X)))
        self.c.commit()

    def fts(self, table, terms):
        if not terms:
            return []
        rows = self.c.execute(f"SELECT rowid, bm25({table}) FROM {table} WHERE {table} MATCH ?", (fts_or_fts5(terms),)).fetchall()
        return [(int(r), -float(s)) for r, s in rows]  # bm25(): lower is better -> negate

    def vec_candidates(self, table, qv, cand_ids):
        lst = ",".join(str(int(i)) for i in cand_ids)
        rows = self.c.execute(f"SELECT id, vec_distance_cosine(emb, ?) FROM {table} WHERE id IN ({lst})", (qv.astype(np.float32).tobytes(),)).fetchall()
        return [(int(i), 1.0 - float(d)) for i, d in rows]

    def knn(self, table, qv, k=100, ef=None):
        rows = self.c.execute(f"SELECT rowid, distance FROM {table}_knn WHERE emb MATCH ? AND k = {k} ORDER BY distance", (qv.astype(np.float32).tobytes(),)).fetchall()
        return [(int(i), 1.0 - float(d)) for i, d in rows]

    def close(self):
        self.c.close()


# ---------------- PostgreSQL + PGroonga + pgvector ----------------
class PG:
    name = "postgres"

    def __init__(self):
        import psycopg
        self.psycopg = psycopg
        self.c = psycopg.connect(_pg_dsn(), autocommit=True)

    def ingest_text(self, table, ids, docs):
        cur = self.c.cursor()
        cur.execute(f"CREATE TABLE {table} (id bigint PRIMARY KEY, body text)")
        with cur.copy(f"COPY {table} (id, body) FROM STDIN") as cp:
            for i, d in zip(ids, docs):
                cp.write_row((int(i), d))
        cur.execute(f"CREATE INDEX {table}_pgroonga ON {table} USING pgroonga (body)")
        cur.execute(f"ANALYZE {table}")

    def ingest_vec(self, table, ids, X):
        dim = X.shape[1]
        cur = self.c.cursor()
        cur.execute(f"CREATE TABLE {table} (id bigint PRIMARY KEY, emb vector({dim}))")
        with cur.copy(f"COPY {table} (id, emb) FROM STDIN") as cp:
            for i, v in zip(ids, X):
                cp.write_row((int(i), "[" + ",".join(repr(float(x)) for x in v) + "]"))
        cur.execute(f"ANALYZE {table}")

    def build_hnsw(self, table, m=16, efc=200):
        self.c.execute(f"CREATE INDEX {table}_hnsw ON {table} USING hnsw (emb vector_cosine_ops) WITH (m = {m}, ef_construction = {efc})")

    def fts(self, table, terms):
        if not terms:
            return []
        rows = self.c.execute(f"SELECT id, pgroonga_score(tableoid, ctid) FROM {table} WHERE body &@~ %s", (fts_or_pgroonga(terms),)).fetchall()
        return [(int(i), float(s)) for i, s in rows]

    def explain_fts(self, table, terms):
        return self.c.execute(f"EXPLAIN SELECT id, pgroonga_score(tableoid, ctid) FROM {table} WHERE body &@~ %s", (fts_or_pgroonga(terms),)).fetchall()

    @staticmethod
    def vlit(qv):
        return "[" + ",".join(repr(float(x)) for x in qv) + "]"

    def vec_candidates(self, table, qv, cand_ids):
        rows = self.c.execute(f"SELECT id, 1 - (emb <=> %s::vector) FROM {table} WHERE id = ANY(%s)", (self.vlit(qv), [int(i) for i in cand_ids])).fetchall()
        return [(int(i), float(s)) for i, s in rows]

    def knn(self, table, qv, k=100, ef=None):
        if ef:
            self.c.execute(f"SET hnsw.ef_search = {int(ef)}")
        rows = self.c.execute(f"SELECT id, 1 - (emb <=> %s::vector) AS s FROM {table} ORDER BY emb <=> %s::vector LIMIT {k}", (self.vlit(qv), self.vlit(qv))).fetchall()
        return [(int(i), float(s)) for i, s in rows]

    def explain_knn(self, table, qv, k=100, ef=None):
        if ef:
            self.c.execute(f"SET hnsw.ef_search = {int(ef)}")
        return self.c.execute(f"EXPLAIN SELECT id FROM {table} ORDER BY emb <=> %s::vector LIMIT {k}", (self.vlit(qv),)).fetchall()

    def close(self):
        self.c.close()


class AlopexSet:
    """Dispatch per table to its own Alopex data directory (see Alopex.__init__)."""
    name = "alopex"

    def __init__(self):
        self._dbs = {}

    def get(self, table):
        if table not in self._dbs:
            self._dbs[table] = Alopex(table)
        return self._dbs[table]

    def fts(self, table, terms): return self.get(table).fts(table, terms)
    def vec_candidates(self, table, qv, ids): return self.get(table).vec_candidates(table, qv, ids)
    def knn(self, table, qv, k=100, ef=None): return self.get(table).knn(table, qv, k, ef)
    def explain_knn(self, table, qv, k=100, ef=None): return self.get(table).explain_knn(table, qv, k, ef)
    def build_hnsw(self, table, m=16, efc=200): return self.get(table).build_hnsw(table, m, efc)

    def close(self):
        for d in self._dbs.values():
            d.close()
        self._dbs = {}
