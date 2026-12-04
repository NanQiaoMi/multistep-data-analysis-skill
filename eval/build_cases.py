"""Build local mock cases that imitate the platform format (case.json + task.md
+ data files + SQLite). These are NOT the official cases (those are only
visible at evaluation time); they are used to test the skill end-to-end,
plus perturbed variants for failure handling.

Usage: python eval/build_cases.py   (expects eval/data/raw/* from UCI)"""
import json
import os
import shutil
import sqlite3

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
RAW = os.path.join(HERE, "data", "raw")
OUT = os.path.join(HERE, "cases")

CONTRACT = {
    "case_id": "case identifier",
    "status": "complete | partial | failed",
    "main_result": "headline findings with key numbers",
    "cleaned_table": "path to cleaned table",
    "cleaning_rules": "ordered rules with row counts",
    "statistical_results": "tests, methods, assumption checks",
    "figures": "figure files with captions",
    "code": "scripts / commands to reproduce",
    "quality_checks": "checks performed and outcome",
    "anomalies": "missing, outliers, duplicates, failed queries",
    "uncertainty": "limitations and uncertainty",
    "sources": "input files and evidence locations",
}

IRIS_COLS = ["sepal_length_cm", "sepal_width_cm", "petal_length_cm", "petal_width_cm", "species"]
WINE_COLS = ["class", "alcohol", "malic_acid", "ash", "alcalinity_of_ash", "magnesium", "total_phenols",
             "flavanoids", "nonflavanoid_phenols", "proanthocyanins", "color_intensity", "hue",
             "od280_od315", "proline"]


def case(cid, task, files, contract=CONTRACT, extra=None):
    d = os.path.join(OUT, cid, "input")
    if os.path.isdir(os.path.join(OUT, cid)):
        shutil.rmtree(os.path.join(OUT, cid))
    os.makedirs(d)
    for name, content in files.items():
        p = os.path.join(d, name)
        if callable(content):
            content(p)
        elif isinstance(content, bytes):
            open(p, "wb").write(content)
        else:
            open(p, "w", encoding="utf-8").write(content)
    cj = {"case_id": cid, "task": "see task.md", "materials": sorted(files)}
    if contract is not None:
        cj["output_contract"] = contract
    if extra:
        cj.update(extra)
    json.dump(cj, open(os.path.join(d, "case.json"), "w"), ensure_ascii=False, indent=2)
    if task is not None:
        open(os.path.join(d, "task.md"), "w", encoding="utf-8").write(task)


def to_db(df, table):
    def w(p):
        con = sqlite3.connect(p)
        df.to_sql(table, con, index=False)
        con.close()
    return w


