"""Stage 5 - SQLite: schema introspection, read-only queries with timeout,
and dual-computation cross-checks (SQL aggregates vs pandas on the same
source) so a reviewer can see two independent computations agree.

plan.sql_queries: [{"name": "mean_by_class", "sql": "SELECT ...", "db": "<optional rel path>"}]
Only SELECT / WITH / PRAGMA / EXPLAIN statements are run; DBs are opened
read-only (mode=ro), so the source data cannot be modified."""
import math
import os
import re
import sqlite3
import time

import pandas as pd

from common import SkillError, dump_json, load_json, snake
from s2_profile import load_raw, to_num

READONLY = re.compile(r"^\s*(select|with|pragma|explain)\b", re.I)
TIMEOUT_S = 20


class _Var:
    """Sample variance aggregate (n-1), for VARIANCE()/STDEV() in SQL."""
    def __init__(self):
        self.n, self.s, self.ss = 0, 0.0, 0.0

    def step(self, v):
        try:
            v = float(v)
        except (TypeError, ValueError):
            return
        if v != v:
            return
        self.n += 1
        self.s += v
        self.ss += v * v

    def finalize(self):
        if self.n < 2:
            return None
        return max(self.ss - self.s * self.s / self.n, 0.0) / (self.n - 1)


class _Std(_Var):
    def finalize(self):
        v = _Var.finalize(self)
        return None if v is None else math.sqrt(v)


def _num(f):
    def g(*a):
        try:
            return f(*[float(x) for x in a])
        except (TypeError, ValueError, OverflowError):
            return None
    return g


# registered on every connection so task SQL with these names works on any SQLite build
SQL_FUNCTIONS = "SQRT, POWER, LN, LOG10, EXP, ABS_F; aggregates VARIANCE, STDEV, STDDEV (sample, n-1)"


def _register(con):
    con.create_function("sqrt", 1, _num(lambda x: math.sqrt(x) if x >= 0 else None))
    con.create_function("power", 2, _num(lambda x, y: x ** y))
    con.create_function("ln", 1, _num(lambda x: math.log(x) if x > 0 else None))
    con.create_function("log10", 1, _num(lambda x: math.log10(x) if x > 0 else None))
    con.create_function("exp", 1, _num(math.exp))
    con.create_function("abs_f", 1, _num(abs))
    for nm in ("variance", "var_samp"):
        con.create_aggregate(nm, 1, _Var)
    for nm in ("stdev", "stddev", "stddev_samp", "std"):
        con.create_aggregate(nm, 1, _Std)


def connect_ro(path):
    if not os.path.exists(path):
        raise SkillError("E_DB_CONNECT", "Database file not found: %s" % path)
    if not os.access(path, os.R_OK):
        raise SkillError("E_PERMISSION", "Database not readable: %s" % path)
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
        con.execute("SELECT name FROM sqlite_master LIMIT 1").fetchall()
        _register(con)
        return con
    except sqlite3.DatabaseError as e:
        raise SkillError("E_DB_CONNECT", "Cannot open %s as SQLite: %s" % (path, e))


def run_query(con, sql, timeout=TIMEOUT_S):
    if not READONLY.match(sql or ""):
        raise SkillError("E_DB_QUERY", "Refused non read-only statement", detail=(sql or "")[:200])
    t0 = time.time()
    con.set_progress_handler(lambda: 1 if time.time() - t0 > timeout else 0, 10000)
    try:
        df = pd.read_sql_query(sql, con)
    except Exception as e:  # noqa
        msg = str(e)
        code = "E_DB_QUERY"
        if "interrupted" in msg.lower():
            msg = "timeout after %ss" % timeout
        raise SkillError(code, msg, detail=sql[:500])
    finally:
        con.set_progress_handler(None, 0)
    return df, time.time() - t0


def q(name):
    return '"%s"' % str(name).replace('"', '""')


