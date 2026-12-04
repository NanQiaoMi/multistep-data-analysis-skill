"""Stage 0 - intake: read /input/case.json + task.md, inventory materials,
parse the output contract, record environment versions, write a partial
result.json skeleton immediately (so a timeout still leaves an honest file)."""
import glob
import json
import os
import platform
import re
import sys

from common import SkillError, dump_json, now, sha256_file, SKILL_VERSION

TABLE_EXT = {".csv", ".tsv", ".txt", ".data", ".dat", ".xlsx", ".xls", ".json", ".parquet"}
DB_EXT = {".db", ".sqlite", ".sqlite3"}
DOC_EXT = {".md", ".pdf", ".names", ".yaml", ".yml", ".rst", ".html", ".docx"}
DICT_HINT = re.compile(r"(dict|codebook|schema|\.names$|field|column|variable|字典|字段|metadata|readme)",
                       re.I)
CONTRACT_KEYS = ("output_contract", "outputcontract", "output_schema", "contract",
                 "required_outputs", "output_fields", "outputs")


def _walk_keys(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            p = "%s.%s" % (path, k) if path else str(k)
            yield p, k, v
            for x in _walk_keys(v, p):
                yield x
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            for x in _walk_keys(v, "%s[%d]" % (path, i)):
                yield x


def normalize_contract(raw):
    """Turn whatever the contract looks like into [{name, description, ...}]."""
    fields = []
    if raw is None:
        return fields
    if isinstance(raw, str):
        s = raw.strip()
        try:
            return normalize_contract(json.loads(s))
        except ValueError:
            pass
        names = re.findall(r"`([A-Za-z_][\w\.]*)`", s)
        if not names:
            names = re.findall(r"^\s*[-*]\s*\**([A-Za-z_][\w]*)\**\s*[:：]", s, re.M)
        seen = set()
        for n in names:
            if n not in seen:
                seen.add(n)
                fields.append({"name": n, "description": None})
        return fields
    if isinstance(raw, dict):
        if "properties" in raw and isinstance(raw["properties"], dict):  # JSON schema
            req = set(raw.get("required", []))
            for k, v in raw["properties"].items():
                d = v if isinstance(v, dict) else {}
                fields.append({"name": k, "description": d.get("description"),
                               "type": d.get("type"), "enum": d.get("enum"),
                               "required": k in req or not req})
            return fields
        if "fields" in raw:
            return normalize_contract(raw["fields"])
        for k, v in raw.items():
            if isinstance(v, dict):
                fields.append({"name": k, "description": v.get("description") or v.get("desc"),
                               "type": v.get("type"), "enum": v.get("enum"),
                               "required": v.get("required", True)})
            else:
                fields.append({"name": k, "description": v if isinstance(v, str) else json.dumps(v, ensure_ascii=False),
                               "required": True})
        return fields
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                fields.append({"name": item, "description": None, "required": True})
            elif isinstance(item, dict):
                n = item.get("name") or item.get("field") or item.get("key") or item.get("id")
                if n:
                    fields.append({"name": n, "description": item.get("description") or item.get("desc"),
                                   "type": item.get("type"), "enum": item.get("enum"),
                                   "required": item.get("required", True)})
        return fields
    return fields


def classify(path):
    ext = os.path.splitext(path)[1].lower()
    base = os.path.basename(path).lower()
    if ext in DB_EXT:
        return "database"
    if DICT_HINT.search(base) and ext in {".csv", ".json", ".md", ".txt", ".names", ".yaml", ".yml", ".tsv"}:
        return "dictionary"
    if base in ("case.json", "task.md"):
        return "case"
    if ext == ".pdf":
        return "pdf"
    if ext in TABLE_EXT:
        return "table"
    if ext in DOC_EXT:
        return "document"
    if ext in {".png", ".jpg", ".jpeg", ".svg"}:
        return "image"
    # sniff sqlite magic header
    try:
        with open(path, "rb") as f:
            if f.read(16).startswith(b"SQLite format 3"):
                return "database"
    except OSError:
        pass
    return "other"


def env_versions():
    v = {"python": sys.version.split()[0], "platform": platform.platform(),
         "skill_version": SKILL_VERSION}
    for mod in ("pandas", "numpy", "scipy", "statsmodels", "matplotlib", "openpyxl", "xlrd"):
        try:
            m = __import__(mod)
            v[mod] = getattr(m, "__version__", "unknown")
        except Exception:
            v[mod] = None
    import sqlite3
    v["sqlite"] = sqlite3.sqlite_version
    return v


def run(ctx, log, plan):
    if not os.path.isdir(ctx.input_dir):
        raise SkillError("E_INPUT_MISSING", "Input dir %s not found" % ctx.input_dir,
                         hint="Pass --input-dir")
    case_path = os.path.join(ctx.input_dir, "case.json")
    case = {}
    if os.path.exists(case_path):
        try:
            with open(case_path, encoding="utf-8-sig") as f:
                case = json.load(f)
        except ValueError as e:
            log.warn("intake", "E_PARSE", "case.json is not valid JSON: %s" % e)
    else:
        log.warn("intake", "E_INPUT_MISSING", "case.json not found in %s" % ctx.input_dir)

    # task text: task.md in input dir, or embedded in case.json
    task_text, task_path = "", None
    cands = [os.path.join(ctx.input_dir, "task.md")] + glob.glob(os.path.join(ctx.input_dir, "**", "task.md"), recursive=True)
    for c in cands:
        if os.path.exists(c):
            task_path = c
            with open(c, encoding="utf-8-sig", errors="replace") as f:
                task_text = f.read()
            break
    if not task_text and isinstance(case, dict):
        for p, k, v in _walk_keys(case):
            if str(k).lower() in ("task", "task_md", "instruction", "instructions", "prompt") and isinstance(v, str):
                task_text = v
                break

    case_id = None
    if isinstance(case, dict):
        for p, k, v in _walk_keys(case):
            if str(k).lower() in ("case_id", "caseid") and isinstance(v, (str, int)):
                case_id = str(v)
                break
        if case_id is None and isinstance(case.get("id"), (str, int)):
            case_id = str(case["id"])
    if case_id is None:
        log.warn("intake", "E_CONTRACT", "case_id not found in case.json; using input folder name")
        case_id = os.path.basename(ctx.input_dir.rstrip("/")) or "unknown_case"

    # contract: inside case.json, or a separate contract file
    raw_contract, contract_src = None, None
    if isinstance(case, dict):
        for p, k, v in _walk_keys(case):
            if str(k).lower().replace("-", "_") in CONTRACT_KEYS and v:
                raw_contract, contract_src = v, "case.json:" + p
                break
    if raw_contract is None:
        for c in glob.glob(os.path.join(ctx.input_dir, "**", "*contract*"), recursive=True):
            if os.path.isfile(c):
                with open(c, encoding="utf-8-sig", errors="replace") as f:
                    raw_contract, contract_src = f.read(), c
                break
    if isinstance(raw_contract, str) and os.path.exists(os.path.join(ctx.input_dir, raw_contract)):
        p = os.path.join(ctx.input_dir, raw_contract)
        with open(p, encoding="utf-8-sig", errors="replace") as f:
            raw_contract, contract_src = f.read(), p
    fields = normalize_contract(raw_contract)
    if not fields:
        log.warn("intake", "E_CONTRACT", "No output_contract fields found; generic result schema will be used")

    # inventory every file under input dir
    materials = []
    for root, dirs, files in os.walk(ctx.input_dir):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for fn in sorted(files):
            p = os.path.join(root, fn)
            try:
                size = os.path.getsize(p)
                rec = {"path": p, "rel": os.path.relpath(p, ctx.input_dir), "size": size,
                       "kind": classify(p),
                       "sha256": sha256_file(p) if size < 500 * 1024 * 1024 else None}
            except PermissionError as e:
                rec = {"path": p, "rel": os.path.relpath(p, ctx.input_dir), "kind": "unreadable",
                       "error": "E_PERMISSION: %s" % e}
                log.warn("intake", "E_PERMISSION", "Cannot read %s" % p)
            materials.append(rec)

    intake = {"case_id": case_id, "case_path": case_path if os.path.exists(case_path) else None,
              "task_path": task_path, "task_text": task_text, "contract_source": contract_src,
              "contract_fields": fields, "materials": materials, "environment": env_versions(),
              "started_at": now()}
    dump_json(intake, ctx.w("intake.json"))
    dump_json({"source": contract_src, "fields": fields, "raw": raw_contract}, ctx.w("contract.json"))

    # seed the plan with data materials (user/agent edits are preserved)
    plan.setdefault("case_id", case_id)
    plan.setdefault("materials", [m["path"] for m in materials if m["kind"] in ("table", "database", "dictionary")])
    log.ledger("intake", "I0", "Inventoried input materials", n_materials=len(materials),
               kinds={k: sum(1 for m in materials if m["kind"] == k) for k in set(m["kind"] for m in materials)},
               n_contract_fields=len(fields))
    log.info("intake: case_id=%s, %d materials, %d contract fields" % (case_id, len(materials), len(fields)))
    return {"case_id": case_id, "n_materials": len(materials), "n_contract_fields": len(fields)}
