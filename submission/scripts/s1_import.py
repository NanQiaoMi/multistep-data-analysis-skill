"""Stage 1 - import & field alignment.

Reads every table-like material (CSV/TSV/whitespace .data, Excel, JSON,
SQLite tables) as *raw strings* (no silent type coercion), detects encoding,
delimiter and header, applies a data dictionary if one matches, and writes a
field map (raw name -> clean name, unit/notes, inferred type, dictionary
match, cross-table matches)."""
import csv
import difflib
import io
import json
import os
import re
import sqlite3

import pandas as pd

from common import SkillError, clean_names, dump_json, load_json, snake, split_name_unit

ENCODINGS = ["utf-8-sig", "utf-8", "gb18030", "big5", "cp1252", "latin-1"]
DEFAULT_MISSING = ["", "?", "NA", "N/A", "na", "n/a", "NaN", "nan", "NULL", "null", "None",
                   "none", "-", "--", ".", "#N/A", "missing", "缺失", "无"]
NUM_RE = re.compile(r"^\s*[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?\s*$")


def is_num(s):
    return bool(NUM_RE.match(str(s)))


def decode(path, log):
    with open(path, "rb") as f:
        data = f.read()
    for enc in ENCODINGS:
        try:
            text = data.decode(enc)
            if enc == "latin-1":
                log.warn("import", "E_ENCODING", "%s decoded only as latin-1 (lossless byte fallback); "
                         "non-ASCII text may be wrong" % os.path.basename(path))
            if enc in ("gb18030", "big5", "cp1252"):
                log.warn("import", "E_ENCODING", "%s is not UTF-8; decoded as %s" % (os.path.basename(path), enc))
            return text, enc
        except UnicodeDecodeError:
            continue
    raise SkillError("E_ENCODING", "Cannot decode %s" % path)


def sniff_delim(lines):
    sample = "\n".join(lines[:20])
    counts = {}
    for d in [",", "\t", ";", "|"]:
        per = [l.count(d) for l in lines[:20] if l.strip()]
        if per and min(per) > 0 and len(set(per)) == 1:
            counts[d] = per[0]
    if counts:
        return max(counts, key=counts.get)
    try:
        return csv.Sniffer().sniff(sample, delimiters=",\t;|").delimiter
    except csv.Error:
        pass
    per = [len(l.split()) for l in lines[:20] if l.strip()]
    if per and min(per) > 1 and len(set(per)) == 1:
        return "whitespace"
    return ","


