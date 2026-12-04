#!/usr/bin/env python3
"""Orchestrator for the multistep data-analysis skill.

Commands (all accept --input-dir/--work-dir/--output-dir; defaults follow the
runtime contract /input, /app/work, /app/output):
  intake                read case + contract, inventory files, write partial result.json
  run                   run every stage from intake to verify (fresh)
  resume                re-run failed/pending stages and everything downstream
  from <stage>          re-run <stage> and everything downstream
  set k=v [k=v ...]     edit plan.json (JSON values allowed; dotted keys: dedup.mode=drop_exact)
  note [--summary ..] [--interpretation ..] [--uncertainty ..] [--review ..]
       [--change ..] [--field name=json]   record agent-authored text / contract values
  finalize              rebuild report, publish outputs, write result.json, verify
  status                compact JSON summary for the agent (stages, QC, unfilled fields)
Each command prints one short JSON line to stdout; details go to logs."""
import argparse
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from common import Ctx, Logger, SkillError, dump_json, load_json, now, read_jsonl, resolve_many  # noqa: E402
import result_writer  # noqa: E402

STAGES = ["intake", "import", "profile", "clean", "stats", "sql", "plots", "report"]
DEPS = {"import": ["intake"], "profile": ["import"], "clean": ["profile"], "stats": ["clean"],
        "sql": ["import"], "plots": ["clean"], "report": []}


def stage_module(name):
    import importlib
    return importlib.import_module({"intake": "s0_intake", "import": "s1_import", "profile": "s2_profile",
                                    "clean": "s3_clean", "stats": "s4_stats", "sql": "s5_sql",
                                    "plots": "s6_plots", "report": "s7_report", "verify": "s8_verify"}[name])


def load_plan(ctx):
    return load_json(ctx.w("plan.json"), {}) or {}


def save_plan(ctx, plan):
    dump_json(plan, ctx.w("plan.json"))


def load_state(ctx):
    return load_json(ctx.w("state.json"), {"stages": {}}) or {"stages": {}}


def run_stage(ctx, log, name, plan, state):
    st = state["stages"]
    log.prune_issues(name)
    for d in DEPS.get(name, []):
        if st.get(d, {}).get("status") != "ok":
            st[name] = {"status": "skipped", "reason": "upstream stage '%s' not ok" % d, "at": now()}
            log.warn(name, "SKIPPED", "upstream stage %s not ok" % d)
            return
    t0 = time.time()
    st[name] = {"status": "running", "started": now()}
    dump_json(state, ctx.w("state.json"))
    try:
        out = stage_module(name).run(ctx, log, plan)
        st[name] = {"status": "ok", "seconds": round(time.time() - t0, 2), "summary": out, "at": now()}
    except Exception as e:  # every failure is recorded, never swallowed
        rec = log.error(name, e)
        st[name] = {"status": "failed", "seconds": round(time.time() - t0, 2), "at": now(),
                    "error": {k: rec.get(k) for k in ("code", "message", "hint")}}
    save_plan(ctx, plan)
    dump_json(state, ctx.w("state.json"))


def rotate_logs(ctx):
    """A fresh `run` starts clean logs; earlier ones are kept under logs/previous/."""
    names = [f for f in ("run.log", "ledger.jsonl", "issues.jsonl") if os.path.exists(ctx.w("logs", f))]
    if not names:
        return
    dst = ctx.w("logs", "previous", time.strftime("%Y%m%dT%H%M%S"))
    os.makedirs(dst, exist_ok=True)
    for f in names:
        shutil.move(ctx.w("logs", f), os.path.join(dst, f))


def overall_status(state, qc):
    st = state.get("stages", {})
    if st.get("import", {}).get("status") != "ok":
        return "failed"
    if all(st.get(s, {}).get("status") == "ok" for s in STAGES) and qc and qc.get("passed") \
            and all(c.get("passed") for c in qc.get("checks", [])):
        return "complete"
    return "partial"


