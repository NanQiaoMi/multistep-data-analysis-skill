"""Stage 7 - report. Every number in the report is rendered through a
registry (N) that records key -> value -> source file, written to
numbers_used.json. s8_verify re-scans the report and flags any number that
did not come from the registry ("orphan numbers"). Outputs report.md,
report.html (self-contained, figures embedded) and report_preview.pdf."""
import base64
import html
import math
import os
import re

from common import dump_json, load_json, now, read_jsonl


class N:
    def __init__(self):
        self.used = {}

    def __call__(self, key, value, digits=3, src="results.json", pct=False):
        if value is None or (isinstance(value, float) and (math.isnan(value) or math.isinf(value))):
            return "NA"
        if isinstance(value, bool):
            return str(value)
        if isinstance(value, int) or (isinstance(value, float) and value.is_integer() and abs(value) < 1e12 and digits == 0):
            s = "%d" % value
        elif isinstance(value, float):
            av = abs(value)
            if av != 0 and (av < 1e-3 or av >= 1e6):
                s = "%.*e" % (max(1, digits - 1), value)
            else:
                s = "%.*f" % (digits, value) if av < 100 else "%.*f" % (max(0, digits - 2), value)
        else:
            return str(value)
        if pct:
            s += "%"
        self.used.setdefault(s, []).append({"key": key, "value": value, "source": src})
        return s


def _table(rows, headers):
    if not rows:
        return "_（无）_\n"
    out = "| " + " | ".join(headers) + " |\n|" + "---|" * len(headers) + "\n"
    for r in rows:
        out += "| " + " | ".join(str(x).replace("|", "/").replace("\n", " ") for x in r) + " |\n"
    return out