def detect_header(rows, missing_tokens):
    """True if first row looks like a header (mostly non-numeric while later
    rows are mostly numeric, or all distinct non-numeric strings)."""
    if len(rows) < 2:
        return True
    first = [c for c in rows[0]]
    nonnum_first = sum(1 for c in first if c.strip() and not is_num(c))
    body = rows[1:min(len(rows), 30)]
    num_body = sum(1 for r in body for c in r if is_num(c))
    tot_body = sum(1 for r in body for c in r if c.strip() and c.strip() not in missing_tokens) or 1
    num_first = sum(1 for c in first if is_num(c))
    if num_first >= max(1, len(first) // 2):
        return False
    if nonnum_first == len(first) and len(set(first)) == len(first):
        return True
    # header-like if first row has more non-numeric cells than a typical body row
    body_nonnum = [sum(1 for c in r if c.strip() and not is_num(c)) for r in body] or [0]
    return nonnum_first > max(body_nonnum) or (num_body / tot_body) > 0.5 and nonnum_first > 0


def read_text_table(path, log, plan_tbl, missing_tokens):
    text, enc = decode(path, log)
    lines = [l for l in text.splitlines()]
    nonblank = [l for l in lines if l.strip()]
    blank_lines = len(lines) - len(nonblank)
    if not nonblank:
        raise SkillError("E_EMPTY_TABLE", "%s has no non-blank lines" % os.path.basename(path))
    delim = plan_tbl.get("sep") or (sniff_delim(nonblank) if not path.lower().endswith(".tsv") else "\t")
    if delim == "whitespace":
        rows = [l.split() for l in nonblank]
    else:
        rows = list(csv.reader(io.StringIO("\n".join(nonblank)), delimiter=delim))
    widths = [len(r) for r in rows]
    width = max(set(widths), key=widths.count)
    ragged = [i for i, w in enumerate(widths) if w != width]
    hdr = plan_tbl.get("header", "auto")
    has_header = detect_header(rows, missing_tokens) if hdr == "auto" else bool(hdr)
    header = rows[0] if has_header else None
    body = rows[1:] if has_header else rows
    fixed = []
    for r in body:
        if len(r) < width:
            r = r + [""] * (width - len(r))
        elif len(r) > width:
            r = r[:width - 1] + [delim.join(r[width - 1:]) if delim != "whitespace" else " ".join(r[width - 1:])]
        fixed.append([c.strip() for c in r])
    df = pd.DataFrame(fixed, dtype=str)
    meta = {"encoding": enc, "delimiter": "\\t" if delim == "\t" else delim, "has_header": has_header,
            "blank_lines_skipped": blank_lines, "ragged_rows": len(ragged),
            "ragged_row_examples": ragged[:10]}
    if ragged:
        log.warn("import", "E_PARSE", "%s: %d rows have a different number of fields than %d; padded/merged"
                 % (os.path.basename(path), len(ragged), width), rows=ragged[:20])
    return df, header, meta


def read_excel(path, log):
    try:
        sheets = pd.read_excel(path, sheet_name=None, dtype=str, header=None, keep_default_na=False)
    except ImportError as e:
        raise SkillError("E_DEPENDENCY", "Excel reader missing for %s: %s" % (path, e),
                         hint="pip install openpyxl (xlsx) / xlrd (xls), or convert to CSV")
    out = []
    for name, df in sheets.items():
        df = df.dropna(how="all")
        if df.empty:
            continue
        rows = df.astype(str).values.tolist()
        has_header = detect_header(rows, DEFAULT_MISSING)
        header = rows[0] if has_header else None
        body = pd.DataFrame(rows[1:] if has_header else rows, dtype=str)
        out.append((name, body, header, {"sheet": name, "has_header": has_header}))
    return out


def read_sqlite(path, log):
    try:
        con = sqlite3.connect("file:%s?mode=ro" % path, uri=True, timeout=5)
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name NOT LIKE 'sqlite_%'")]
    except sqlite3.Error as e:
        raise SkillError("E_DB_CONNECT", "Cannot open SQLite %s: %s" % (path, e),
                         hint="Check that the file is a SQLite DB and readable")
    out = []
    for t in tables:
        try:
            n = con.execute('SELECT COUNT(*) FROM "%s"' % t.replace('"', '""')).fetchone()[0]
            if n > 2000000:
                log.warn("import", "E_INSUFFICIENT_N", "Table %s has %d rows; not loaded in full" % (t, n))
                continue
            df = pd.read_sql_query('SELECT * FROM "%s"' % t.replace('"', '""'), con)
            schema = [dict(zip(["cid", "name", "type", "notnull", "default", "pk"], r))
                      for r in con.execute('PRAGMA table_info("%s")' % t.replace('"', '""'))]
            header = list(df.columns)
            body = df.astype(object).where(df.notna(), "").astype(str)
            body.columns = range(body.shape[1])
            out.append((t, body, header, {"sqlite_table": t, "schema": schema, "has_header": True}))
        except Exception as e:  # noqa
            log.warn("import", "E_DB_QUERY", "Cannot read table %s from %s: %s" % (t, path, e))
    con.close()
    return out


def parse_dictionary(path, log):
    """Return list of {name, description, unit, type, min, max, allowed} in order."""
    ext = os.path.splitext(path)[1].lower()
    entries = []
    try:
        if ext == ".json":
            d = load_json(path)
            items = d
            if isinstance(d, dict):
                for k in ("fields", "columns", "variables", "data_dictionary", "dictionary"):
                    if k in d:
                        items = d[k]
                        break
            if isinstance(items, dict):
                items = [dict({"name": k}, **(v if isinstance(v, dict) else {"description": v}))
                         for k, v in items.items()]
            for it in items or []:
                if isinstance(it, dict):
                    entries.append(it)
        elif ext in (".csv", ".tsv"):
            text, _ = decode(path, log)
            df = pd.read_csv(io.StringIO(text), sep=None, engine="python", dtype=str).fillna("")
            entries = df.to_dict("records")
        else:  # md / txt / names: numbered attribute list
            text, _ = decode(path, log)
            low_text = text.lower()
            for m in re.finditer(r"^\s*(\d{1,2})[\.\)]\s*([A-Za-z\u4e00-\u9fff][^\n:]{0,79})", text, re.M):
                kw = max(low_text.rfind("attribute", 0, m.start()), low_text.rfind("variable", 0, m.start()),
                         low_text.rfind("字段", 0, m.start()))
                entries.append({"name": m.group(2).strip(), "position": int(m.group(1)),
                                "_from_free_text": True,
                                "_after_keyword": kw >= 0 and m.start() - kw < 400})
    except SkillError:
        raise
    except Exception as e:  # noqa
        log.warn("import", "E_PARSE", "Dictionary %s could not be parsed: %s" % (path, e))
        return []
    norm = []
    for e in entries:
        low = {str(k).lower().strip(): v for k, v in e.items()}
        name = None
        for k in ("name", "field", "column", "variable", "field_name", "column_name", "字段", "字段名", "变量"):
            if low.get(k):
                name = str(low[k]).strip()
                break
        if not name:
            continue
        def g(*ks):
            for k in ks:
                if low.get(k) not in (None, ""):
                    return low[k]
            return None
        norm.append({"name": name, "description": g("description", "desc", "meaning", "说明", "含义", "label"),
                     "unit": g("unit", "units", "单位"), "type": g("type", "dtype", "类型"),
                     "min": g("min", "minimum", "lower", "最小值"), "max": g("max", "maximum", "upper", "最大值"),
                     "allowed": g("allowed", "values", "levels", "categories", "取值"),
                     "from_free_text": bool(low.get("_from_free_text")), "position": low.get("position"),
                     "after_keyword": bool(low.get("_after_keyword"))})
    return norm


def infer_type(series, missing_tokens):
    vals = [v for v in series if str(v).strip() not in missing_tokens]
    if not vals:
        return "empty", 0.0
    num = sum(1 for v in vals if is_num(v))
    frac = num / float(len(vals))
    if frac >= 0.95:
        ints = all(float(v).is_integer() for v in vals if is_num(v))
        nun = len(set(vals))
        if ints and nun <= 12 and len(vals) >= 30:
            return "integer_categorical", frac
        return ("integer" if ints else "float"), frac
    nun = len(set(vals))
    if nun <= max(20, int(0.05 * len(vals))):
        return "categorical", frac
    return "text", frac


def run(ctx, log, plan):
    intake = load_json(ctx.w("intake.json"))
    if not intake:
        raise SkillError("E_INPUT_MISSING", "intake.json missing; run intake first")
    missing_tokens = plan.get("missing_tokens") or DEFAULT_MISSING
    plan["missing_tokens"] = missing_tokens
    tables_cfg = plan.setdefault("tables", {})
    mats = intake["materials"]

    dictionaries = {}
    for m in mats:
        if m["kind"] == "dictionary":
            ents = parse_dictionary(m["path"], log)
            if ents:
                dictionaries[m["rel"]] = ents
    tables = {}
    for m in mats:
        if m["kind"] not in ("table", "database"):
            continue
        p, base = m["path"], snake(os.path.splitext(m["rel"])[0])
        try:
            if m["kind"] == "database":
                for t, body, header, meta in read_sqlite(p, log):
                    tables["db_%s__%s" % (snake(os.path.splitext(os.path.basename(p))[0]), snake(t))] = \
                        (body, header, dict(meta, source=m["rel"], kind="sqlite", path=p))
            elif p.lower().endswith((".xlsx", ".xls")):
                for sh, body, header, meta in read_excel(p, log):
                    tables["%s__%s" % (base, snake(sh))] = (body, header, dict(meta, source=m["rel"], kind="excel", path=p))
            elif p.lower().endswith(".json"):
                d = load_json(p)
                recs = d if isinstance(d, list) else next((v for v in (d or {}).values() if isinstance(v, list)), None)
                if not recs or not isinstance(recs[0], dict):
                    log.warn("import", "E_PARSE", "%s is JSON but not a list of records; skipped" % m["rel"])
                    continue
                df = pd.DataFrame(recs)
                header = list(df.columns)
                body = df.astype(object).where(df.notna(), "").astype(str)
                body.columns = range(body.shape[1])
                tables[base] = (body, header, {"source": m["rel"], "kind": "json", "path": p, "has_header": True})
            else:
                cfg = tables_cfg.get(base, {})
                body, header, meta = read_text_table(p, log, cfg, missing_tokens)
                tables[base] = (body, header, dict(meta, source=m["rel"], kind="text", path=p))
        except SkillError as e:
            log.error("import", e)
        except PermissionError as e:
            log.error("import", SkillError("E_PERMISSION", "Cannot read %s" % p, detail=str(e)))
        except Exception as e:  # noqa
            log.error("import", SkillError("E_PARSE", "Failed to parse %s: %s" % (p, e)))

    if not tables:
        raise SkillError("E_EMPTY_TABLE", "No readable data table found among the input materials",
                         hint="Check materials list in intake.json; set plan tables[...] sep/header")

    field_rows, summary = [], {}
    for name, (body, header, meta) in tables.items():
        cfg = tables_cfg.setdefault(name, {})
        ncol = body.shape[1]
        names_src = "header"
        if cfg.get("columns"):
            raw_names = list(cfg["columns"])
            names_src = "plan.columns"
            if len(raw_names) != ncol:
                log.warn("import", "E_MISSING_COLUMN", "plan columns for %s has %d names but table has %d columns"
                         % (name, len(raw_names), ncol))
                raw_names = (raw_names + ["col_%d" % (i + 1) for i in range(ncol)])[:ncol]
        elif header is not None:
            raw_names = [h if str(h).strip() else "col_%d" % (i + 1) for i, h in enumerate(header)]
        else:
            raw_names, names_src = ["col_%d" % (i + 1) for i in range(ncol)], "positional"
            # a dictionary (or a numbered list inside a free-text .names file) with exactly
            # ncol entries is applied; near matches (ncol-1, e.g. class column unnamed) are only suggested
            suggestions = []
            def _score(r):  # attribute-like runs: near an "attribute" heading, short names, no quotes
                return (sum(e.get("after_keyword", False) for e in r),
                        -sum(('"' in e["name"]) + (len(e["name"]) > 40) for e in r))
            for dname, ents in dictionaries.items():
                for run_ in sorted(_runs(ents), key=_score, reverse=True):
                    if len(run_) == ncol and names_src == "positional":
                        raw_names = [e["name"] for e in run_]
                        names_src = "dictionary:%s" % dname
                        log.warn("import", "W_NAMES_FROM_DICTIONARY", "%s: no header; column names taken from %s %s -- verify order"
                                 % (name, dname, raw_names), table=name)
                    elif abs(len(run_) - ncol) == 1:
                        suggestions.append({"dictionary": dname, "names": [e["name"] for e in run_]})
            if names_src == "positional":
                log.warn("import", "W_NO_HEADER", "%s has no header and no dictionary with %d entries; "
                         "columns named col_1..col_%d. Read the dictionary/task and run: set 'tables.%s.columns=[...]' "
                         "then `from import`. Near-match name lists: %s"
                         % (name, ncol, ncol, name, json.dumps(suggestions, ensure_ascii=False)[:600]), table=name)
        clean = clean_names(raw_names)
        body.columns = clean
        if body.shape[0] == 0:
            log.warn("import", "E_EMPTY_TABLE", "Table %s has 0 data rows" % name)
        body.to_csv(ctx.w("tables", "raw__%s.csv" % name), index=False)
        dict_all = [e for ents in dictionaries.values() for e in ents]
        for raw, cn in zip(raw_names, clean):
            base, notes = split_name_unit(raw)
            t, frac = infer_type(body[cn], missing_tokens) if body.shape[0] else ("empty", 0)
            dm = None
            for e in dict_all:
                if snake(split_name_unit(e["name"])[0]) == cn or str(e["name"]).strip().lower() == str(raw).strip().lower():
                    dm = e
                    break
            field_rows.append({"table": name, "source": meta.get("source"), "raw_name": raw, "clean_name": cn,
                               "name_source": names_src, "notes_or_unit": "; ".join(notes) or (dm or {}).get("unit"),
                               "inferred_type": t, "numeric_fraction": round(frac, 4),
                               "n_missing_tokens": int(body[cn].isin(missing_tokens).sum()) if body.shape[0] else 0,
                               "dictionary_match": (dm or {}).get("name"),
                               "dictionary_description": (dm or {}).get("description"),
                               "dict_min": (dm or {}).get("min"), "dict_max": (dm or {}).get("max")})
        summary[name] = {"rows": int(body.shape[0]), "cols": int(ncol), "columns": clean,
                         "source": meta.get("source"), "kind": meta.get("kind"),
                         "meta": {k: v for k, v in meta.items() if k not in ("schema",)},
                         "schema": meta.get("schema")}

    # cross-table matches (same clean name or near-identical)
    names_by_table = {t: s["columns"] for t, s in summary.items()}
    for fr in field_rows:
        matches = []
        for t, cols in names_by_table.items():
            if t == fr["table"]:
                continue
            if fr["clean_name"] in cols:
                matches.append("%s.%s" % (t, fr["clean_name"]))
            else:
                m = difflib.get_close_matches(fr["clean_name"], cols, n=1, cutoff=0.85)
                if m:
                    matches.append("%s.%s~" % (t, m[0]))
        fr["cross_table_matches"] = "; ".join(matches)
    pd.DataFrame(field_rows).to_csv(ctx.w("tables", "field_map.csv"), index=False)
    dump_json(field_rows, ctx.w("field_map.json"))
    dump_json(dictionaries, ctx.w("dictionaries.json"))

    # choose primary table: plan override, else largest non-DB table, else largest
    primary = plan.get("primary_table")
    if primary and primary not in summary:
        log.warn("import", "E_MISSING_COLUMN", "plan.primary_table=%s not found; available: %s"
                 % (primary, list(summary)))
        primary = None
    if not primary:
        files = [t for t in summary if summary[t]["kind"] != "sqlite"] or list(summary)
        primary = max(files, key=lambda t: (summary[t]["rows"], summary[t]["cols"]))
        plan["primary_table"] = primary
    _suggest_roles(plan, summary[primary]["columns"], field_rows, primary, log)

    dump_json({"tables_summary": summary, "primary_table": primary,
               "dictionaries": list(dictionaries)}, ctx.w("import_manifest.json"))
    log.ledger("import", "R0", "Imported tables as raw strings (no coercion)",
               tables={t: [s["rows"], s["cols"]] for t, s in summary.items()}, primary_table=primary)
    return {"tables": len(summary), "primary_table": primary}


def _runs(ents):
    """Split dictionary entries into runs. Structured dictionaries are one run;
    free-text numbered lists are split where numbering restarts at 1."""
    if not ents or not ents[0].get("from_free_text"):
        return [ents] if ents else []
    runs, cur, prev = [], [], None
    for e in ents:
        pos = e.get("position")
        if pos == 1:
            if cur:
                runs.append(cur)
            cur, prev = [e], 1
        elif prev is not None and pos == prev + 1:
            cur.append(e)
            prev = pos
        else:
            if cur:
                runs.append(cur)
            cur, prev = [], None
    if cur:
        runs.append(cur)
    return runs


ROLE_GROUP = re.compile(r"(class|species|group|type|cultivar|label|treatment|category|condition|arm|组|类别|品种|处理)", re.I)
ROLE_TARGET = re.compile(r"(strength|target|outcome|response|yield|score|^y$|结果|强度|产量)", re.I)
ROLE_ID = re.compile(r"(^id$|_id$|^sample|^subject|^no$|编号)", re.I)


def _suggest_roles(plan, cols, field_rows, table, log):
    user = set(plan.get("_user_set", []))
    types = {f["clean_name"]: f["inferred_type"] for f in field_rows if f["table"] == table}
    if "group_col" not in user and not plan.get("group_col"):
        cands = [c for c in cols if types.get(c) in ("categorical", "integer_categorical")]
        named = [c for c in cands if ROLE_GROUP.search(c)]
        g = (named or [c for c in cands if types.get(c) == "categorical"] or [None])[0]
        plan["group_col"] = g
    if "target_col" not in user and not plan.get("target_col"):
        nums = [c for c in cols if types.get(c) in ("float", "integer") and c != plan.get("group_col")]
        named = [c for c in nums if ROLE_TARGET.search(c)]
        plan["target_col"] = named[0] if named else (nums[-1] if nums and not plan.get("group_col") else None)
    if "id_col" not in user and not plan.get("id_col"):
        ids = [c for c in cols if ROLE_ID.search(c)]
        plan["id_col"] = ids[0] if ids else None
    plan.setdefault("_role_source", "heuristic (verify against task.md; override with `set`)")
    log.ledger("import", "R1", "Suggested analysis roles", group_col=plan.get("group_col"),
               target_col=plan.get("target_col"), id_col=plan.get("id_col"))