def publish(ctx, log):
    """Copy deliverables from work dir to output dir (+ code, raw snapshot, reproduce.sh)."""
    o = ctx.output_dir
    for sub in ("tables", "figures", "logs"):
        src = ctx.w(sub)
        if os.path.isdir(src):
            dst = os.path.join(o, sub)
            if os.path.isdir(dst):
                shutil.rmtree(dst)
            shutil.copytree(src, dst)
    for f in ("report.md", "report.html", "report_preview.pdf", "results.json", "sql_results.json", "profile.json",
              "clean_summary.json", "qc_report.json", "plan.json", "state.json", "numbers_used.json", "intake.json",
              "contract.json", "field_map.json", "figures.json", "import_manifest.json", "agent_notes.json"):
        if os.path.exists(ctx.w(f)):
            shutil.copy2(ctx.w(f), os.path.join(o, f))
    code = os.path.join(o, "code")
    os.makedirs(os.path.join(code, "scripts"), exist_ok=True)
    for f in os.listdir(ctx.scripts_dir):
        if f.endswith(".py"):
            shutil.copy2(os.path.join(ctx.scripts_dir, f), os.path.join(code, "scripts", f))
    shutil.copy2(ctx.w("plan.json"), os.path.join(code, "plan.json"))
    with open(os.path.join(code, "reproduce.sh"), "w") as f:
        f.write("#!/usr/bin/env bash\n# Re-run the whole analysis from the original inputs with the same plan.\n"
                "set -euo pipefail\nHERE=\"$(cd \"$(dirname \"$0\")\" && pwd)\"\n"
                "INPUT=\"${1:-%s}\"\nOUT=\"${2:-$HERE/../reproduced}\"\n"
                "python3 \"$HERE/scripts/run_pipeline.py\" run --plan \"$HERE/plan.json\" --input-dir \"$INPUT\" "
                "--work-dir \"$OUT/work\" --output-dir \"$OUT/output\"\n" % ctx.input_dir)
    # raw snapshot: copy inputs if small, always write manifest with hashes
    intake = load_json(ctx.w("intake.json"), {}) or {}
    mats = intake.get("materials", [])
    total = sum(m.get("size") or 0 for m in mats)
    snap = os.path.join(o, "raw_snapshot")
    os.makedirs(snap, exist_ok=True)
    copied = total <= 50 * 1024 * 1024
    if copied:
        for m in mats:
            dst = os.path.join(snap, "files", m["rel"])
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            try:
                shutil.copy2(m["path"], dst)
            except OSError as e:
                log.warn("publish", "E_PERMISSION", "raw snapshot copy failed for %s: %s" % (m["rel"], e))
    dump_json({"copied_files": copied, "total_bytes": total,
               "files": [{k: m.get(k) for k in ("rel", "size", "sha256", "kind")} for m in mats]},
              os.path.join(snap, "manifest.json"))
    dump_json({
        "how_to_check": "Every claim in report.md maps to a file below; numbers_used.json maps each printed number "
                        "to its key and source file; qc_report.json lists independent re-computations.",
        "raw_inputs": "raw_snapshot/manifest.json", "field_alignment": "tables/field_map.csv",
        "cleaning_rules": "tables/rules_table.csv", "row_level_flags": "tables/row_flags.csv",
        "processing_ledger": "logs/ledger.jsonl", "issues": "logs/issues.jsonl", "clean_table": "tables/clean.csv",
        "statistics": "results.json", "sql": "sql_results.json", "figures": "figures.json",
        "report_numbers": "numbers_used.json", "qc": "qc_report.json", "code": "code/", "reproduce": "code/reproduce.sh"},
        os.path.join(o, "evidence_index.json"))


def finalize(ctx, log, plan, state):
    run_stage(ctx, log, "report", plan, state)
    publish(ctx, log)
    result_writer.write_result(ctx, "partial", state)
    # verify against published outputs, then write the final status
    try:
        log.prune_issues("verify")
        stage_module("verify").run(ctx, log, plan)
        state["stages"]["verify"] = {"status": "ok", "at": now()}
    except Exception as e:
        rec = log.error("verify", e)
        state["stages"]["verify"] = {"status": "failed", "error": {k: rec.get(k) for k in ("code", "message")}}
    dump_json(state, ctx.w("state.json"))
    qc = load_json(ctx.w("qc_report.json"), {}) or {}
    status = overall_status(state, qc)
    publish(ctx, log)
    res = result_writer.write_result(ctx, status, state)
    return status, qc, res


