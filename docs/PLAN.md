# 「多步骤数据分析 Agent」Skill 执行计划（蓝图 v1，待确认）

> 依据：平台 API `GET /api/challenges/agent-6aefb2fd`（2026-12-04 拉取）与题面原文。
> 评分方式：`human_review_only`，人工按 100 分 + GitHub 5 分评审。

---

## 0. 题目本质：一句话

交的不是答案，是一个 **Skill**：评测时平台把它装到 `/skills/weekly-skill`，用 **DeepSeek Harness** 在 3 个固定案例上跑（每个条件重复 3 次），
再和"不加载 Skill 的基础 Agent"对比。所以 Skill 必须让一个**能力一般、预算很紧**的模型，
稳定地从原始表一路走到「清洗表 + 统计 + 图 + 报告 + result.json」，且每一步都能复核。

## 1. 已知约束（直接决定设计）

| 约束 | 数值 / 内容 | 对设计的影响 |
|---|---|---|
| 模型请求上限 | 64 次 | 绝不能让模型一步步手写代码；**重活全部交给预置脚本**，目标 ≤15 次请求跑完 |
| 总时长 | 900 秒 | 全管线脚本单案例 ≤90 秒；先写"部分结果"再逐步完善 |
| 单次回复 | 16384 tokens（含推理） | SKILL.md 要短（≤250 行），细节拆到 references/ 按需读 |
| 输入 | `/input/case.json` + `task.md` + 材料 | 不能假设字段名；先读实际文件 |
| 输出 | `/app/output/result.json`（含 output_contract 全部字段 + case_id）+ 可编辑产物 + 渲染预览 | 合同字段**运行时动态读取**，逐项填写，缺的写 null + 原因 |
| 工作目录 | `/app/work` | 中间产物、日志、检查点放这里 |
| Skill 资源 | ≤50 个 UTF-8 文本文件，单个 ≤500KB，总 ≤2MB，无软链接 | 不能带数据集、不能带二进制 |
| 预装工具 | scientific-python、SQLite | 脚本依赖限于 pandas/numpy/scipy/statsmodels/matplotlib + 标准库 sqlite3；缺包时要降级而非崩溃 |
| 案例数据 | UCI Concrete(1030 行)、Iris(150 行, bezdek 版本)、Wine(178 行) 快照 + 真实 SQLite 库 | 覆盖回归型、分类分组型两类结构；要处理无表头文件、版本差异、SQL 与表格交叉核对 |
| 禁止 | 预制答案、伪造数据/软件状态 | Skill 里只放**通用方法与检查规则**，不写这三个数据集的结论 |

**未知项**：output_contract 的具体字段、任务原文、resources.yaml 只在运行时可见 → 设计上必须"读合同 → 按合同填"，不能硬编码。

## 2. 选定突破方向

题目给了 5 个方向，**主攻「清洗与异常处理 + 报告数字回填」，并把其余 3 个做成必经检查点**。理由：
- 16 条评分细则里"可核验性、证据链、不静默丢数据、数字同源"占比最大，正好是基础 Agent 最弱的地方；
- 3 个案例都是干净度较高的经典数据，差距不在"能不能算出均值"，而在"能不能说清楚做了什么、为何这么做、数字能否回算"。

核心卖点（创新增益要证明的东西）：
1. **账本式流水线**：每一步记录"行数前/后、受影响行 ID、分布变化、规则编号"，形成可重放的 `ledger.jsonl`；
2. **双路核算**：同一个统计量用 pandas 和 SQL（或两种实现）各算一次，不一致即报警；
3. **数字回填 + 反向校验**：报告里每个数字来自 `results.json` 的键，最后脚本扫描报告，确认没有"孤儿数字"；
4. **检查点续跑**：任一步失败，状态写入 `state.json`，可从失败步重跑，不必从头来；
5. **错误分类码**：空表、列缺失、类型不符、除零、编码错误、数据库连不上、权限不足 → 各有代码与处置方式，结果标为 partial 而不是崩溃或编造。

## 3. Skill 结构（提交物）

```
submission/
├── SKILL.md                    # 入口：用途、触发条件、5 步快速路径、预算纪律、失败处理（短）
├── README.md                   # 完整使用说明、安装、输入输出解释、限制、自查方法
├── GITHUB_URL.txt              # 第一行公开仓库链接
├── CHANGELOG.md / LICENSE
├── scripts/
│   ├── run_pipeline.py         # 总调度：按阶段运行、写检查点、支持 --resume / --stage
│   ├── common.py               # 日志、账本、错误码、哈希、JSON 工具
│   ├── s0_intake.py            # 读 case.json/task.md，列材料，解析 output_contract → contract.json；记录环境版本
│   ├── s1_import.py            # 读 CSV/TSV/DATA/XLSX/JSON/SQLite；编码与分隔符探测、无表头识别、数据字典对齐 → field_map.csv；原始快照 sha256
│   ├── s2_profile.py           # 类型、缺失(含 '?', '', NA, -999 等哨兵值)、完全/主键重复、值域、IQR+MAD 异常、类别平衡、来源版本指纹
│   ├── s3_clean.py             # 按规则表执行清洗；每条规则写账本；默认"标记不删除"，删除必须有规则依据
│   ├── s4_stats.py             # 描述统计；前提检验(正态/方差齐/样本量)→ 自动选 ANOVA/Welch/Kruskal、事后检验+Holm 校正、效应量；相关与回归(VIF、残差诊断)；决策日志
│   ├── s5_sql.py               # SQLite 只读连接、schema 内省、带超时查询、与 pandas 结果交叉核对、失败记录
│   ├── s6_plots.py             # 按数据形态选图(箱线+散点/直方/散点+拟合/热图)；每张图配一份底层数据 CSV
│   ├── s7_report.py            # 模板 + results.json 回填 → report.md / report.html（+ PDF 若可用）
│   └── s8_verify.py            # 质检：合同字段齐全、文件存在、报告数字可追溯、重算一致、状态诚实
├── references/
│   ├── stats_decision_tree.md  # 检验方法选择依据
│   ├── chart_selection.md      # 图型选择规则
│   ├── cleaning_rules.md       # 缺失/异常/重复处理优先级
│   ├── failure_playbook.md     # 错误码 → 处置
│   └── output_schema.md        # result.json 通用结构与字段解释
├── templates/report_template.md
└── examples/                   # 自造的小型合成数据（明确标注为示例）+ 示例调用与示意输出
```
（约 25 个文本文件，远低于 50 个上限）

