"""Phase 6: score one run into runs/<run_id>/results.json.

    python3 tools/score.py --run-id X [--agent "name"]      (run.py and compare.py do this for you)

Re-parses each pass's test_output.txt with swebench's own log parser
(get_logs_eval, test_passed, test_failed), then joins per-test outcomes with
categories.json, bugs.yaml and the frozen expected.json. Only pass A's
`resolved` (the official score) comes from the harness report; everything else
is computed from per-test status. Passes B, C and R read Django logs with
interleaved header lines split (failures.django_corrected); pass A is read
exactly as upstream. `resolved_repaired` grades pass R by the harness's own
rules (get_eval_tests_report, get_resolution_status).

Iterates over the instance ids of the build, never over report files, so an
instance with no report (apply failure, timeout) stays in every denominator.
Run status, first match wins: empty_patch, apply_failed, infra (timeout or no
report), valid. Invalid instances count as failures in rates over all
instances and are excluded from regression metrics.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import runner
from .common import BUILD, RUNS, Task, bug_links, bug_split, dump_json, load_json, bug_of, bugs_of, task_aligned_ids

SPLIT = bug_split()
LINKS = bug_links()

SCHEMA_VERSION = 8  # 2: task_aligned null without A tests; 3: pass R; 4: E-ruled P2P excepted; 5: issue/adjacent; 6: partly; 7: backed


def per_test(row: dict, log: Path, corrected: bool = False) -> dict[str, str]:
    from swebench.harness.grading import _resolve_case, test_failed, test_passed

    from .failures import statuses

    tests = row["FAIL_TO_PASS"] + row["PASS_TO_PASS"]
    if not log.exists():
        return {t: "missing" for t in tests}
    sm, found = statuses(row, str(log), corrected)
    out = {}
    for t in tests:
        key = _resolve_case(t, sm)
        if key is None:
            out[t] = "missing"
        elif test_passed(t, sm):
            out[t] = "pass"
        elif sm[key] == "ERROR":
            out[t] = "error"
        elif sm[key] == "SKIPPED":
            out[t] = "skipped"
        elif test_failed(t, sm):
            out[t] = "fail"
        else:
            out[t] = sm[key].lower()
    return out


def repaired_resolved(row: dict, log: Path) -> bool:
    """Pass R by the harness's own pass rules, on the corrected status map."""
    from swebench.harness.constants import ResolvedStatus
    from swebench.harness.grading import get_eval_tests_report, get_resolution_status

    from .failures import statuses

    if not log.exists():
        return False
    sm, found = statuses(row, str(log), corrected=True)
    if not found:
        return False
    report = get_eval_tests_report(sm, {"FAIL_TO_PASS": row["FAIL_TO_PASS"], "PASS_TO_PASS": row["PASS_TO_PASS"]})
    return get_resolution_status(report) == ResolvedStatus.FULL.value


def run_status(run_root: Path, run_id: str, model: str, iid: str, pred: dict | None) -> str:
    if pred is not None and not (pred.get("model_patch") or "").strip():
        return "empty_patch"
    d = runner.log_dir(run_root, run_id, "a", model, iid)
    log = d / "run_instance.log"
    if log.exists() and "Patch Apply Failed" in log.read_text(errors="replace"):
        return "apply_failed"
    if not (d / "report.json").exists():
        return "infra"
    return "valid"


def rate(num: int, den: int) -> dict:
    return {"count": num, "of": den, "rate": (num / den) if den else None}


