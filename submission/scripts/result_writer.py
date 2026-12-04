"""Build /app/output/result.json.

Every field of the case's output_contract is present. Each contract field is
mapped to pipeline content by keyword; anything that cannot be mapped is set
to null and listed in `_unfilled_fields` so the agent (or a reviewer) sees the
gap instead of a fabricated value. Agent-written values (via `fill`) win over
automatic values and are kept across re-runs.
"""
import os

from common import dump_json, load_json, now, read_jsonl, SKILL_VERSION

# ordered: first match wins. Keys are matched as substrings of the lowercased
# contract field name.
SYNONYMS = [
    ("case_id", ["case_id", "caseid"]),
    ("status", ["status", "state", "outcome"]),
    ("human_review", ["manual", "human", "confirm", "review", "人工", "复核", "判断", "确认"]),
    ("uncertainty", ["uncertain", "limitation", "caveat", "confidence", "不确定", "局限", "存疑", "风险", "限制"]),
    ("anomalies", ["anomal", "exception", "outlier", "missing", "error", "fail", "issue", "warning", "异常", "缺失", "失败"]),
    ("quality", ["quality", "qc", "check", "validation", "verify", "质量", "检查", "核验", "自检", "校验"]),
    ("rules", ["rule", "规则", "cleaning_log", "clean_rule", "整理", "处理记录", "预处理", "步骤"]),
    ("cleaned_data", ["clean", "清洗"]),
    ("sql", ["sql", "query", "database", "db_", "查询", "数据库"]),
    ("figures", ["figure", "chart", "plot", "visual", "graph", "图", "可视化"]),
    ("code", ["code", "script", "reproduc", "command", "代码", "复现"]),
    ("statistics", ["stat", "test", "analysis", "model", "regression", "anova", "统计", "检验", "分析", "差异", "相关", "回归"]),
    ("field_map", ["field", "mapping", "dictionary", "schema", "column", "字段"]),
    ("raw", ["raw", "snapshot", "original", "input", "原始"]),
    ("sources", ["source", "evidence", "provenance", "citation", "locat", "来源", "证据"]),
    ("logs", ["log", "trace", "ledger", "日志"]),
    ("versions", ["version", "environment", "env", "版本", "环境"]),
    ("changes", ["change", "modification", "edit", "变更", "修改"]),
    ("report", ["report", "报告"]),
    ("summary", ["summary", "main_result", "result", "conclusion", "answer", "finding", "主结果", "结论", "摘要", "核心", "发现", "要点"]),
    ("artifacts", ["artifact", "output", "file", "产物"]),
]


def map_field(name):
    n = str(name).lower()
    for key, words in SYNONYMS:
        if any(w in n for w in words):
            return key
    return None


def _rel(ctx, p):
    return os.path.relpath(p, ctx.output_dir) if p else p