### 运行时快速路径（写进 SKILL.md，目标 ≤15 次模型请求）
1. `python run_pipeline.py --stage intake` → 读合同摘要，**立刻写一个 status=partial 的 result.json 骨架**
2. 读 task.md，按需调整 `analysis_plan.json`（例如指定分组列、目标变量、要跑的 SQL）
3. `python run_pipeline.py --resume` 一次跑完导入→剖析→清洗→统计→SQL→出图→报告
4. 读 `qc_report.json`：若有失败，按 failure_playbook 修参数后 `--resume`
5. 模型只做"解释性"内容：结论措辞、不确定性说明、人工确认项；再跑 `s8_verify` 收尾

## 4. 实施阶段与验收

| 阶段 | 内容 | 产出 | 验收标准 |
|---|---|---|---|
| P0 准备 | 建项目目录 + git；Python 虚拟环境（本机缺 pandas 等）；你自行配置平台 token；装官方 submit-attempt 技能看提交格式 | 仓库骨架 | `python -c "import pandas,scipy,statsmodels,matplotlib"` 通过 |
| P1 合同与骨架 | s0 + common + run_pipeline 调度/检查点 + 错误码 | 能对任意 case.json 生成 result.json 骨架 | 合同字段 100% 出现在骨架中 |
| P2 核心管线 | s1–s4、s6 | 清洗表、统计结果、图 | 3 个模拟案例全通，单案例 ≤90 秒 |
| P3 SQL 与异常 | s5 + 8 类故障注入 | 交叉核对报告 | 每类故障：给出正确错误码、status=partial、不崩溃、不编造 |
| P4 报告与核验 | s7、s8、模板 | report.md/html/pdf、qc_report.json | 报告中孤儿数字 = 0；重算差异 = 0 |
| P5 本地对照评测 | 用公开 UCI 数据仿造 3 个案例 + 扰动版；分别以"无 Skill / 有 Skill"让 Agent 跑，按 16 条评分维度打分 | `eval/` 下对照表、日志、耗时、请求数 | 有 Skill 组在质量清单上稳定领先；记录真实数字，不夸大 |
| P6 文档与发布 | README、示例、GitHub 公开、GITHUB_URL.txt、打包检查（文件数/大小/无软链） | 可提交目录 | 未登录浏览器能打开仓库链接；`/submit-attempt` 成功 |

预计 4–5 个工作日（按我连续推进估算，主要不确定性在 P5 的对照评测）。

## 5. 对照评测设计（支撑"使用增益 25 分 + 创新证据"）

- **模拟案例**：Concrete（回归/相关/异常值）、Iris bezdek（分组比较 + 版本指纹）、Wine（三组多变量比较 + SQL 交叉核对），格式仿照 case.json + task.md + SQLite。
- **扰动集**：注入缺失、重复、哨兵值、列名不一致、单位差异、GBK 编码、空表、缺列、损坏/锁定数据库、只读权限。
- **对照条件**：同一模型、同一输入、同一工具权限，A = 无 Skill，B = 加载 Skill；每格重复 3 次。
- **度量**：评分清单命中率、数字正确率（对金标准）、请求次数、端到端耗时、崩溃/编造次数。
- **诚实声明**：本地评测不是平台成绩；只报告真实跑出来的数字。

## 6. 风险与对策

| 风险 | 对策 |
|---|---|
| 合同字段未知 | 动态读取；未知字段写 null + reason；s8 强制核对 |
| DeepSeek 不按 SKILL.md 走 | SKILL.md 精简、命令可直接复制；关键步骤用脚本强制（比如骨架先写） |
| 评测环境缺某个包 | 启动时自检；statsmodels 缺失则用 scipy 降级，matplotlib 缺失则只出表并标注 |
| 900 秒超时 | 先写部分结果；每阶段设超时；大表抽样剖析并说明 |
| 过拟合 3 个数据集 / 被认为"预制答案" | Skill 只含通用规则；在扰动集和其他数据上验证泛化 |
| 公开仓库泄露敏感信息 | 提交前扫描，不含 token、邮箱、本机路径 |

## 7. 需要你确认的事项

1. **项目位置**：推荐新建 `~/Projects/multistep-data-analysis-skill`（当前会话的临时文件夹删会话即消失）。
2. **GitHub 公开仓库**（+5 分）：你的全局规则默认新仓库私有。推荐开发期私有，提交前经你确认再改为公开。
3. **平台 token**：需要你在 Dashboard → API & Agents 获取 asp_ token 并自己 `export PLAYGROUND_TOKEN=...`，我不经手。
4. **下载公开数据**：本地评测需从 UCI 官网下载 Concrete / Iris / Wine（公开数据，仅用于本地测试，不进提交物）。
5. **Codex 协助**（可选）：按你的规则，新项目首次发给 Codex 需同意；不同意则我独立完成。