def _qc_hint(ctx, c):
    d = c.get("detail") or {}
    if c["id"] == "report_numbers_traceable" and isinstance(d, dict):
        return {"orphan_numbers": [o.get("token") for o in d.get("orphans", [])][:20],
                "fix": "quote only numbers from report.md, results.json or output tables/*.csv (same rounding) in note text, "
                       "then finalize"}
    if c["id"] == "no_run_errors" and isinstance(d, dict):
        codes = set(d.get("codes") or [])
        iss = [i for i in read_jsonl(ctx.w("logs", "issues.jsonl")) if i.get("code") in codes]
        return {"codes": d.get("codes"), "messages": [str(i.get("message"))[:200] for i in iss][:8],
                "fix": "fix the cause and re-run the stage (`from <stage>`); old issues of a re-run stage are replaced"}
    return str(d)[:400]


def _columns(ctx):
    fm = load_json(ctx.w("field_map.json"), []) or []
    plan = load_plan(ctx)
    prim = plan.get("primary_table")
    tabs = {}
    for f in fm:
        tabs.setdefault(f.get("table"), []).append(f.get("clean_name"))
    if not tabs:
        return None
    t = prim if prim in tabs else max(tabs, key=lambda k: len(tabs[k]))
    return {"table": t, "names": tabs[t]}


COLUMN_KEYS = ("group_col", "target_col", "id_col", "predictors", "analysis_cols", "numeric_cols",
               "nonnegative_cols", "ranges", "dedup.keys")


def _check_set_columns(ctx, plan, keys):
    """After import, check that column names given with `set` exist (else they would be ignored)."""
    cols = _columns(ctx)
    if not cols:
        return {"columns_check": "columns are known after import: check `columns` in the `run` output"}
    names = []
    for k in keys:
        if k not in COLUMN_KEYS:
            continue
        v = plan
        for p in k.split("."):
            v = v.get(p) if isinstance(v, dict) else None
        names += list(v.keys()) if isinstance(v, dict) else (v if isinstance(v, list) else [v])
    fm = load_json(ctx.w("field_map.json"), []) or []
    _, bad = resolve_many([n for n in names if n], cols["names"], fm)
    res = {"columns": cols}
    if bad:
        res["ok"] = False
        res["unresolved_columns"] = bad
        res["fix"] = "use names from `columns` (snake_case, units removed); unresolved names are ignored"
    return res


def summary(ctx, state, qc=None, res=None):
    res = res or load_json(ctx.o("result.json"), {}) or {}
    qc = qc or load_json(ctx.w("qc_report.json"), {}) or {}
    plan = load_plan(ctx)
    st = {k: v.get("status") for k, v in state.get("stages", {}).items()}
    errs = {k: v.get("error") for k, v in state.get("stages", {}).items() if v.get("error")}
    pipe = res.get("_pipeline", {})
    return {"status": pipe.get("status"), "stages": st, "errors": errs,
            "qc_failed": [c["id"] for c in qc.get("checks", []) if not c["passed"]],
            "qc_detail": {c["id"]: _qc_hint(ctx, c) for c in qc.get("checks", []) if not c["passed"]},
            "columns": _columns(ctx),
            "unfilled_contract_fields": pipe.get("_unfilled_fields"),
            "plan_roles": {k: plan.get(k) for k in ("primary_table", "group_col", "target_col", "id_col")},
            "headline": (load_json(ctx.w("results.json"), {}) or {}).get("headline"),
            "result": ctx.o("result.json"), "report": ctx.o("report.md")}


