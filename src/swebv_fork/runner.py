"""Grade one set of patches in passes A, B, C and R. run.py calls this.

    --preds preds.jsonl --run-id X [-i <task> ...] [--passes abcr] [-j 4]
    --gold --run-id gold-1     # the official fixes
    --base --run-id base-1     # no patch (skip_patch)

Each pass runs under its own harness run id (X-a, X-b, X-c, X-r); logs land in
runs/X/logs/run_evaluation/X-<p>/<model>/<instance>/ exactly as swebench lays
them out, and runs/X/run.json records every version the result depends on.

Passes B and R whose eval script is byte-identical to pass A's (no split, no
repair in that instance) are not run again: their logs are copied from pass A
and run.json lists them under `b_reused_from_a` / `r_reused_from_a`. Pass C runs
only for instances with extra tests.
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime as dt
import json
import shutil
import sys
from pathlib import Path

from .common import BUILD, RUNS, dump_json, load_json, pins, sha256_file


def _quiet_closed_docker_responses() -> None:
    """Hide one harmless message, printed when Python cleans up the Docker
    client's finished HTTP responses after their connection already closed
    ("Exception ignored in: <urllib3.response.HTTPResponse ...> ... ValueError:
    I/O operation on closed file"). Seen with Python 3.13; nothing is lost.
    Every other ignored exception is still printed."""
    previous = sys.unraisablehook

    def hook(u):
        if (isinstance(u.exc_value, ValueError) and "closed file" in str(u.exc_value)
                and type(u.object).__module__.startswith("urllib3")):
            return
        previous(u)

    sys.unraisablehook = hook


_quiet_closed_docker_responses()

LOG_SUBDIR = Path("logs/run_evaluation")


def load_pass(p: str, build: Path = BUILD) -> dict[str, dict]:
    path = build / f"pass_{p}.jsonl"
    return {r["instance_id"]: r for r in (json.loads(l) for l in path.read_text().splitlines() if l.strip())}


def load_preds(path: Path) -> dict[str, dict]:
    text = path.read_text()
    if path.suffix == ".json":
        data = json.loads(text)
        items = data.values() if isinstance(data, dict) else data
    else:
        items = [json.loads(l) for l in text.splitlines() if l.strip()]
    return {p["instance_id"]: p for p in items}


def log_dir(run_root: Path, run_id: str, p: str, model: str, iid: str) -> Path:
    return run_root / LOG_SUBDIR / f"{run_id}-{p}" / model.replace("/", "__") / iid


def run_pass_local(rows, preds, run_root, run_id, p, workers, timeout, skip_patch):
    try:
        from .backends import local
    except ImportError:
        raise SystemExit("--backend local is only in the full repository (src/swebv_fork/backends/); use docker")

    def one(iid):
        return iid, local.run_instance(
            rows[iid], preds[iid], f"{run_id}-{p}", run_root / LOG_SUBDIR, timeout=timeout, skip_patch=skip_patch
        )

    done = {}
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        for iid, rep in ex.map(one, sorted(rows)):
            done[iid] = rep is not None
            print(f"  [{p}] {iid}: {'graded' if rep else 'no report'}", flush=True)
    return done


PLATFORM = "linux/amd64"  # every SWE-bench image is x86_64 only


def pull_image(client, image: str) -> None:
    """Pull `repo@sha256:...` for linux/amd64, and fail loudly.

    docker-py's images.pull() ignores errors reported in the pull stream and then
    looks the image up, so a failed pull surfaces only as a 404 "No such image".
    On a non-x86_64 host (e.g. Apple Silicon) a pull without a platform fails that
    way, because the image index has no entry for the host's platform.
    """
    import docker

    def failed(msg: str):
        if "toomanyrequests" in msg or "429" in msg:
            raise SystemExit(
                f"docker pull {image} failed: Docker Hub's pull rate limit is used up.\n"
                f"  {msg.strip().splitlines()[-1][:300]}\n"
                "Without a login Docker Hub allows about 100 pulls per 6 hours per IP address; a free\n"
                "account allows more (run `docker login`), a paid one has no limit. Images already\n"
                "pulled are kept, so rerunning later pulls only the rest."
            )
        raise SystemExit(f"docker pull {image} --platform {PLATFORM} failed: {msg}")

    repo, sep, digest = image.partition("@")
    if not sep:
        repo, _, digest = image.rpartition(":")
    print(f"pulling {image} ({PLATFORM})", file=sys.stderr, flush=True)
    try:
        for ev in client.api.pull(repo, tag=digest, platform=PLATFORM, stream=True, decode=True):
            if "error" in ev:
                failed(str(ev["error"]))
    except docker.errors.APIError as e:
        failed(str(e))
    try:
        client.images.get(image)
    except docker.errors.ImageNotFound:
        raise SystemExit(f"docker pull {image} reported success, but the image is not in the local store")


def run_pass_docker(rows, preds, run_root, run_id, p, workers, timeout, skip_patch):
    import os

    import docker
    from swebench.harness.run_evaluation import run_instances

    client = docker.from_env()
    for r in rows.values():
        try:
            client.images.get(r["image"])
        except docker.errors.ImageNotFound:
            pull_image(client, r["image"])
    cwd = os.getcwd()
    os.chdir(run_root)  # the harness writes logs/run_evaluation/ under the cwd
    try:
        run_instances(
            {i: preds[i] for i in rows}, list(rows.values()), workers, f"{run_id}-{p}", timeout, skip_patch=skip_patch
        )
    finally:
        os.chdir(cwd)
    return {i: (log_dir(run_root, run_id, p, preds[i]["model_name_or_path"], i) / "report.json").exists() for i in rows}


def drop_stale(rows: dict, run_root: Path, run_id: str, p: str, model: str) -> None:
    """Delete an instance's saved results if they came from a different eval script.

    The harness reuses an instance's existing report.json instead of running it
    again, so results from before a change to the tests (a rebuilt pass B or C
    script) would otherwise be read as current. Each log dir keeps the eval.sh
    that produced it; unchanged scripts keep their results, so rerunning a
    command redoes only what changed.
    """
    from swebench.harness.utils import make_test_spec

    stale = []
    for i, row in rows.items():
        d = log_dir(run_root, run_id, p, model, i)
        saved = d / "eval.sh"
        if d.exists() and (not saved.exists() or saved.read_text() != make_test_spec(row).eval_script):
            shutil.rmtree(d)
            stale.append(i)
    if stale:
        print(f"pass {p}: {len(stale)} instance(s) had results from an older eval script; rerunning them", flush=True)


def main(argv=None, setup: tuple[str, dict[str, str]] | None = None) -> int:
    """`setup`: (name, {task: patch}) grades a set of fixes given in code (tools/grade.py --setup)."""
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    src = ap.add_mutually_exclusive_group(required=setup is None)
    src.add_argument("--preds", type=Path, help="predictions .jsonl/.json (instance_id, model_name_or_path, model_patch)")
    src.add_argument("--gold", action="store_true", help="the reference patches")
    src.add_argument("--base", action="store_true", help="no patch at all (base code)")
    ap.add_argument("--run-id", required=True)
    ap.add_argument("--backend", choices=["local", "docker"], default="docker")
    ap.add_argument("--passes", default="abcr")
    ap.add_argument("-i", "--instance", action="append", help="limit to these instances")
    ap.add_argument("-j", "--workers", type=int, default=4)
    ap.add_argument("-t", "--timeout", type=int, default=1800)
    ap.add_argument("--build", type=Path, default=BUILD)
    ap.add_argument("--runs", type=Path, default=RUNS)
    args = ap.parse_args(argv)

    manifest = load_json(args.build / "manifest.json")
    run_root = args.runs / args.run_id
    run_root.mkdir(parents=True, exist_ok=True)
    # an existing run: read it before preds.jsonl is rewritten, so passes can be added to it
    old = load_json(run_root / "run.json") if (run_root / "run.json").exists() else None
    old_preds = load_preds(run_root / "preds.jsonl") if (run_root / "preds.jsonl").exists() else {}
    passes = {p: load_pass(p, args.build) for p in "abcr"}
    ids = sorted(passes["a"])
    if args.instance:
        unknown = set(args.instance) - set(ids)
        if unknown:
            ap.error(f"unknown instances: {sorted(unknown)}")
        ids = sorted(args.instance)

    if args.gold:
        model = "gold"
        preds = {i: {"instance_id": i, "model_name_or_path": model, "model_patch": passes["a"][i]["patch"]} for i in ids}
    elif args.base:
        model = "base"
        preds = {i: {"instance_id": i, "model_name_or_path": model, "model_patch": ""} for i in ids}
    elif setup:
        model, fixes = setup
        preds = {i: {"instance_id": i, "model_name_or_path": model, "model_patch": fixes[i]} for i in ids}
    else:
        allp = load_preds(args.preds)
        preds = {i: allp[i] for i in ids if i in allp}
        missing = sorted(set(ids) - set(preds))
        models = {p["model_name_or_path"] for p in preds.values()}
        model = models.pop() if len(models) == 1 else ap.error(f"one model per run, got {models}")
        for i in missing:  # absent predictions are empty patches; the scorer marks them
            preds[i] = {"instance_id": i, "model_name_or_path": model, "model_patch": ""}

    meta = {
        "run_id": args.run_id,
        "model": model,
        "mode": "gold" if args.gold else "base" if args.base else "setup" if setup else "preds",
        "backend": args.backend,
        "fork_version": manifest["fork_version"],
        "swebench_version": manifest["swebench_version"],
        "manifest_inputs_sha256": manifest["inputs_sha256"],
        "build_complete": manifest["complete"],
        "pins": pins(),
        "preds_sha256": sha256_file(args.preds) if args.preds else None,
        "instances": ids,
        "started": dt.datetime.now(dt.timezone.utc).isoformat(),
        "passes": {},
        "b_reused_from_a": [],
    }
    if old:  # adding tasks or passes to an existing run: keep what already ran
        if old["model"] != model or old["mode"] != meta["mode"]:
            ap.error(f"run {args.run_id} already exists with other patches ({old['mode']}, {old['model']}); use a new --run-id")
        if old["fork_version"] != meta["fork_version"]:
            ap.error(f"run {args.run_id} was made under fork {old['fork_version']}; use a new --run-id")
        # a task whose patch changed (e.g. the agent retried it) is graded again, in every pass
        changed = [i for i in ids if i in old_preds and old_preds[i]["model_patch"] != preds[i]["model_patch"]]
        for i in changed:
            for p in "abcr":
                shutil.rmtree(log_dir(run_root, args.run_id, p, model, i), ignore_errors=True)
        if changed:
            print(f"{len(changed)} task(s) have a new patch; grading them again: {', '.join(changed)}", flush=True)
        meta["started"] = old["started"]
        meta["instances"] = sorted(set(old["instances"]) | set(ids))
        meta["passes"] = old.get("passes", {})
        meta["b_reused_from_a"] = old.get("b_reused_from_a", [])
    if not (args.gold or args.base):  # this call's patches, plus the run's earlier tasks
        keep = {i: q for i, q in old_preds.items() if i not in preds} if old else {}
        allp = {**keep, **preds}
        (run_root / "preds.jsonl").write_text("".join(json.dumps(allp[i]) + "\n" for i in sorted(allp)))
    import swebench

    if swebench.__version__ != manifest["swebench_version"]:
        print(f"swebench {swebench.__version__} != pinned {manifest['swebench_version']}", file=sys.stderr)
        return 1
    runner = run_pass_local if args.backend == "local" else run_pass_docker
    for p in args.passes:
        rows = {i: passes[p][i] for i in ids if i in passes[p]}
        drop_stale(rows, run_root, args.run_id, p, model)
        if p in "br":  # pass A's logs (this call or an earlier one) stand in where the scripts are identical
            same = [i for i in rows if rows[i]["eval_script"] == passes["a"][i]["eval_script"]
                    and log_dir(run_root, args.run_id, "a", model, i).exists()]
            for i in same:
                dst = log_dir(run_root, args.run_id, p, model, i)
                if not dst.exists():
                    shutil.copytree(log_dir(run_root, args.run_id, "a", model, i), dst)
            key = f"{p}_reused_from_a"
            meta[key] = sorted(set(meta.get(key, [])) | set(same))
            rows = {i: r for i, r in rows.items() if i not in same}
        print(f"pass {p}: {len(rows)} instance(s)", flush=True)
        if rows:
            done = runner(rows, preds, run_root, args.run_id, p, args.workers, args.timeout, args.base)
            meta["passes"][p] = {**meta["passes"].get(p, {}), **done}
        (run_root / "run.json").write_text(dump_json(meta))
    meta["finished"] = dt.datetime.now(dt.timezone.utc).isoformat()
    (run_root / "run.json").write_text(dump_json(meta))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