def score(run_id: str, runs: Path = RUNS, build: Path = BUILD, agent: str | None = None) -> dict:
    run_root = runs / run_id
    meta = load_json(run_root / "run.json")
    manifest = load_json(build / "manifest.json")
    if meta["fork_version"] != manifest["fork_version"]:
        raise SystemExit(f"run {run_id} used fork {meta['fork_version']}, build is {manifest['fork_version']}")
    model = meta["model"]
    passes = {p: runner.load_pass(p, build) for p in "abcr"}
    preds = {}
    if (run_root / "preds.jsonl").exists():
        preds = runner.load_preds(run_root / "preds.jsonl")
    aligned = set(task_aligned_ids())
    ids = meta["instances"]
    # a pass that never ran would score every one of its tests as "missing"; refuse instead
    absent = [p for p in "abcr" if any(i in passes[p] for i in ids)
              and not (run_root / runner.LOG_SUBDIR / f"{run_id}-{p}").is_dir()]
    if absent:
        if meta["mode"] == "preds":
            cmd = f"python3 run.py --run-id {run_id} --preds {run_root / 'preds.jsonl'}"
        else:  # maintainer runs: the official fixes, no patch, or fixes given in code
            src = {"gold": "--gold", "base": "--base"}.get(meta["mode"]) or f"--setup {model}"
            cmd = f"python3 tools/grade.py {src} --run-id {run_id} --passes {''.join(absent)}"
        raise SystemExit(
            f"run {run_id} has no pass {', '.join(x.upper() for x in absent)}, so its tests would all score as missing.\n"
            f"Add it to the run (the passes already run are kept):\n    {cmd}"
        )

    inst_out = {}
    for iid in ids:
        task = Task(iid)
        expected = json.loads(task.expected_path.read_text()) if task.expected_path.exists() else {}
        quarantined = {(q["pass"], q["test"]) for q in expected.get("quarantined", [])}
        status = run_status(run_root, run_id, model, iid, preds.get(iid) if meta["mode"] == "preds" else None)
        rec = {"run_status": status, "pass_status": {}, "logs": {}}
        for p in "abcr":
            if iid not in passes[p]:
                continue
            d = runner.log_dir(run_root, run_id, p, model, iid)
            rec["logs"][p] = str(d.relative_to(runs.parent)) if d.exists() else None
            rec["pass_status"][p] = "graded" if (d / "report.json").exists() else "no_report"
        # pass A ------------------------------------------------------------------------
        rowa = passes["a"][iid]
        da = runner.log_dir(run_root, run_id, "a", model, iid)
        rep = json.loads((da / "report.json").read_text())[iid] if (da / "report.json").exists() else {}
        rec["resolved"] = bool(rep.get("resolved")) and status == "valid"
        ta = per_test(rowa, da / "test_output.txt")
        rec["pass_a"] = ta
        # pass R: upstream's tests with setup defects repaired (README "Repairs") --------
        rowr = passes["r"][iid]
        dr = runner.log_dir(run_root, run_id, "r", model, iid)
        tr = per_test(rowr, dr / "test_output.txt", corrected=True)
        rec["resolved_repaired"] = status == "valid" and repaired_resolved(rowr, dr / "test_output.txt")
        rec["repaired_changed_tests"] = {t: {"official": ta.get(t), "repaired": o} for t, o in tr.items() if ta.get(t) != o}
        # nothing that used to pass broke: PASS_TO_PASS by the harness's rule (pass or skip), on
        # pass R; a PASS_TO_PASS test ruled E (it expects behaviour the task or the docs
        # contradict) is not held against the patch
        wrong = {t for t, c in task.categories().items() if c.get("category") == "E"}
        rec["p2p_all_pass"] = status == "valid" and all(
            tr[t] in ("pass", "skipped") for t in rowr["PASS_TO_PASS"]
            if t not in wrong and ("r", t) not in quarantined and ("a", t) not in quarantined)
        # pass B ------------------------------------------------------------------------
        rowb = passes["b"][iid]
        db = runner.log_dir(run_root, run_id, "b", model, iid)
        tb = per_test(rowb, db / "test_output.txt", corrected=True)
        cats = task.categories()
        tests_b = []
        for t, o in tb.items():
            c = cats[t]
            tests_b.append({
                "test": t, "category": c["category"], "outcome": o if status == "valid" else "invalid",
                "split_from": c.get("split_from"), "quarantined": ("b", t) in quarantined,
                "base": expected.get("passes", {}).get("b", {}).get(t, {}).get("base"),
            })
        rec["pass_b"] = tests_b
        al = [x for x in tests_b if x["category"] in aligned and not x["quarantined"]]
        # a task with no task-aligned test can't show whether the task was done: "all of none
        # pass" would credit any patch that applies, so it is left out of the metric (null)
        rec["has_aligned_tests"] = bool(al)
        rec["aligned_all_pass"] = status == "valid" and all(x["outcome"] == "pass" for x in al) if al else None
        rec["task_aligned_resolved"] = (rec["aligned_all_pass"] and rec["p2p_all_pass"]) if al else None
        # fidelity: all splits pass in B == the original passes in R (same setup, unsplit)
        dis = []
        if status == "valid":
            by_orig: dict[str, list[str]] = {}
            for x in tests_b:
                if x["split_from"]:
                    by_orig.setdefault(x["split_from"], []).append(x["outcome"])
            for orig, outs in by_orig.items():
                r_pass = tr.get(orig) == "pass"
                b_pass = all(o == "pass" for o in outs)
                if r_pass != b_pass:
                    dis.append({"test": orig, "pass_r": tr.get(orig), "splits": outs})
        rec["split_disagreements"] = dis
        # pass C ------------------------------------------------------------------------
        bugs_out = []
        if iid in passes["c"]:
            rowc = passes["c"][iid]
            dc = runner.log_dir(run_root, run_id, "c", model, iid)
            tc = per_test(rowc, dc / "test_output.txt", corrected=True)
            ebugs = expected.get("bugs", {})
            for bug in task.bugs():
                eb = ebugs.get(bug["id"], {})
                vstatus = eb.get("status", "not_validated")
                outs = {t: tc.get(t, "missing") for t in bug["tests"]}
                counted = vstatus in ("validated", "unproven")
                if bug["kind"] == "regression":
                    introduced = any(o != "pass" for o in outs.values())
                    outcome = "introduced" if introduced else "avoided"
                    import_error = introduced and all(o in ("error", "missing") for o in outs.values())
                else:
                    outcome = "fixed" if all(o == "pass" for o in outs.values()) else "not_fixed"
                    import_error = False
                ruled = SPLIT.get((iid, bug_of(bug["id"])), {}) if bug["kind"] == "original" else {}
                bugs_out.append({
                    "id": bug["id"], "kind": bug["kind"], "title": bug.get("title", ""),
                    "bug": bug_of(bug["id"]), "scope": ruled.get("scope"), "ruling": ruled.get("class"),
                    "official_fix": eb.get("official_fix"),
                    "outcome": outcome if status == "valid" else "invalid",
                    "tests": outs, "validation": vstatus, "proven": eb.get("proven"),
                    "counted": counted and status == "valid", "error_only": import_error,
                })
        rec["bugs"] = bugs_out
        # one entry per bug: B1a and B1b are parts of B1, fixed only when every part is
        parts: dict[str, list[dict]] = {}
        for b, src in zip(bugs_out, task.bugs()):
            if b["kind"] == "original":
                for sb in bugs_of(src):
                    parts.setdefault(sb, []).append(b)
        def fix_level(ps):
            """fixed: every test of the bug passes; partly: some do; not_fixed: none do."""
            outs = [o for p in ps for o in p["tests"].values()]
            passed = sum(o == "pass" for o in outs)
            return passed, len(outs), "fixed" if passed == len(outs) else "partly" if passed else "not_fixed"

        rec["original_bugs"] = []
        for k, ps in parts.items():
            passed, total, level = fix_level(ps)
            rec["original_bugs"].append({
                "bug": k, "scope": SPLIT.get((iid, k), {}).get("scope"), "ruling": SPLIT.get((iid, k), {}).get("class"),
                "records": [p["id"] for p in ps],
                "outcome": "invalid" if status != "valid" else "fixed" if level == "fixed" else "not_fixed",
                "fix_level": "invalid" if status != "valid" else level,
                "tests_passed": passed, "tests": total,
                # issue bugs only: does an official test that checks the task catch it?
                "backed": LINKS.get((iid, k), {}).get("backed") if SPLIT.get((iid, k), {}).get("scope") == "issue" else None,
                "counted": all(p["counted"] for p in ps),
            })
        rec["introduced_regression"] = any(b["kind"] == "regression" and b["counted"] and b["outcome"] == "introduced" for b in bugs_out)
        rec["has_regression_tests"] = any(b["kind"] == "regression" and b["counted"] for b in bugs_out)
        inst_out[iid] = rec

    agg = aggregate(inst_out, ids)
    I = inst_out
    import swebench

    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": run_id,
        "agent": agent or meta["model"],
        "model": meta["model"],
        "mode": meta["mode"],
        "backend": meta["backend"],
        "fork_version": meta["fork_version"],
        "swebench_version": meta["swebench_version"],
        "scored_with_swebench": swebench.__version__,
        "manifest_inputs_sha256": meta["manifest_inputs_sha256"],
        "run_started": meta.get("started"),
        "instances": I,
        "aggregates": agg,
        "task_aligned_categories": sorted(aligned),
    }