def main():
    os.makedirs(OUT, exist_ok=True)
    conc = pd.read_excel(os.path.join(RAW, "Concrete_Data.xls"))
    conc_snake = conc.copy()
    conc_snake.columns = ["cement", "blast_furnace_slag", "fly_ash", "water", "superplasticizer",
                          "coarse_aggregate", "fine_aggregate", "age_day", "compressive_strength_mpa"]
    dict_rows = [{"name": c, "unit": "kg/m3" if i < 7 else ("day" if i == 7 else "MPa"), "min": 0,
                  "description": c} for i, c in enumerate(conc.columns)]
    readme = open(os.path.join(RAW, "Concrete_Readme.txt"), encoding="latin-1").read()

    case("concrete", (
        "# 任务\n混凝土配比实验数据（UCI Concrete Compressive Strength，1030 条）。\n"
        "1. 核对字段与数据字典，检查缺失值、重复记录和异常值，写明处理规则；\n"
        "2. 描述各成分与龄期的分布；分析各变量与抗压强度的关系（相关 + 多元线性回归），检查回归前提；\n"
        "3. 用 SQLite 库核对关键汇总数字；\n4. 给出图表和一份可放进组会的报告。\n"),
        {"concrete.csv": lambda p: conc.to_csv(p, index=False),
         "concrete.db": to_db(conc_snake, "concrete"),
         "data_dictionary.csv": lambda p: pd.DataFrame(dict_rows).to_csv(p, index=False),
         "Concrete_Readme.txt": readme})

    case("iris", (
        "# 任务\n鸢尾花测量数据，使用 Bezdek 修订版（bezdekIris.data，150 条，无表头，字段见 iris.names）。\n"
        "比较三个品种在四个测量指标上是否存在差异：先检查数据质量，再根据前提选择检验方法并做多重比较校正，"
        "出图并写报告。SQLite 库 iris.db 中有同一份数据，请用 SQL 计算每个品种的样本数和花瓣长度均值并与表格结果核对。\n"),
        {"bezdekIris.data": open(os.path.join(RAW, "bezdekIris.data")).read(),
         "iris.names": open(os.path.join(RAW, "iris.names")).read(),
         "iris.db": to_db(pd.read_csv(os.path.join(RAW, "bezdekIris.data"), header=None, names=IRIS_COLS), "iris")})

    wine = pd.read_csv(os.path.join(RAW, "wine.data"), header=None, names=WINE_COLS)
    case("wine", (
        "# 任务\n意大利同一产区三个品种葡萄酒的 13 项化学成分（UCI Wine，178 条，wine.data 无表头，第一列为品种 1/2/3，"
        "字段说明见 wine.names）。\n比较三个品种在各成分上的差异（注意检验前提与多重比较），找出区分度最强的成分；"
        "用 wine.db 做 SQL 查询：每个品种的样本数与平均酒精度；出图并写报告。\n"),
        {"wine.data": open(os.path.join(RAW, "wine.data")).read(),
         "wine.names": open(os.path.join(RAW, "wine.names")).read(),
         "wine.db": to_db(wine, "wine")})

    # ---- perturbations -------------------------------------------------
    dirty = conc_snake.copy().astype(object)
    dirty.columns = ["水泥", "矿渣", "粉煤灰", "水", "减水剂", "粗骨料", "细骨料", "龄期(天)", "抗压强度(MPa)"]
    dirty.iloc[3, 0] = "?"
    dirty.iloc[10, 3] = ""
    dirty.iloc[20, 4] = "abc"
    dirty.iloc[30, 3] = -50
    dirty = pd.concat([dirty, dirty.iloc[[5, 6, 7]]], ignore_index=True)
    case("concrete_dirty", "# 任务\n混凝土数据（中文表头，GBK 编码），检查并清洗后分析强度与各成分关系。\n",
         {"混凝土.csv": lambda p: dirty.to_csv(p, index=False, encoding="gb18030"),
          "data_dictionary.csv": lambda p: pd.DataFrame(
              [{"字段": c, "最小值": 0} for c in dirty.columns]).to_csv(p, index=False)})

    case("empty_table", "# 任务\n分析表格。\n", {"data.csv": "a,b,c\n"})

    case("corrupt_db", "# 任务\n用数据库查询每个品种的样本数。\n",
         {"bezdekIris.data": open(os.path.join(RAW, "bezdekIris.data")).read(),
          "broken.db": b"this is not a sqlite file" * 10},
         extra={"sql_hint": "SELECT species, COUNT(*) FROM iris GROUP BY species"})

    case("no_contract", None, {"wine.data": open(os.path.join(RAW, "wine.data")).read()}, contract=None)

    case("iris_variants", "# 任务\n两份鸢尾花数据（UCI 原版与 Bezdek 修订版），核对差异后用修订版分析品种差异。\n",
         {"bezdekIris.data": open(os.path.join(RAW, "bezdekIris.data")).read(),
          "iris.data": open(os.path.join(RAW, "iris.data")).read(),
          "iris.names": open(os.path.join(RAW, "iris.names")).read()})
    case("bad_plan", "# 任务\n按品种（cultivar 列）比较各成分。\n",
         {"wine.data": open(os.path.join(RAW, "wine.data")).read()})

    rng = __import__("numpy").random.RandomState(1)
    const = pd.DataFrame({"group": ["A"] * 20 + ["B"] * 20, "constant": [5.0] * 40,
                          "value": rng.normal(10, 2, 40).round(3)})
    case("constant_unreadable", "# 任务\n比较 A、B 两组 value 和 constant 的差异。\n",
         {"measurements.csv": lambda p: const.to_csv(p, index=False), "secret.csv": "x,y\n1,2\n"})
    os.chmod(os.path.join(OUT, "constant_unreadable", "input", "secret.csv"), 0)
    print("cases:", sorted(os.listdir(OUT)))


if __name__ == "__main__":
    main()