def build_markdown(ctx, plan):
    n = N()
    intake = load_json(ctx.w("intake.json"), {}) or {}
    man = load_json(ctx.w("import_manifest.json"), {}) or {}
    fmap = load_json(ctx.w("field_map.json"), []) or []
    prof = load_json(ctx.w("profile.json"), {}) or {}
    cs = load_json(ctx.w("clean_summary.json"), {}) or {}
    res = load_json(ctx.w("results.json"), {}) or {}
    sqlr = load_json(ctx.w("sql_results.json"), {}) or {}
    figs = load_json(ctx.w("figures.json"), []) or []
    state = load_json(ctx.w("state.json"), {}) or {}
    agent = load_json(ctx.w("agent_notes.json"), {}) or {}
    issues = read_jsonl(ctx.w("logs", "issues.jsonl"))
    L = []
    a = L.append
    a("# 数据分析报告：%s\n" % intake.get("case_id"))
    a("> 自动生成于 %s。正文所有数字均由 `numbers_used.json` 追溯到计算结果文件；`qc_report.json` 记录了核验结果。\n" % now())
    # 0 summary
    a("## 0. 摘要\n")
    st = state.get("stages", {})
    bad = [s for s, v in st.items() if v.get("status") != "ok" and s not in ("report", "verify")]
    a("- 运行状态：%s\n" % ("全部步骤完成" if not bad else "以下步骤未完成：%s（相关结果缺失，见「不确定性、异常与需人工确认」一节）" % ", ".join(bad)))
    if cs:
        a("- 主数据表 `%s`：原始 %s 行，清洗后 %s 行，删除 %s 行（删除只按第 3 节的规则执行）。\n" % (
            cs.get("table"), n("rows_raw", cs.get("rows_raw"), 0, "clean_summary.json"),
            n("rows_clean", cs.get("rows_clean"), 0, "clean_summary.json"),
            n("rows_removed", cs.get("rows_removed"), 0, "clean_summary.json")))
    if res.get("tests"):
        sig = [t for t in res["tests"] if t.get("significant_after_holm")]
        a("- 分组比较（按 `%s`）：%s/%s 个变量在 Holm 校正后差异显著（alpha=%s）。\n" % (
            res.get("group_col"), n("n_sig", len(sig), 0), n("n_tests", len(res["tests"]), 0),
            n("alpha", res.get("alpha"), 2)))
    reg = res.get("regression")
    if reg:
        a("- 回归（`%s`，n=%s）：R²=%s，调整 R²=%s，5 折交叉验证 R²=%s。\n" % (
            reg["target"], n("reg.n", reg["n"], 0), n("reg.r2", reg["r2"]), n("reg.adj_r2", reg["adj_r2"]),
            n("reg.cv5_r2", reg["cv5_r2"])))
    if agent.get("summary"):
        a("- 分析者结论：%s\n" % agent["summary"])
    a("\n")
    # 1 sources
    a("## 1. 输入与来源\n")
    a("任务文件：`%s`；输出合同来源：`%s`。\n\n" % (intake.get("task_path"), intake.get("contract_source")))
    rows = []
    for m in intake.get("materials", []):
        rows.append([m.get("rel"), m.get("kind"), n("size:" + m.get("rel", ""), m.get("size"), 0, "intake.json"),
                     (m.get("sha256") or "")[:12]])
    a(_table(rows, ["文件", "类型", "字节", "sha256 前 12 位"]))
    rows = []
    for t, s in (man.get("tables_summary") or {}).items():
        meta = s.get("meta", {})
        rows.append([t, s.get("source"), n("rows:" + t, s.get("rows"), 0, "import_manifest.json"),
                     n("cols:" + t, s.get("cols"), 0, "import_manifest.json"), meta.get("encoding", "-"),
                     meta.get("delimiter", "-"), meta.get("has_header")])
    a("\n读入的数据表（全部按原始字符串读入，未做隐式类型转换）：\n\n")
    a(_table(rows, ["表", "来源", "行", "列", "编码", "分隔符", "有表头"]))
    a("\n主分析表：`%s`。\n\n" % man.get("primary_table"))
    # 2 field map
    a("## 2. 字段对齐\n")
    prim = man.get("primary_table")
    bt = lambda v: "`%s`" % v if v not in (None, "") else ""  # identifiers in backticks (not report numbers)
    rows = [[bt(f["raw_name"]), bt(f["clean_name"]), bt(f.get("notes_or_unit")), f["inferred_type"], bt(f["name_source"]),
             bt(f.get("dictionary_match")), bt(f.get("cross_table_matches"))] for f in fmap if f["table"] == prim]
    a(_table(rows, ["原始字段", "规范名", "单位/注释", "推断类型", "命名来源", "字典匹配", "跨表对应"]))
    a("\n完整映射（所有表）：`tables/field_map.csv`。分析角色：分组列=`%s`，目标列=`%s`，ID 列=`%s`（%s）。\n\n" % (
        plan.get("group_col"), plan.get("target_col"), plan.get("id_col"),
        "由分析者指定" if set(plan.get("_user_set", [])) & {"group_col", "target_col", "id_col"} else "启发式推断，需对照任务核实"))
    # 3 quality & cleaning
    a("## 3. 数据质量与清洗规则\n")
    ms = prof.get("missing_summary", {})
    d = prof.get("duplicates", {})
    a("- 缺失：共 %s 个缺失单元格（含 `?`、空串等占位符），涉及 %s 行。\n" % (
        n("missing_cells", ms.get("total_missing_cells"), 0, "profile.json"),
        n("rows_with_missing", ms.get("rows_with_any_missing"), 0, "profile.json")))
    a("- 完全重复行：%s 行（共 %s 组）。\n" % (n("dup_extra", d.get("n_exact_duplicate_rows_extra"), 0, "profile.json"),
                                       n("dup_groups", d.get("n_duplicate_groups"), 0, "profile.json")))
    os_ = (prof.get("outlier_summary") or {}).get("by_column", {})
    if os_:
        a("- 异常值（%s）：%s\n" % (prof["outlier_summary"]["method"],
                                   "；".join("`%s` %s 个" % (c, n("out:" + c, v["n_iqr_outliers"], 0, "profile.json")) for c, v in os_.items())))
    else:
        a("- 异常值：按 IQR 规则未发现。\n")
    if prof.get("type_problems"):
        a("- 类型问题：%s（原值记录在 `tables/coercion_failures.csv`）。\n" % "；".join(
            "`%s`" % c for c in prof["type_problems"]))
    if prof.get("range_violations"):
        a("- 取值范围越界：%s。\n" % "；".join("`%s` %s 个" % (c, n("rv:" + c, v["n_violations"], 0, "profile.json"))
                                           for c, v in prof["range_violations"].items()))
    for vd in prof.get("variant_diffs") or []:
        a("- 来源一致性：`%s` 与 `%s` 逐格比较，%s 个单元格不同，行数 %s vs %s（明细 `tables/variant_diff__%s__vs__%s.csv`）。\n" % (
            vd["table_a"], vd["table_b"], n("vd:" + vd["table_b"], vd["n_cell_diffs"], 0, "profile.json"),
            n("vda:" + vd["table_b"], vd["rows_a"], 0, "profile.json"), n("vdb:" + vd["table_b"], vd["rows_b"], 0, "profile.json"),
            vd["table_a"], vd["table_b"]))
    a("\n按顺序执行的清洗规则（每条规则的行数变化都可核对，`logs/ledger.jsonl` 有完整记录）：\n\n")
    rows = [[r["rule_id"], r["description"], n("rb:" + r["rule_id"], r["rows_before"], 0, "clean_summary.json"),
             n("ra:" + r["rule_id"], r["rows_after"], 0, "clean_summary.json"),
             n("cc:" + r["rule_id"], r["cells_changed"], 0, "clean_summary.json"),
             n("na:" + r["rule_id"], r["n_rows_affected"], 0, "clean_summary.json")] for r in cs.get("rules", [])]
    a(_table(rows, ["规则", "内容", "处理前行数", "处理后行数", "改动单元格", "涉及行数"]))
    a("\n逐行标记见 `tables/row_flags.csv`（`_row_id` 为原始数据行号，从 1 开始）。\n\n")
    # 4 statistics
    a("## 4. 统计分析\n")
    for dcs in res.get("decisions", []):
        ch = dcs["choice"]
        if isinstance(ch, dict):
            ch = "，".join("%s × %s" % (k, n("method_count:%s" % k, v, 0)) for k, v in ch.items())
        a("- **%s**：%s。依据：%s\n" % (dcs["step"], ch, dcs["why"]))
    if res.get("tests"):
        a("\n检验结果（p_holm 为跨变量 Holm 校正后的 p 值）：\n\n")
        rows = []
        for t in res["tests"]:
            v = t["variable"]
            es_name, es = ("eta²", t.get("eta_squared")) if t.get("eta_squared") is not None else (
                ("epsilon²", t.get("epsilon_squared")) if t.get("epsilon_squared") is not None else ("d", t.get("cohens_d")))
            rows.append([v, t.get("method") or t.get("error"), n("stat:" + v, t.get("statistic")), n("p:" + v, t.get("p")),
                         n("ph:" + v, t.get("p_holm_across_variables")), "%s=%s" % (es_name, n("es:" + v, es)),
                         " / ".join(n("gn:%s:%d" % (v, i), x, 0) for i, x in enumerate(t.get("group_n", []))),
                         t.get("why", "")])
        a(_table(rows, ["变量", "方法", "统计量", "p", "p_holm", "效应量", "各组 n", "方法选择理由"]))
        a("\n事后两两比较见 `tables/posthoc.csv`；分组描述统计见 `tables/descriptive_by_group.csv`。\n\n")
    cs_ = res.get("correlation_summary") or {}
    if cs_.get("strongest_pearson_pairs"):
        a("相关最强的变量对（Pearson r）：%s。完整矩阵：`tables/corr_pearson.csv`、`tables/corr_spearman.csv`。\n\n" % "；".join(
            "`%s`-`%s` r=%s" % (p["a"], p["b"], n("pr:%s:%s" % (p["a"], p["b"]), p["r"])) for p in cs_["strongest_pearson_pairs"]))
    if reg:
        dg = reg["diagnostics"]
        a("回归 `%s` ~ %s 个数值预测变量（%s 标准误）：F 检验 p=%s；Breusch-Pagan p=%s；Jarque-Bera p=%s；Durbin-Watson=%s；最大 VIF=%s。\n\n" % (
            reg["target"], n("reg.k", len(reg["predictors"]), 0), reg["se_type"], n("reg.F_p", reg["F_p"]),
            n("reg.bp_p", dg["breusch_pagan_p"]), n("reg.jb_p", dg["jarque_bera_p"]), n("reg.dw", dg["durbin_watson"]),
            n("reg.max_vif", dg["max_vif"], 2)))
        rows = [[c["term"], n("c:" + c["term"], c["coef"], 4), n("se:" + c["term"], c["se"], 4), n("rp:" + c["term"], c["p"]),
                 "[%s, %s]" % (n("lo:" + c["term"], c["ci_low"], 4), n("hi:" + c["term"], c["ci_high"], 4)),
                 n("vif:" + c["term"], c.get("vif"), 2)] for c in reg["coefficients"]]
        a(_table(rows, ["项", "系数", "标准误", "p", "95% CI", "VIF"]))
        a("\n")
    # 5 robustness
    a("## 5. 稳健性检验\n")
    if res.get("robustness"):
        for r in res["robustness"]:
            a("- %s：排除 %s 行后剩 %s 行，%s 个结论的显著性发生变化。\n" % (
                r["variant"], n("rx:" + r["variant"], r["rows_excluded"], 0), n("rn:" + r["variant"], r["n"], 0),
                n("rf:" + r["variant"], r["n_flips"], 0)))
            for c in r["changes"]:
                if c.get("significance_flipped"):
                    a("  - `%s`：p %s → %s\n" % (c.get("variable") or c.get("term"),
                                                 n("rfm:%s" % (c.get("variable") or c.get("term")), c.get("p_main")),
                                                 n("rfv:%s" % (c.get("variable") or c.get("term")), c.get("p_variant"))))
    else:
        a("没有被标记的重复行或异常值，因此未做排除后的对比。\n")
    a("\n")
    # 6 SQL
    a("## 6. SQL 查询与交叉核对\n")
    if sqlr.get("databases"):
        for db in sqlr["databases"]:
            a("- 数据库 `%s`：%s\n" % (db["path"], "；".join("`%s`(%s 行)" % (t["table"], n("dbt:%s:%s" % (db["path"], t["table"]), t["rows"], 0, "sql_results.json"))
                                                         for t in db.get("tables", [])) or db.get("error")))
        for c in sqlr.get("cross_checks", []):
            ok = sum(1 for i in c["items"] if i.get("agree"))
            a("- 交叉核对 `%s.%s` vs `%s`（%s 对齐）：%s/%s 项一致%s\n" % (
                c["db"], c["db_table"], c["primary_table"], c["column_alignment"], n("cc_ok:" + c["db_table"], ok, 0, "sql_results.json"),
                n("cc_n:" + c["db_table"], len(c["items"]), 0, "sql_results.json"), "" if c["all_agree"] else "，**存在不一致，见 sql_results.json**"))
        for qq in sqlr.get("queries", []):
            a("- 查询 `%s`：%s\n" % (qq["name"], "成功，%s 行，结果 `%s`" % (n("qrows:" + qq["name"], qq.get("rows"), 0, "sql_results.json"), qq.get("result_path"))
                                     if qq.get("status") == "ok" else "**失败**：%s" % qq.get("error")))
    else:
        a("输入中没有 SQLite 数据库。\n")
    a("\n")
    # 7 figures
    a("## 7. 图表\n")
    for f in figs:
        a("**%s**（%s）：%s 选型理由：%s 图中数据：`%s`。\n\n![%s](%s)\n\n" % (f["id"], f["type"], f["caption"], f["why"], f["data_path"], f["id"], f["path"]))
    # 8 uncertainty
    a("## 8. 不确定性、异常与需人工确认\n")
    for u in res.get("uncertainty", []) + agent.get("uncertainty", []):
        a("- %s\n" % u)
    for s in bad:
        a("- 步骤 `%s` 未完成：%s\n" % (s, (st[s].get("error") or {}).get("message")))
    hr = res.get("needs_human_review", []) + agent.get("needs_human_review", [])
    if hr:
        a("\n需人工确认：\n\n")
        for h in hr:
            a("- %s\n" % h)
    errs = [i for i in issues if i.get("level") in ("error", "warning")]
    if errs:
        a("\n运行中记录的问题（共 %s 条，完整见 `logs/issues.jsonl`）：\n\n" % n("n_issues", len(errs), 0, "logs/issues.jsonl"))
        for i in errs[:30]:
            a("- [%s] %s：`%s`\n" % (i.get("stage"), i.get("code"), str(i.get("message")).replace("`", "'")[:300]))
    a("\n")
    if agent.get("interpretation"):
        a("## 9. 分析者解读\n\n%s\n\n" % agent["interpretation"])
    a("## 10. 复现\n")
    env = intake.get("environment", {})
    a("```bash\nbash code/reproduce.sh   # 用同一份 plan.json 从原始输入重跑全部步骤\n```\n\n")
    a("环境：Python `%s`；pandas `%s`；numpy `%s`；scipy `%s`；matplotlib `%s`；SQLite `%s`；Skill `%s`。\n" % (
        env.get("python"), env.get("pandas"), env.get("numpy"), env.get("scipy"), env.get("matplotlib"),
        env.get("sqlite"), env.get("skill_version")))
    return "".join(L), n.used