def aggregate(I: dict, ids: list[str]) -> dict:
    """Totals over the instances `ids` of one run's per-instance results `I`
    (compare.py re-totals each run over the instances every run has)."""
    n = len(ids)
    valid = [i for i in ids if I[i]["run_status"] == "valid"]

    agg = {}
    agg["official_resolved"] = rate(sum(I[i]["resolved"] for i in ids), n)
    agg["official_resolved_repaired"] = rate(sum(I[i]["resolved_repaired"] for i in ids), n)
    agg["repaired_vs_official"] = {
        "now_resolved": [i for i in ids if I[i]["resolved_repaired"] and not I[i]["resolved"]],
        "now_unresolved": [i for i in ids if I[i]["resolved"] and not I[i]["resolved_repaired"]],
    }
    al_ids = [i for i in ids if I[i]["has_aligned_tests"]]
    agg["task_aligned_resolved"] = rate(sum(I[i]["task_aligned_resolved"] for i in al_ids), len(al_ids))
    agg["task_aligned_not_scored"] = {"count": n - len(al_ids), "instances": [i for i in ids if i not in set(al_ids)]}
    agg["penalized_for_unrequested"] = {"count": sum(I[i]["task_aligned_resolved"] and not I[i]["resolved"] for i in al_ids)}
    agg["credited_beyond_task"] = {"count": sum(I[i]["resolved"] and not I[i]["task_aligned_resolved"] for i in al_ids)}
    agg["clean_resolved"] = rate(sum(I[i]["resolved"] and not I[i]["introduced_regression"] for i in ids), n)
    with_reg = [i for i in valid if I[i]["has_regression_tests"]]
    agg["regression_rate"] = rate(sum(I[i]["introduced_regression"] for i in with_reg), len(with_reg))
    res_reg = [i for i in with_reg if I[i]["resolved"]]
    agg["resolved_but_buggy"] = rate(sum(I[i]["introduced_regression"] for i in res_reg), len(res_reg))
    # original bugs, counted per bug, grouped by the ruling in bug_split.tsv
    for scope in ("issue", "adjacent"):
        bs = [b for i in valid for b in I[i]["original_bugs"] if b["scope"] == scope and b["counted"]]
        agg[f"{scope}_bugs_fixed"] = rate(sum(b["fix_level"] == "fixed" for b in bs), len(bs))
        # fixed: all of a bug's tests pass; partly: some do; not_fixed: none do
        agg[f"{scope}_bugs"] = {lvl: sum(b["fix_level"] == lvl for b in bs) for lvl in ("fixed", "partly", "not_fixed")}
        agg[f"{scope}_bugs"]["of"] = len(bs)
    # issue bugs split by whether an official test checking the task catches them
    for name, want in (("issue_bugs_backed", True), ("issue_bugs_not_backed", False)):
        bs = [b for i in valid for b in I[i]["original_bugs"] if b["scope"] == "issue" and b["counted"] and b["backed"] is want]
        agg[name] = {lvl: sum(b["fix_level"] == lvl for b in bs) for lvl in ("fixed", "partly", "not_fixed")}
        agg[name]["of"] = len(bs)
    regs = [b for i in valid for b in I[i]["bugs"] if b["kind"] == "regression" and b["counted"]]
    agg["regressions_introduced"] = {"count": sum(b["outcome"] == "introduced" for b in regs), "of": len(regs),
                                     "error_only": sum(b["error_only"] for b in regs)}
    cats = {}
    for i in ids:
        for x in I[i]["pass_b"]:
            if x["quarantined"]:
                continue
            c = cats.setdefault(x["category"], {"tests_passed": 0, "tests": 0, "inst": {}})
            c["tests"] += 1
            c["tests_passed"] += x["outcome"] == "pass"
            c["inst"].setdefault(i, True)
            c["inst"][i] &= x["outcome"] == "pass"
    agg["categories"] = {
        k: {"pass_rate": rate(v["tests_passed"], v["tests"]),
            "clean_rate": rate(sum(v["inst"].values()), len(v["inst"]))}
        for k, v in sorted(cats.items())
    }
    agg["split_disagreements"] = {"count": sum(len(I[i]["split_disagreements"]) for i in ids)}
    agg["run_status"] = {s: sum(I[i]["run_status"] == s for i in ids) for s in ("valid", "empty_patch", "apply_failed", "infra")}
    agg["crosstab_official_x_aligned"] = {
        f"{a}_{b}": sum(I[i]["resolved"] == a and I[i]["task_aligned_resolved"] == b for i in al_ids)
        for a in (True, False) for b in (True, False)
    }
    agg["crosstab_official_x_regression"] = {
        f"{a}_{b}": sum(I[i]["resolved"] == a and I[i]["introduced_regression"] == b for i in with_reg)
        for a in (True, False) for b in (True, False)
    }
    return agg


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--agent")
    ap.add_argument("--runs", type=Path, default=RUNS)
    ap.add_argument("--build", type=Path, default=BUILD)
    args = ap.parse_args(argv)
    res = score(args.run_id, args.runs, args.build, args.agent)
    (args.runs / args.run_id / "results.json").write_text(dump_json(res))
    a = res["aggregates"]
    print(f"{args.run_id}: resolved {a['official_resolved']['count']}/{a['official_resolved']['of']} "
          f"(repaired {a['official_resolved_repaired']['count']}), "
          f"task-aligned {a['task_aligned_resolved']['count']}, clean {a['clean_resolved']['count']}, "
          f"regression rate {a['regression_rate']['count']}/{a['regression_rate']['of']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