def run(ctx, log, plan):
    intake = load_json(ctx.w("intake.json"), {})
    man = load_json(ctx.w("import_manifest.json"), {})
    dbs = [m for m in intake.get("materials", []) if m["kind"] == "database"]
    out = {"databases": [], "queries": [], "cross_checks": [], "functions_registered": SQL_FUNCTIONS}
    queries = plan.get("sql_queries") or []
    if not dbs:
        if queries:
            log.warn("sql", "E_DB_CONNECT", "plan.sql_queries given but no SQLite database in inputs")
            for qq in queries:
                out["queries"].append({"name": qq.get("name"), "sql": qq.get("sql"), "status": "failed",
                                       "error": "E_DB_CONNECT: no database in inputs"})
        dump_json(out, ctx.w("sql_results.json"))
        return {"databases": 0}
    prim = man.get("primary_table")
    mt = plan.get("missing_tokens", [])
    prim_df = load_raw(ctx, prim) if prim else None
    gcol = plan.get("group_col")
    for m in dbs:
        info = {"path": m["rel"], "tables": []}
        try:
            con = connect_ro(m["path"])
        except SkillError as e:
            log.error("sql", e)
            info["error"] = e.to_dict()
            out["databases"].append(info)
            continue
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for t in tables:
            cols = [dict(zip(["cid", "name", "type", "notnull", "default", "pk"], r))
                    for r in con.execute("PRAGMA table_info(%s)" % q(t))]
            n = con.execute("SELECT COUNT(*) FROM %s" % q(t)).fetchone()[0]
            fks = [list(r) for r in con.execute("PRAGMA foreign_key_list(%s)" % q(t))]
            idx = [list(r) for r in con.execute("PRAGMA index_list(%s)" % q(t))]
            info["tables"].append({"table": t, "rows": n, "columns": cols, "foreign_keys": fks, "indexes": idx})
            # cross-check against primary table when column sets correspond
            if prim_df is None:
                continue
            dbcols = [c["name"] for c in cols]
            clean_db = [snake(re.sub(r"[\(\[].*?[\)\]]", " ", c)) for c in dbcols]
            pc = list(prim_df.columns)
            match = {pc_i: dbcols[clean_db.index(pc_i)] for pc_i in pc if pc_i in clean_db}
            if len(match) < max(2, int(0.6 * len(pc))) and len(dbcols) == len(pc) and n == len(prim_df):
                match = dict(zip(pc, dbcols))  # positional fallback
            if len(match) < max(2, int(0.6 * len(pc))):
                continue  # not the same dataset; schema still recorded above
            chk = {"db": m["rel"], "db_table": t, "primary_table": prim, "column_alignment":
                   "by name" if all(k in clean_db for k in match) else "positional", "items": []}
            sql = "SELECT COUNT(*) FROM %s" % q(t)
            chk["items"].append({"metric": "row_count", "sql": sql, "sql_value": n, "pandas_value": len(prim_df),
                                 "agree": n == len(prim_df)})
            for pcn, dcn in match.items():
                x = to_num(prim_df[pcn], mt)
                if x.notna().mean() < 0.95:
                    continue
                sql = "SELECT AVG(CAST(%s AS REAL)), SUM(CAST(%s AS REAL)), MIN(CAST(%s AS REAL)), MAX(CAST(%s AS REAL)), COUNT(%s) FROM %s" % (
                    q(dcn), q(dcn), q(dcn), q(dcn), q(dcn), q(t))
                try:
                    a, s, mn, mx, cnt = con.execute(sql).fetchone()
                except sqlite3.Error as e:
                    chk["items"].append({"metric": "aggregates:%s" % pcn, "sql": sql, "error": str(e)})
                    continue
                pv = [x.mean(), x.sum(), x.min(), x.max(), int(x.notna().sum())]
                sv = [a, s, mn, mx, cnt]
                agree = all(_close(u, v) for u, v in zip(sv, pv))
                chk["items"].append({"metric": "avg,sum,min,max,count:%s" % pcn, "sql": sql, "sql_value": sv,
                                     "pandas_value": pv, "agree": agree})
            if gcol and gcol in match:
                num = [p for p in match if p != gcol and to_num(prim_df[p], mt).notna().mean() >= 0.95][:4]
                for pcn in num:
                    sql = "SELECT %s AS g, AVG(CAST(%s AS REAL)) AS m, COUNT(*) AS n FROM %s GROUP BY %s ORDER BY 1" % (
                        q(match[gcol]), q(match[pcn]), q(t), q(match[gcol]))
                    try:
                        sdf, _ = run_query(con, sql)
                    except SkillError as e:
                        chk["items"].append({"metric": "group_mean:%s" % pcn, "sql": sql, "error": e.message})
                        continue
                    pdm = to_num(prim_df[pcn], mt).groupby(prim_df[gcol]).mean()
                    sv = {str(r.g): r.m for r in sdf.itertuples()}
                    pv = {str(k): v for k, v in pdm.items()}
                    agree = set(sv) == set(pv) and all(_close(sv[k], pv[k]) for k in sv)
                    chk["items"].append({"metric": "group_mean:%s by %s" % (pcn, gcol), "sql": sql,
                                         "sql_value": sv, "pandas_value": pv, "agree": agree})
            chk["all_agree"] = all(i.get("agree") for i in chk["items"] if "agree" in i)
            if not chk["all_agree"]:
                log.warn("sql", "W_CROSSCHECK", "SQL vs pandas disagree for %s.%s vs %s" % (m["rel"], t, prim))
            out["cross_checks"].append(chk)
        # user / task queries
        for i, qq in enumerate(queries):
            if qq.get("db") and qq["db"] not in (m["rel"], os.path.basename(m["path"])):
                continue
            name = qq.get("name") or "query_%d" % (i + 1)
            rec = {"name": name, "db": m["rel"], "sql": qq.get("sql")}
            try:
                df, el = run_query(con, qq.get("sql"))
                p = ctx.w("tables", "sql__%s.csv" % re.sub(r"\W+", "_", name))
                df.to_csv(p, index=False)
                rec.update(status="ok", rows=len(df), columns=list(df.columns), seconds=round(el, 3),
                           result_path=os.path.relpath(p, ctx.work_dir), preview=df.head(20).to_dict("records"))
                if df.empty:
                    rec["note"] = "query returned 0 rows"
                    log.warn("sql", "W_EMPTY_RESULT", "query %s returned 0 rows" % name)
            except SkillError as e:
                rec.update(status="failed", error="%s: %s" % (e.code, e.message))
                log.error("sql", e)
            out["queries"].append(rec)
        con.close()
        out["databases"].append(info)
    ran = {qq["name"] for qq in out["queries"]}
    for i, qq in enumerate(queries):  # queries that never ran because no DB could be opened
        name = qq.get("name") or "query_%d" % (i + 1)
        if name not in ran:
            out["queries"].append({"name": name, "sql": qq.get("sql"), "status": "failed",
                                   "error": "E_DB_CONNECT: no database could be opened for this query"})
    dump_json(out, ctx.w("sql_results.json"))
    n_ok = sum(1 for c in out["cross_checks"] if c["all_agree"])
    log.ledger("sql", "Q0", "SQLite introspection, queries and cross-checks", n_db=len(dbs),
               n_queries=len(out["queries"]), n_failed=sum(1 for x in out["queries"] if x["status"] != "ok"),
               cross_checks_agree="%d/%d" % (n_ok, len(out["cross_checks"])))
    return {"databases": len(dbs), "cross_checks": len(out["cross_checks"])}


def _close(a, b, rel=1e-6):
    try:
        a, b = float(a), float(b)
    except (TypeError, ValueError):
        return a == b
    if a != a and b != b:
        return True
    return abs(a - b) <= rel * max(1.0, abs(a), abs(b))