def md_to_html(md, base_dir):
    out, in_table, in_code, in_list = [], False, False, False
    def inline(s):
        s = html.escape(s)
        s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
        s = re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", s)
        s = re.sub(r"(?<!\w)_([^_]+)_(?!\w)", r"<i>\1</i>", s)
        return s
    for line in md.splitlines():
        if line.startswith("```"):
            out.append("</pre>" if in_code else "<pre>")
            in_code = not in_code
            continue
        if in_code:
            out.append(html.escape(line))
            continue
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if all(re.match(r"^-+$", c) for c in cells):
                continue
            if not in_table:
                out.append("<table><tr>%s</tr>" % "".join("<th>%s</th>" % inline(c) for c in cells))
                in_table = True
            else:
                out.append("<tr>%s</tr>" % "".join("<td>%s</td>" % inline(c) for c in cells))
            continue
        if in_table:
            out.append("</table>")
            in_table = False
        m = re.match(r"^!\[(.*?)\]\((.*?)\)", line)
        if m:
            p = os.path.join(base_dir, m.group(2))
            if os.path.exists(p):
                with open(p, "rb") as f:
                    b64 = base64.b64encode(f.read()).decode()
                out.append('<p><img alt="%s" src="data:image/png;base64,%s" style="max-width:100%%"></p>' % (html.escape(m.group(1)), b64))
            continue
        if line.startswith("- ") or line.startswith("  - "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append("<li>%s</li>" % inline(line.strip()[2:]))
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        h = re.match(r"^(#{1,4})\s+(.*)", line)
        if h:
            lv = len(h.group(1))
            out.append("<h%d>%s</h%d>" % (lv, inline(h.group(2)), lv))
        elif line.startswith("> "):
            out.append("<blockquote>%s</blockquote>" % inline(line[2:]))
        elif line.strip():
            out.append("<p>%s</p>" % inline(line))
    if in_table:
        out.append("</table>")
    if in_list:
        out.append("</ul>")
    css = ("body{font-family:-apple-system,'Noto Sans CJK SC','PingFang SC',sans-serif;max-width:1000px;margin:24px auto;"
           "padding:0 16px;color:#1f1f1f;line-height:1.55}table{border-collapse:collapse;font-size:13px;margin:8px 0}"
           "td,th{border:1px solid #ddd;padding:4px 6px;text-align:left}th{background:#f5f5f5}code{background:#f3f3f3;"
           "padding:0 3px}blockquote{color:#555;border-left:3px solid #ccc;margin:0;padding-left:10px}")
    return "<!doctype html><html><head><meta charset='utf-8'><title>report</title><style>%s</style></head><body>%s</body></html>" % (
        css, "\n".join(out))


def pdf_preview(ctx, res, figs, path):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.backends.backend_pdf import PdfPages
        import matplotlib.image as mpimg
    except ImportError:
        return False
    cs = load_json(ctx.w("clean_summary.json"), {}) or {}
    with PdfPages(path) as pdf:
        fig = plt.figure(figsize=(8.27, 11.69))
        lines = ["Analysis report preview (full text: report.md / report.html)",
                 "case_id: %s" % (load_json(ctx.w("intake.json"), {}) or {}).get("case_id"),
                 "rows raw/clean: %s / %s" % (cs.get("rows_raw"), cs.get("rows_clean")),
                 "headline: %s" % res.get("headline", "")]
        y = 0.95
        import textwrap
        for ln in lines:
            for w in textwrap.wrap(ln.encode("ascii", "replace").decode(), 95):
                fig.text(0.06, y, w, fontsize=9, family="monospace")
                y -= 0.022
        pdf.savefig(fig)
        plt.close(fig)
        for f in figs:
            p = ctx.w(f["path"])
            if not os.path.exists(p):
                continue
            img = mpimg.imread(p)
            fig = plt.figure(figsize=(8.27, 11.69))
            ax = fig.add_axes([0.05, 0.12, 0.9, 0.82])
            ax.imshow(img)
            ax.axis("off")
            fig.text(0.05, 0.06, "\n".join(textwrap.wrap(f["caption"].encode("ascii", "replace").decode(), 100)), fontsize=8)
            pdf.savefig(fig)
            plt.close(fig)
    return True


def run(ctx, log, plan):
    md, used = build_markdown(ctx, plan)
    with open(ctx.w("report.md"), "w", encoding="utf-8") as f:
        f.write(md)
    dump_json(used, ctx.w("numbers_used.json"))
    with open(ctx.w("report.html"), "w", encoding="utf-8") as f:
        f.write(md_to_html(md, ctx.work_dir))
    ok = pdf_preview(ctx, load_json(ctx.w("results.json"), {}) or {}, load_json(ctx.w("figures.json"), []) or [],
                     ctx.w("report_preview.pdf"))
    log.ledger("report", "W0", "Report written", n_numbers=len(used), pdf=ok)
    return {"numbers": len(used), "pdf": ok}
