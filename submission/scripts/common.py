"""Shared helpers: paths, logging, ledger, error codes, JSON I/O.

Python >= 3.8, standard library only (pandas etc. are imported by stages).
"""
import datetime as _dt
import hashlib
import json
import math
import os
import re
import sys
import time
import traceback

SKILL_VERSION = "1.0.1"

# --------------------------------------------------------------------------
# Error taxonomy. Every failure the pipeline knows how to recognise maps to a
# code + default handling. See references/failure_playbook.md.
# --------------------------------------------------------------------------
ERROR_CODES = {
    "E_INPUT_MISSING": "Required input file/dir not found",
    "E_EMPTY_TABLE": "Table has zero data rows (or zero usable columns)",
    "E_MISSING_COLUMN": "A column named in the plan/task is not present",
    "E_TYPE_MISMATCH": "Column expected numeric contains non-numeric values",
    "E_DIV_ZERO": "Division by zero / zero variance makes a statistic undefined",
    "E_ENCODING": "File could not be decoded with any tried encoding",
    "E_PARSE": "File could not be parsed as a table",
    "E_DB_CONNECT": "SQLite database could not be opened",
    "E_DB_QUERY": "SQL query failed or timed out",
    "E_PERMISSION": "No permission to read/write a path",
    "E_DEPENDENCY": "A Python package is missing; a fallback was used or the step skipped",
    "E_INSUFFICIENT_N": "Too few observations for the requested statistic",
    "E_CONTRACT": "Output contract could not be read; generic schema used",
    "E_INTERNAL": "Unexpected error (see traceback in logs/errors.jsonl)",
}


class SkillError(Exception):
    def __init__(self, code, message, hint=None, detail=None):
        super().__init__(message)
        self.code = code if code in ERROR_CODES else "E_INTERNAL"
        self.message = message
        self.hint = hint
        self.detail = detail

    def to_dict(self):
        return {"code": self.code, "message": self.message, "hint": self.hint,
                "detail": self.detail, "meaning": ERROR_CODES.get(self.code)}


# --------------------------------------------------------------------------
# Paths / context
# --------------------------------------------------------------------------
class Ctx:
    """Run context. Directories default to the Harbor runtime contract and can
    be overridden with CLI flags or env vars for local testing."""

    def __init__(self, input_dir=None, work_dir=None, output_dir=None):
        self.work_dir = os.path.abspath(work_dir or os.environ.get("MDA_WORK", "/app/work"))
        # Directories given at an earlier call are remembered in <work>/dirs.json so
        # later calls (set / note / from ...) only need --work-dir, or nothing.
        saved = {}
        try:
            with open(os.path.join(self.work_dir, "dirs.json"), encoding="utf-8") as f:
                saved = json.load(f)
        except (OSError, ValueError):
            pass
        self.input_dir = os.path.abspath(input_dir or os.environ.get("MDA_INPUT")
                                         or saved.get("input_dir") or "/input")
        self.output_dir = os.path.abspath(output_dir or os.environ.get("MDA_OUTPUT")
                                          or saved.get("output_dir") or "/app/output")
        self.scripts_dir = os.path.dirname(os.path.abspath(__file__))
        self.skill_dir = os.path.dirname(self.scripts_dir)
        for d in (self.work_dir, self.output_dir, self.w("logs"), self.w("tables"),
                  self.w("figures")):
            try:
                os.makedirs(d, exist_ok=True)
            except OSError as e:
                raise SkillError("E_PERMISSION", "Cannot create directory %s" % d,
                                 hint="Pass --work-dir/--output-dir to a writable location",
                                 detail=str(e))
        cur = {"input_dir": self.input_dir, "output_dir": self.output_dir}
        if saved != cur:
            try:
                with open(self.w("dirs.json"), "w", encoding="utf-8") as f:
                    json.dump(cur, f)
            except OSError:
                pass

    def w(self, *p):
        return os.path.join(self.work_dir, *p)

    def o(self, *p):
        return os.path.join(self.output_dir, *p)


# --------------------------------------------------------------------------
# JSON helpers (NaN/inf/numpy safe)
# --------------------------------------------------------------------------
def _clean(o):
    try:
        import numpy as np  # noqa
        if isinstance(o, np.generic):
            o = o.item()
        elif isinstance(o, np.ndarray):
            o = o.tolist()
    except ImportError:
        pass
    if isinstance(o, float):
        if math.isnan(o) or math.isinf(o):
            return None
        return o
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple, set)):
        return [_clean(v) for v in o]
    if isinstance(o, (_dt.datetime, _dt.date)):
        return o.isoformat()
    return o


def dump_json(obj, path):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(_clean(obj), f, ensure_ascii=False, indent=2, default=str)
    os.replace(tmp, path)  # atomic: a crash never leaves half-written JSON


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def now():
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path, limit=None):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(1 << 20)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