def build_content(ctx, status, state):
    """Collect everything the pipeline has produced so far into one dict."""
    intake = load_json(ctx.w("intake.json"), {}) or {}
    results = load_json(ctx.w("results.json"), {}) or {}
    profile = load_json(ctx.w("profile.json"), {}) or {}
    clean = load_json(ctx.w("clean_summary.json"), {}) or {}
    sqlr = load_json(ctx.w("sql_results.json"), {}) or {}
    figs = load_json(ctx.w("figures.json"), []) or []
    qc = load_json(ctx.w("qc_report.json"), {}) or {}
    imp = load_json(ctx.w("import_manifest.json"), {}) or {}
    issues = read_jsonl(ctx.w("logs", "issues.jsonl"))
    agent = load_json(ctx.w("agent_notes.json"), {}) or {}

    def out(p):  # path inside output dir if it exists
        full = ctx.o(p)
        return p if os.path.exists(full) else None

    uncertainty = list(results.get("uncertainty", [])) + list(agent.get("uncertainty", []))
    limits = [s for s, v in (state.get("stages") or {}).items() if v.get("status") != "ok"]
    if limits:
        uncertainty.append("Stages not completed: %s; their outputs are missing or partial." % ", ".join(limits))

    content = {
        "case_id": intake.get("case_id"),
        "status": status,
        "summary": {
            "headline": agent.get("summary") or results.get("headline"),
            "key_numbers": results.get("key_numbers", {}),
            "primary_table": imp.get("primary_table"),
            "rows_raw": clean.get("rows_raw"), "rows_clean": clean.get("rows_clean"),
        },
        "cleaned_data": {"path": out("tables/clean.csv"), "flags_path": out("tables/row_flags.csv"),
                          "rows_raw": clean.get("rows_raw"), "rows_clean": clean.get("rows_clean"),
                          "columns": clean.get("columns")},
        "rules": {"path": out("tables/rules_table.csv"), "rules": clean.get("rules", []),
                  "ledger": out("logs/ledger.jsonl")},
        "statistics": {"path": out("results.json"), "tests": results.get("tests"),
                       "descriptive_path": out("tables/descriptive_by_group.csv") or out("tables/descriptive.csv"),
                       "correlation": results.get("correlation_summary"),
                       "regression": results.get("regression"),
                       "method_decisions": results.get("decisions", [])},
        "sql": {"path": out("sql_results.json"), "queries": sqlr.get("queries", []),
                "cross_checks": sqlr.get("cross_checks", []), "databases": sqlr.get("databases", [])},
        "figures": [{"path": f.get("path"), "data_path": f.get("data_path"), "type": f.get("type"),
                     "caption": f.get("caption"), "why_this_chart": f.get("why")} for f in figs],
        "code": {"scripts_dir": out("code"), "reproduce": out("code/reproduce.sh"),
                 "plan": out("plan.json"), "skill_version": SKILL_VERSION},
        "quality": {"path": out("qc_report.json"), "passed": qc.get("passed"),
                    "checks": qc.get("checks", [])},
        "anomalies": {
            "missing": profile.get("missing_summary"), "duplicates": profile.get("duplicates"),
            "outliers": profile.get("outlier_summary"), "type_problems": profile.get("type_problems"),
            "range_violations": profile.get("range_violations"),
            "source_variant_diffs": profile.get("variant_diffs"),
            "issues": [{k: i.get(k) for k in ("stage", "level", "code", "message")} for i in issues],
        },
        "uncertainty": uncertainty,
        "human_review": list(results.get("needs_human_review", [])) + list(agent.get("needs_human_review", [])),
        "field_map": {"path": out("tables/field_map.csv"), "tables": imp.get("tables_summary")},
        "raw": {"snapshot_manifest": out("raw_snapshot/manifest.json"),
                "materials": [{k: m.get(k) for k in ("rel", "kind", "size", "sha256")}
                              for m in intake.get("materials", [])]},
        "sources": {"input_dir": ctx.input_dir, "case_json": intake.get("case_path"),
                    "task_md": intake.get("task_path"), "contract_source": intake.get("contract_source"),
                    "materials": [m.get("rel") for m in intake.get("materials", [])],
                    "evidence_index": out("evidence_index.json")},
        "logs": {"run_log": out("logs/run.log"), "ledger": out("logs/ledger.jsonl"),
                 "issues": out("logs/issues.jsonl"), "state": out("state.json")},
        "versions": intake.get("environment"),
        "changes": {"ledger": out("logs/ledger.jsonl"), "agent_changes": agent.get("changes", []),
                    "plan_overrides": load_json(ctx.w("plan.json"), {}).get("_user_set", [])},
        "report": {"markdown": out("report.md"), "html": out("report.html"), "pdf_preview": out("report_preview.pdf")},
        "artifacts": sorted(
            os.path.relpath(os.path.join(r, f), ctx.output_dir)
            for r, _, fs in os.walk(ctx.output_dir) for f in fs if f != "result.json"),
    }
    return content


def write_result(ctx, status, state, fields=None):
    contract = load_json(ctx.w("contract.json"), {}) or {}
    fields = fields if fields is not None else contract.get("fields", [])
    agent = load_json(ctx.w("agent_notes.json"), {}) or {}
    fills = agent.get("fields", {})
    content = build_content(ctx, status, state)

    result = {}
    unfilled, mapping = [], {}
    for f in fields:
        name = f["name"]
        if name in fills:
            result[name] = fills[name]
            mapping[name] = "agent"
            continue
        key = map_field(name)
        if key is not None and content.get(key) not in (None, [], {}):
            result[name] = content[key]
            mapping[name] = key
        else:
            result[name] = None
            unfilled.append(name)
            mapping[name] = None
    # always-present core block (does not replace contract fields)
    result.setdefault("case_id", content["case_id"])
    result.setdefault("status", status)
    for extra in fills:
        result.setdefault(extra, fills[extra])
    result["_pipeline"] = {
        "skill_version": SKILL_VERSION, "written_at": now(), "status": status,
        "contract_fields": [f["name"] for f in fields], "field_mapping": mapping,
        "_unfilled_fields": unfilled,
        "note": "Fields mapped to null could not be derived from actual pipeline outputs; "
                "they are left empty rather than guessed.",
        "stages": state.get("stages"),
        "uncertainty": content["uncertainty"],
        "evidence": {k: content[k] for k in ("sources", "logs", "code", "report", "raw")},
    }
    if not fields:
        # no contract: emit the full generic structure
        for k, v in content.items():
            result.setdefault(k, v)
    dump_json(result, ctx.o("result.json"))
    return result
