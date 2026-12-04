"""Run the skill pipeline on every mock case, simulating the few decisions an
agent makes after reading task.md (the `set` commands below), and print a
compact table. Usage: python eval/run_cases.py [case ...]"""
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PIPE = os.path.join(ROOT, "submission", "scripts", "run_pipeline.py")
PY = sys.executable

# what an agent would set after reading task.md + the dictionary / .names file
AGENT_SETS = {
    "iris": ["group_col=class"],
    "iris_variants": ["primary_table=bezdekiris", "group_col=species",
                      'tables.bezdekiris.columns=["sepal length cm","sepal width cm","petal length cm","petal width cm","species"]',
                      'tables.iris.columns=["sepal length cm","sepal width cm","petal length cm","petal width cm","species"]'],
    "wine": ['tables.wine.columns=["class","Alcohol","Malic acid","Ash","Alcalinity of ash","Magnesium","Total phenols",'
             '"Flavanoids","Nonflavanoid phenols","Proanthocyanins","Color intensity","Hue","OD280/OD315 of diluted wines","Proline"]',
             "group_col=class",
             'sql_queries=[{"name":"n_and_mean_alcohol_by_class","sql":"SELECT class, COUNT(*) AS n, AVG(alcohol) AS mean_alcohol FROM wine GROUP BY class"}]'],
    "corrupt_db": ['sql_queries=[{"name":"count_by_species","sql":"SELECT species, COUNT(*) FROM iris GROUP BY species"}]'],
    "concrete": ["target_col=concrete_compressive_strength"],
    "bad_plan": ["group_col=cultivar", "target_col=not_a_column"],
    "constant_unreadable": ["group_col=group"],
}
AGENT_SETS["iris"].append('sql_queries=[{"name":"n_and_mean_petal_length","sql":"SELECT species, COUNT(*) AS n, AVG(petal_length_cm) AS mean_petal_length FROM iris GROUP BY species"}]')


def sh(args):
    p = subprocess.run([PY, PIPE] + args, capture_output=True, text=True)
    out = p.stdout.strip().splitlines()
    try:
        return json.loads(out[-1]) if out else {}, p.returncode, p.stderr
    except ValueError:
        return {"raw": p.stdout[-500:]}, p.returncode, p.stderr


def run_case(cid):
    inp = os.path.join(HERE, "cases", cid, "input")
    base = os.path.join(HERE, "runs", cid)
    if os.path.isdir(base):
        shutil.rmtree(base)
    d = ["--input-dir", inp, "--work-dir", os.path.join(base, "work"), "--output-dir", os.path.join(base, "output")]
    t0 = time.time()
    calls = 0
    r, rc, err = sh(["intake"] + d)
    calls += 1
    sets = AGENT_SETS.get(cid, [])
    if sets:
        r, rc, err = sh(["set"] + sets + d)
        calls += 1
    r, rc, err = sh(["run"] + d)
    calls += 1
    if rc not in (0, 1):
        print(err[-2000:])
    res = json.load(open(os.path.join(base, "output", "result.json"))) if os.path.exists(os.path.join(base, "output", "result.json")) else {}
    return {"case": cid, "status": r.get("status"), "rc": rc, "seconds": round(time.time() - t0, 1), "cli_calls": calls,
            "failed_stages": {k: v for k, v in (r.get("stages") or {}).items() if v != "ok"},
            "qc_failed": r.get("qc_failed"), "unfilled": r.get("unfilled_contract_fields"),
            "result_fields": len(res), "headline": r.get("headline")}


if __name__ == "__main__":
    cases = sys.argv[1:] or sorted(os.listdir(os.path.join(HERE, "cases")))
    rows = [run_case(c) for c in cases]
    for r in rows:
        print(json.dumps(r, ensure_ascii=False))
    json.dump(rows, open(os.path.join(HERE, "runs", "summary.json"), "w"), ensure_ascii=False, indent=2)