# --------------------------------------------------------------------------
# Logging: human log + structured ledger + errors
# --------------------------------------------------------------------------
class Logger:
    def __init__(self, ctx):
        self.ctx = ctx
        self.t0 = time.time()

    def _append(self, name, rec):
        with open(self.ctx.w("logs", name), "a", encoding="utf-8") as f:
            f.write(json.dumps(_clean(rec), ensure_ascii=False, default=str) + "\n")

    def info(self, msg):
        line = "[%s +%.1fs] %s" % (now(), time.time() - self.t0, msg)
        print(line, file=sys.stderr)
        with open(self.ctx.w("logs", "run.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")

    def ledger(self, stage, rule_id, description, **kw):
        """One auditable processing step: what changed, how many rows/cells."""
        rec = {"time": now(), "stage": stage, "rule_id": rule_id, "description": description}
        rec.update(kw)
        self._append("ledger.jsonl", rec)
        return rec

    def warn(self, stage, code, message, **kw):
        rec = {"time": now(), "stage": stage, "level": "warning", "code": code,
               "message": message}
        rec.update(kw)
        self._append("issues.jsonl", rec)
        self.info("WARN %s %s: %s" % (stage, code, message))
        return rec

    def prune_issues(self, stage):
        """Drop earlier issues of `stage` before it re-runs, so a fixed problem does not
        keep failing QC. The full history stays in logs/run.log."""
        path = self.ctx.w("logs", "issues.jsonl")
        if not os.path.exists(path):
            return 0
        keep, dropped = [], 0
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if rec.get("stage") == stage:
                    dropped += 1
                else:
                    keep.append(line if line.endswith("\n") else line + "\n")
        if dropped:
            with open(path, "w", encoding="utf-8") as f:
                f.writelines(keep)
            self.info("%s: %d earlier issue(s) of this stage superseded by the re-run" % (stage, dropped))
        return dropped

    def error(self, stage, err):
        if isinstance(err, SkillError):
            rec = err.to_dict()
        else:
            rec = {"code": "E_INTERNAL", "message": "%s: %s" % (type(err).__name__, err)}
        rec.update({"time": now(), "stage": stage, "level": "error",
                    "traceback": traceback.format_exc(limit=6)})
        self._append("issues.jsonl", rec)
        self.info("ERROR %s %s: %s" % (stage, rec["code"], rec["message"]))
        return rec


def read_jsonl(path):
    out = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
    return out


# --------------------------------------------------------------------------
# Naming helpers
# --------------------------------------------------------------------------
_UNIT_RE = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")


def split_name_unit(raw):
    """'Cement (component 1)(kg in a m^3 mixture)' -> ('Cement', ['component 1',
    'kg in a m^3 mixture']). Parenthesised parts are kept as notes/units."""
    raw = str(raw)
    notes = [m.strip() for m in _UNIT_RE.findall(raw) if m.strip()]
    base = _UNIT_RE.sub(" ", raw).strip()
    return (base or raw), notes


def snake(s):
    s = re.sub(r"[^0-9A-Za-z一-鿿]+", "_", str(s)).strip("_").lower()
    if not s:
        s = "col"
    if s[0].isdigit():
        s = "c_" + s
    return s


def clean_names(raw_names):
    """Return list of unique snake_case names derived from raw headers."""
    out, seen = [], {}
    for r in raw_names:
        base, _ = split_name_unit(r)
        n = snake(base)
        if n in seen:
            seen[n] += 1
            n = "%s_%d" % (n, seen[n])
        else:
            seen[n] = 1
        out.append(n)
    return out


def resolve_col(name, columns, field_map=None):
    """Find a column given a clean name, raw name, or case-insensitive match."""
    if name is None:
        return None
    if name in columns:
        return name
    low = {c.lower(): c for c in columns}
    if str(name).lower() in low:
        return low[str(name).lower()]
    s = snake(split_name_unit(name)[0])
    if s in columns:
        return s
    if field_map:
        for fm in field_map:
            if str(fm.get("raw_name")).strip().lower() == str(name).strip().lower():
                if fm.get("clean_name") in columns:
                    return fm["clean_name"]
    # a name that still carries a unit/description suffix, e.g. cement_component_1 -> cement
    pref = [c for c in columns if len(str(c)) >= 3 and s.startswith(str(c) + "_")]
    if pref:
        return max(pref, key=lambda c: len(str(c)))
    import difflib
    m = difflib.get_close_matches(s, list(columns), n=1, cutoff=0.85)
    return m[0] if m else None


def resolve_many(names, columns, field_map=None):
    """Resolve a list of names; returns (resolved, unresolved-with-suggestions)."""
    import difflib
    ok, bad = [], []
    for n in names or []:
        r = resolve_col(n, columns, field_map)
        if r:
            if r not in ok:
                ok.append(r)
        else:
            bad.append({"name": n, "did_you_mean": difflib.get_close_matches(
                snake(split_name_unit(str(n))[0]), list(columns), n=3, cutoff=0.5)})
    return ok, bad