def parse_value(v):
    try:
        return json.loads(v)
    except ValueError:
        return v


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["intake", "run", "resume", "from", "set", "note", "finalize", "status"])
    ap.add_argument("args", nargs="*")
    ap.add_argument("--input-dir")
    ap.add_argument("--work-dir")
    ap.add_argument("--output-dir")
    ap.add_argument("--plan", help="seed plan.json from this file (used by reproduce.sh)")
    ap.add_argument("--summary")
    ap.add_argument("--interpretation")
    ap.add_argument("--uncertainty", action="append")
    ap.add_argument("--review", action="append")
    ap.add_argument("--change", action="append")
    ap.add_argument("--field", action="append", help="name=json value for a contract field")
    a = ap.parse_args(argv)
    try:
        ctx = Ctx(a.input_dir, a.work_dir, a.output_dir)
    except SkillError as e:
        print(json.dumps({"status": "failed", "error": e.to_dict()}, ensure_ascii=False))
        return 2
    log = Logger(ctx)
    if a.plan:
        seeded = load_json(a.plan, {}) or {}
        cur = load_plan(ctx)
        cur.update(seeded)
        save_plan(ctx, cur)
    plan = load_plan(ctx)
    state = load_state(ctx)

    if a.command == "set":
        user = set(plan.get("_user_set", []))
        for kv in a.args:
            if "=" not in kv:
                print(json.dumps({"error": "expected key=value, got %s" % kv}))
                return 2
            k, v = kv.split("=", 1)
            tgt = plan
            parts = k.split(".")
            if parts[0] == "tables" and len(parts) >= 3:  # table names may not contain dots
                tgt = plan.setdefault("tables", {}).setdefault(parts[1], {})
                parts = parts[2:]
            for p in parts[:-1]:
                tgt = tgt.setdefault(p, {})
            tgt[parts[-1]] = parse_value(v)
            user.add(k.split(".")[0] if not k.startswith("tables.") else k)
        plan["_user_set"] = sorted(user)
        save_plan(ctx, plan)
        log.ledger("plan", "U0", "Plan edited by agent", edits=a.args)
        out = {"ok": True, "plan_roles": {k: plan.get(k) for k in ("primary_table", "group_col", "target_col", "id_col")},
               "edited": a.args}
        out.update(_check_set_columns(ctx, plan, [kv.split("=", 1)[0] for kv in a.args]))
        print(json.dumps(out, ensure_ascii=False))
        return 0

    if a.command == "note":
        notes = load_json(ctx.w("agent_notes.json"), {}) or {}
        if a.summary:
            notes["summary"] = a.summary
        if a.interpretation:
            notes["interpretation"] = a.interpretation
        for k, vals in (("uncertainty", a.uncertainty), ("needs_human_review", a.review), ("changes", a.change)):
            if vals:
                notes.setdefault(k, []).extend(vals)
        for fv in a.field or []:
            k, v = fv.split("=", 1)
            notes.setdefault("fields", {})[k] = parse_value(v)
        dump_json(notes, ctx.w("agent_notes.json"))
        log.ledger("agent", "N0", "Agent notes recorded", keys=sorted(notes))
        print(json.dumps({"ok": True, "notes_keys": sorted(notes)}))
        return 0

    if a.command == "status":
        print(json.dumps(summary(ctx, state), ensure_ascii=False, default=str))
        return 0

    if a.command == "intake":
        state = {"stages": {}}
        run_stage(ctx, log, "intake", plan, state)
        publish_ok = state["stages"]["intake"]["status"] == "ok"
        if publish_ok:
            save_plan(ctx, plan)
        result_writer.write_result(ctx, "partial" if publish_ok else "failed", state)
        contract = load_json(ctx.w("contract.json"), {}) or {}
        intake = load_json(ctx.w("intake.json"), {}) or {}
        print(json.dumps({"stage": state["stages"]["intake"], "case_id": intake.get("case_id"),
                          "contract_fields": [f["name"] for f in contract.get("fields", [])],
                          "materials": [(m["rel"], m["kind"]) for m in intake.get("materials", [])],
                          "task_md": intake.get("task_path"),
                          "next": "read task.md; set roles with `set`; then `run`"}, ensure_ascii=False))
        return 0

    if a.command == "run":
        state = {"stages": {}}
        rotate_logs(ctx)
        todo = STAGES[:-1]
    elif a.command == "resume":
        st = state["stages"]
        first = next((s for s in STAGES[:-1] if st.get(s, {}).get("status") != "ok"), None)
        todo = STAGES[STAGES.index(first):-1] if first else []
    elif a.command == "from":
        if not a.args or a.args[0] not in STAGES:
            print(json.dumps({"error": "usage: from <%s>" % "|".join(STAGES)}))
            return 2
        todo = STAGES[STAGES.index(a.args[0]):-1]
    else:  # finalize
        todo = []
    for s in todo:
        run_stage(ctx, log, s, plan, state)
        plan = load_plan(ctx)
        if s == "intake":  # honest partial result as early as possible
            result_writer.write_result(ctx, "partial", state)
    status, qc, res = finalize(ctx, log, plan, state)
    print(json.dumps(summary(ctx, state, qc, res), ensure_ascii=False, default=str))
    return 0 if status != "failed" else 1


if __name__ == "__main__":
    sys.exit(main())
