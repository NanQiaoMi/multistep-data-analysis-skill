# multistep-data-analysis（Skill v1.0.1）

面向科研表格数据的**可复现多步骤分析** Skill：从原始文件（CSV / TSV / UCI `.data` / Excel / JSON / SQLite）出发，依次完成导入、字段核对、清洗、统计检验、SQL 查询、作图、报告与自检，输出带证据链的 `result.json`。

设计原则：**脚本做计算，Agent 做决策**。所有数字由脚本算出并登记来源；Agent 只负责读任务、指定分析角色（分组列 / 目标列 / SQL）、阅读质检结果和撰写解读。这样既省请求次数（典型 6–10 次工具调用），又避免模型手算或编造数字。

## 1. 安装与依赖

- 把本目录整体放到 Skill 目录（评测环境为 `/skills/weekly-skill`），入口是 `SKILL.md`。
- 需要 `python3`（≥3.9）及 `pandas`、`numpy`、`scipy`、`matplotlib`；不需要 statsmodels、不联网。
- 缺少 scipy / matplotlib 时对应阶段记为失败并写入 `E_DEPENDENCY`，其他阶段照常产出。

## 2. 输入与输出

| 位置 | 默认 | 覆盖方式 |
|---|---|---|
| 输入 | `/input`（`case.json`、`task.md`、数据文件） | `--input-dir` 或环境变量 `MDA_INPUT` |
| 工作区 | `/app/work`（状态、日志、中间表） | `--work-dir` / `MDA_WORK` |
| 输出 | `/app/output`（`result.json`、报告、图、代码） | `--output-dir` / `MDA_OUTPUT` |

`result.json` 顶层包含 `output_contract` 的每个字段与 `case_id`；无法自动对应的字段为 `null` 并列在 `_pipeline._unfilled_fields`。字段映射规则见 `references/output_schema.md`。

输出目录主要内容：`report.md` / `report.html` / `report_preview.pdf`、`figures/*.png`（每张图配 `*_data.csv`）、`tables/`（清洗后数据、规则表、行标记、SQL 结果）、`logs/`（运行日志、清洗台账 ledger、问题清单 issues）、`code/`（脚本副本、plan.json、`reproduce.sh`）、`qc_report.json`、`numbers_used.json`（报告中每个数字的来源）。

## 3. 使用方法

```bash
S=/skills/weekly-skill
python3 $S/scripts/run_pipeline.py intake                 # 盘点材料，立即写出 partial 结果
python3 $S/scripts/run_pipeline.py set group_col=species \
  'sql_queries=[{"name":"n","sql":"SELECT species, COUNT(*) n FROM iris GROUP BY species"}]'
python3 $S/scripts/run_pipeline.py run                    # 全流程
python3 $S/scripts/run_pipeline.py from stats             # 只重跑某阶段及其下游
python3 $S/scripts/run_pipeline.py note --summary "..." --interpretation "..."
python3 $S/scripts/run_pipeline.py finalize               # 报告 + 发布 + result.json + 质检
python3 $S/scripts/run_pipeline.py status                 # 随时查看状态
```

本地试跑示例（合成数据，见 `examples/`）。首次调用记住三个目录，之后只需 `--work-dir`：

```bash
W=/tmp/ex/work
python3 scripts/run_pipeline.py intake --input-dir examples/input --work-dir $W --output-dir /tmp/ex/output
python3 scripts/run_pipeline.py set group_col=treatment --work-dir $W
python3 scripts/run_pipeline.py run --work-dir $W
python3 scripts/run_pipeline.py finalize --work-dir $W
```

## 4. 方法要点

| 阶段 | 做什么 | 详见 |
|---|---|---|
| 导入 | 全部按字符串读入；自动识别编码、分隔符、表头；无表头时按数据字典命名；SQLite 只读打开 | `scripts/s1_import.py` |
| 体检 | 缺失、类型异常、重复（整行 / 键 / ID）、范围、IQR 与稳健 z 离群、常数列、组样本量；同结构表逐格比对 | `scripts/s2_profile.py` |
| 清洗 | 规则 C1–C7，**默认只标记不删除**，每条规则记录前后行数与受影响行号，并校验行数守恒 | `references/cleaning_rules.md` |
| 统计 | 按正态性与方差齐性选择 t / Welch / Mann-Whitney 或 ANOVA / Welch ANOVA / Kruskal + 事后检验；Holm 校正；效应量；OLS 含 HC3、VIF、BP、JB、DW、5 折交叉验证 R² | `references/stats_decision_tree.md` |
| 稳健性 | 去掉重复或离群行后重跑，列出结论是否改变 | 同上 |
| SQL | 只读查询、20 秒超时；SQL 聚合与 pandas 结果交叉核对 | `scripts/s5_sql.py` |
| 作图 | 箱线 + 散点、直方图、Spearman 热图、目标散点、回归诊断；固定配色，每图附数据 | `references/chart_selection.md` |
| 自检 | 契约字段齐全、引用文件存在、行数守恒、报告数字可追溯、独立复算、SQL 交叉核对、图有数据、无运行错误 | `scripts/s8_verify.py` |

状态定义：所有阶段成功且所有质检通过才是 `complete`；有问题但有产出为 `partial`；导入失败为 `failed`。

## 5. 异常处理

空表、编码错误、无表头、类型混杂、损坏的数据库、SQL 错误、权限不足、缺依赖、多版本数据不一致等都有错误码，写入 `logs/issues.jsonl` 并出现在报告第 8 节，不会静默跳过。完整列表与应对方式见 `references/failure_playbook.md`。

## 6. 局限

- 默认假设观测相互独立；重复测量、配对设计、混合模型、生存分析、时间序列、分类模型不在自动流程内，需 Agent 自行补充并用 `note --change` 记录。
- 字段映射基于关键词，冷门的契约字段名可能需要 Agent 用 `note --field` 补填。
- 清洗默认保留重复与离群值，是否删除需人工确认（列入 `needs_human_review`）。
- 图中文字为 ASCII，避免评测环境缺中文字体。

## 7. 自检清单

`run_pipeline.py status` 中 `qc_failed` 为空、`unfilled_contract_fields` 为空（或已说明原因）、分析角色与任务一致、摘要与报告第 0 节一致。

## 8. 版本

见 `CHANGELOG.md`。许可证：MIT（`LICENSE`）。
