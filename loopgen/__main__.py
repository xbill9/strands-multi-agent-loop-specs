"""loopgen: build the course-creator loop on Strands Agents from the YAML specs.

python3 -m loopgen sync       copy specs/ from multi-agent-loop-agents-cli, pinned to its commit
python3 -m loopgen plan       what generate and apply would change
python3 -m loopgen generate   specs -> build/
python3 -m loopgen check      exit 1 if specs/ was edited here or build/ is stale
python3 -m loopgen up         run every agent locally (python3, or --docker)
python3 -m loopgen ask "..."  one prompt through the orchestrator, local or deployed
python3 -m loopgen eval       the specs' eval cases against each leaf, local or deployed
python3 -m loopgen apply      generate, then deploy what changed to Cloud Run
python3 -m loopgen destroy    delete the Cloud Run services in state/
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import yaml

from loopgen import render

ROOT = Path(__file__).resolve().parent.parent
SPECS = ROOT / "specs"
LOCK = ROOT / "specs.lock.json"
BUILD = ROOT / "build"
TEMPLATE = ROOT / "loopgen" / "template"
WORK = ROOT / ".loopgen"
STAGING = WORK / "staging"
STATE = ROOT / "state" / "deployed.json"
CARD = "/a2a/app/.well-known/agent-card.json"
IGNORED = {"__pycache__", ".ruff_cache"}


# --------------------------------------------------------------------------- specs


def load_specs() -> dict:
    """specs/loop.yaml with the leaf specs in it and strands.yaml on top."""
    loop = yaml.safe_load((SPECS / "loop.yaml").read_text())
    over = yaml.safe_load((ROOT / "strands.yaml").read_text())
    loop.update({k: over[k] for k in ("service_prefix", "local_ports")})
    leaves = {}
    for rel in loop["agents"]:
        spec = yaml.safe_load((ROOT / rel).read_text())
        spec.setdefault("model", loop["model"])
        leaves[spec["name"]] = spec
    loop["leaves"] = leaves
    loop["source"] = over["source"]
    return loop


def names(loop: dict) -> list[str]:
    return [*loop["leaves"], loop["orchestrator"]["name"]]


def project_dir(name: str) -> str:
    return name.replace("_", "-")


def service_name(loop: dict, name: str) -> str:
    return loop["service_prefix"] + project_dir(name)


def files_in(d: Path) -> dict[str, Path]:
    if not d.exists():
        return {}
    found = (p for p in sorted(d.rglob("*")) if p.is_file())
    return {r.as_posix(): d / r for r in (p.relative_to(d) for p in found) if not IGNORED & set(r.parts)}


def spec_hashes() -> dict[str, str]:
    return {rel: hashlib.sha256(p.read_bytes()).hexdigest() for rel, p in files_in(SPECS).items()}


def cmd_sync(args) -> int:
    """Copy specs/ at the source repo's HEAD commit and record the commit and file hashes."""
    source = yaml.safe_load((ROOT / "strands.yaml").read_text())["source"]
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(tmp) / "repo"
        subprocess.run(["git", "clone", "-q", "--depth", "1", args.source or source, str(repo)], check=True)
        commit = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
        if SPECS.exists():
            shutil.rmtree(SPECS)
        shutil.copytree(repo / "specs", SPECS)
    LOCK.write_text(json.dumps({"source": source, "commit": commit, "sha256": spec_hashes()}, indent=2) + "\n")
    print(f"specs/ is {source} at {commit[:12]}")
    return 0


# --------------------------------------------------------------------------- generate


def generate_into(loop: dict, out: Path) -> None:
    if out.exists():
        shutil.rmtree(out)
    orch = loop["orchestrator"]["name"]
    for name in names(loop):
        d = out / project_dir(name)
        (d / "app").mkdir(parents=True)
        (d / "app/__init__.py").write_text("")
        for f in ("Dockerfile", "requirements.txt"):
            shutil.copyfile(TEMPLATE / f, d / f)
        if name == orch:
            src = render.orchestrator_agent(loop["orchestrator"], loop["leaves"], loop["local_ports"])
            runtime, main = "pipeline.py", "orchestrator_main.py"
        else:
            src = render.leaf_agent(loop["leaves"][name])
            runtime, main = "leaf.py", "leaf_main.py"
        (d / "app/agent.py").write_text(src)
        shutil.copyfile(TEMPLATE / runtime, d / "app" / runtime)
        shutil.copyfile(TEMPLATE / main, d / "app/main.py")


def changed_files(new: Path, old: Path) -> list[str]:
    a, b = files_in(new), files_in(old)
    out = [f"+{f}" for f in a if f not in b] + [f"-{f}" for f in b if f not in a]
    return out + [f"~{f}" for f in a if f in b and a[f].read_bytes() != b[f].read_bytes()]


def cmd_generate(args) -> int:
    loop = load_specs()
    generate_into(loop, STAGING)
    if BUILD.exists():
        shutil.rmtree(BUILD)
    shutil.move(STAGING, BUILD)
    print(f"generated {', '.join(project_dir(n) for n in names(loop))} in build/")
    return 0


def cmd_check(args) -> int:
    ok = True
    if spec_hashes() != json.loads(LOCK.read_text())["sha256"]:
        print("specs/ differs from specs.lock.json: edit the source repo, then `make sync`")
        ok = False
    loop = load_specs()
    generate_into(loop, STAGING)
    if drift := changed_files(STAGING, BUILD):
        print("build/ is stale, run `make generate`: " + ", ".join(drift))
        ok = False
    if ok:
        print("specs/ matches its lock, build/ matches specs/")
    return 0 if ok else 1


# --------------------------------------------------------------------------- plan and apply


def load_state() -> dict:
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def save_state(state: dict) -> None:
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n")


def model_env(loop: dict) -> dict[str, str]:
    return {"GOOGLE_CLOUD_PROJECT": loop["project"], "GOOGLE_CLOUD_LOCATION": "global"}


def cloud_env(loop: dict, name: str, state: dict) -> dict[str, str]:
    """The orchestrator's env: its leaves' cards. A leaf's: the model project (APP_URL is added at deploy)."""
    if name != loop["orchestrator"]["name"]:
        return model_env(loop)
    return {f"{n.upper()}_AGENT_CARD_URL": state[n]["url"] + CARD for n in loop["leaves"] if n in state}


def desired_hash(loop: dict, name: str, pdir: Path, state: dict) -> str:
    h = hashlib.sha256()
    for rel, p in files_in(pdir).items():
        h.update(rel.encode() + b"\0" + p.read_bytes() + b"\0")
    where = [loop["project"], loop["region"], service_name(loop, name)]
    h.update(json.dumps([where, loop.get("deploy") or {}, cloud_env(loop, name, state)], sort_keys=True).encode())
    return h.hexdigest()[:16]


def cmd_plan(args) -> int:
    loop, state = load_specs(), load_state()
    generate_into(loop, STAGING)
    print(f"loop {loop['name']} (Strands) -> project {loop['project']}, {loop['region']}\n")
    counts = {"+": 0, "~": 0, "=": 0}
    for name in names(loop):
        new, old = STAGING / project_dir(name), BUILD / project_dir(name)
        diff, have = changed_files(new, old), state.get(name)
        mark = "+" if not have else "=" if have["hash"] == desired_hash(loop, name, new, state) else "~"
        counts[mark] += 1
        print(f"  {mark} {service_name(loop, name):30} { {'+': 'create', '~': 'update', '=': 'no change'}[mark] }")
        if have and have.get("deploy") != (loop.get("deploy") or {}):
            print(f"      deploy settings: {have.get('deploy')} -> {loop.get('deploy') or {}}")
        for d in diff:
            print(f"      {d}")
            if args.diff and d[0] == "~":
                f = d[1:]
                a, b = (old / f).read_text().splitlines(True), (new / f).read_text().splitlines(True)
                sys.stdout.writelines(difflib.unified_diff(a, b, f"build/{f}", f"specs/{f}"))
    gone = [n for n in state if n not in names(loop)]
    for n in gone:
        print(f"  - {state[n]['service']:30} no longer in specs; `make destroy` deletes it")
    print(f"\nPlan: {counts['+']} to add, {counts['~']} to change, {len(gone)} to destroy.")
    return 0


def gcloud(*args: str, **kw) -> str:
    res = subprocess.run(["gcloud", *args, "--quiet"], text=True, capture_output=True, check=False, **kw)
    if res.returncode:
        raise SystemExit(f"gcloud {' '.join(args[:4])} failed:\n{res.stderr[-3000:]}")
    return res.stdout.strip()


def cmd_apply(args) -> int:
    loop, state = load_specs(), load_state()
    cmd_generate(args)
    where = ["--project", loop["project"], "--region", loop["region"]]
    number = gcloud("projects", "describe", loop["project"], "--format=value(projectNumber)")
    flags = [x for k, v in (loop.get("deploy") or {}).items() for x in ("--" + k.replace("_", "-"), str(v))]
    orch = loop["orchestrator"]["name"]
    for name in names(loop):  # leaves first: the orchestrator needs their URLs
        svc, want = service_name(loop, name), desired_hash(loop, name, BUILD / project_dir(name), state)
        if state.get(name, {}).get("hash") == want and not args.force:
            print(f"= {svc} up to date")
            continue
        print(f"~ deploying {svc}", flush=True)
        # Cloud Run's URL for a service is known before it exists; the agent card has to carry it.
        url = f"https://{svc}-{number}.{loop['region']}.run.app"
        env = {**cloud_env(loop, name, state), "APP_URL": url}
        t0 = time.time()
        gcloud("run", "deploy", svc, "--source", str(BUILD / project_dir(name)), *where, *flags,
               "--no-allow-unauthenticated", "--set-env-vars", ",".join(f"{k}={v}" for k, v in env.items()))  # fmt: skip
        state[name] = {
            "service": svc,
            "url": url,
            "hash": want,
            "deploy": loop.get("deploy") or {},
            "deployed_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "seconds": round(time.time() - t0),
        }
        save_state(state)
        print(f"  {url}  ({state[name]['seconds']} s)")
    sa = gcloud("run", "services", "describe", service_name(loop, orch), *where,
                "--format=value(spec.template.spec.serviceAccountName)")  # fmt: skip
    member = f"serviceAccount:{sa or number + '-compute@developer.gserviceaccount.com'}"
    for leaf in loop["leaves"]:
        gcloud("run", "services", "add-iam-policy-binding", service_name(loop, leaf), *where,
               "--member", member, "--role", "roles/run.invoker")  # fmt: skip
    print(f"granted roles/run.invoker on the {len(loop['leaves'])} leaf services to the orchestrator's account")
    return 0


def cmd_destroy(args) -> int:
    loop, state = load_specs(), load_state()
    for name, s in list(state.items()):
        gcloud("run", "services", "delete", s["service"], "--project", loop["project"], "--region", loop["region"])
        print(f"- {s['service']}")
        state.pop(name)
        save_state(state)
    return 0


# --------------------------------------------------------------------------- local


def cmd_up(args) -> int:
    """Run every generated agent on 127.0.0.1; Ctrl+C stops them."""
    loop = load_specs()
    logs = WORK / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    adc = Path(
        os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") or Path.home() / ".config/gcloud/application_default_credentials.json"
    )
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    if args.docker:
        for name in names(loop):
            tag = f"loopgen-{service_name(loop, name)}"
            print(f"building {tag}", flush=True)
            subprocess.run(["docker", "build", "-q", "-t", tag, str(BUILD / project_dir(name))], check=True)
    procs = []
    try:
        for name in names(loop):
            port = str(loop["local_ports"][name])
            env = {**model_env(loop), "APP_URL": f"http://127.0.0.1:{port}", "HOST": "127.0.0.1", "PORT": port}
            if args.docker:
                tag = f"loopgen-{service_name(loop, name)}"
                cmd = ["docker", "run", "--rm", "--init", "--name", tag, "--network", "host", "--user", str(os.getuid()),
                       "-v", f"{adc}:/adc.json:ro", "-e", "GOOGLE_APPLICATION_CREDENTIALS=/adc.json",
                       *[x for k, v in env.items() for x in ("-e", f"{k}={v}")], tag]  # fmt: skip
            else:
                cmd = [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", port]
            with open(logs / f"{name}.log", "w") as log:
                procs.append(subprocess.Popen(cmd, cwd=BUILD / project_dir(name), env={**os.environ, **env},
                                              stdout=log, stderr=subprocess.STDOUT))  # fmt: skip
            print(f"{name:16} http://127.0.0.1:{port}  log .loopgen/logs/{name}.log", flush=True)
        while all(p.poll() is None for p in procs):
            time.sleep(1)
        print("an agent exited; see .loopgen/logs", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            p.wait()


# --------------------------------------------------------------------------- ask and eval


def endpoint(loop: dict, name: str, target: str) -> tuple[str, dict[str, str]]:
    headers = {"Content-Type": "application/json"}
    if target == "local":
        return f"http://127.0.0.1:{loop['local_ports'][name]}", headers
    state = load_state()
    if name not in state:
        raise SystemExit(f"{name} is not deployed: run `make apply`")
    headers["Authorization"] = "Bearer " + gcloud("auth", "print-identity-token")
    return state[name]["url"], headers


def post(url: str, headers: dict, body: dict):
    return urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode(), headers), timeout=900)


def cmd_ask(args) -> int:
    """One prompt through the orchestrator; print each turn as it finishes, then the course."""
    loop = load_specs()
    base, headers = endpoint(loop, loop["orchestrator"]["name"], args.target)
    events = []
    with post(base + "/run", headers, {"prompt": args.prompt}) as r:
        for line in r:
            ev = json.loads(line)
            events.append(ev)
            if ev["type"] == "turn":
                text = ev["text"][: args.width].replace("\n", " ")
                print(f"[{ev['agent']} round {ev['round']}, {ev['seconds']} s] {text}", flush=True)
    last = events[-1] if events else {"type": "error", "error": "no reply"}
    if args.save:
        Path(args.save).parent.mkdir(parents=True, exist_ok=True)
        doc = {"target": args.target, "prompt": args.prompt, "events": events}
        Path(args.save).write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
    if last["type"] != "result":
        print(f"FAILED: {last.get('error', last)}")
        return 1
    if args.full:
        print("\n" + last["text"])
    print(f"\n{last['seconds']} s, loops {last['loops']}, last reply from {last['agent']}: {len(last['text'])} chars")
    return 0


def content_text(content: dict | None) -> str:
    return "".join(p.get("text") or "" for p in (content or {}).get("parts", []))


def load_metrics(spec: dict) -> list[tuple[str, float, object]]:
    """The spec's code metrics, called with the instance shape agents-cli gives them."""
    out = []
    for m in spec["evals"].get("metrics", []):
        ns: dict = {}
        exec(m["code"], ns)
        out.append((m["name"], m.get("threshold", 1.0), ns["evaluate"]))
    return out


def grade(spec: dict, case: dict, reply: dict) -> dict[str, dict]:
    turn = case["conversation"][0]
    instance = {
        "prompt": turn["user_content"],
        "reference": turn.get("final_response"),
        "response": {"role": "model", "parts": [{"text": reply["text"]}]},
    }
    scores = {}
    for name, threshold, fn in load_metrics(spec):
        res = fn(instance)
        scores[name] = {**res, "passed": res["score"] >= threshold}
    if "searched" in spec["evals"].get("bundle_checks", []):
        n = len(reply["searches"])
        scores["searched"] = {"score": float(n > 0), "explanation": f"{n} queries", "passed": n > 0}
    return scores


def cmd_eval(args) -> int:
    loop = load_specs()
    out = ROOT / "results" / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{args.target}"
    summary: dict = {"target": args.target, "trials_per_case": args.trials, "agents": {}}
    failed = False
    for name, spec in loop["leaves"].items():
        if "evals" not in spec or (args.agent and name not in args.agent):
            continue
        base, headers = endpoint(loop, name, args.target)
        cases = json.loads((ROOT / spec["evals"]["dataset"]).read_text())["eval_cases"]
        if long := [c["eval_id"] for c in cases if len(c["conversation"]) != 1]:
            raise SystemExit(f"{name}: multi-turn eval cases are not supported: {long}")

        def trial(job, spec=spec, base=base, headers=headers):
            case, n = job
            row = {"eval_id": case["eval_id"], "trial": n}
            try:
                with post(base + "/run", headers, {"prompt": content_text(case["conversation"][0]["user_content"])}) as r:
                    reply = json.load(r)
                return {**row, "reply": reply, "scores": grade(spec, case, reply)}
            except (OSError, ValueError) as e:
                return {**row, "error": f"{type(e).__name__}: {e}"}

        with ThreadPoolExecutor(args.concurrency) as pool:
            rows = list(pool.map(trial, [(c, n) for c in cases for n in range(args.trials)]))
        out.mkdir(parents=True, exist_ok=True)
        (out / f"{name}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        good = [r for r in rows if "error" not in r]
        entry = {
            "trials": len(rows),
            "passed": sum(all(s["passed"] for s in r["scores"].values()) for r in good),
            "errors": len(rows) - len(good),
            "metrics": {
                m: {"passed": sum(r["scores"][m]["passed"] for r in good), "of": len(good)}
                for m in (good[0]["scores"] if good else {})
            },
            "search_queries": sum(len(r["reply"]["searches"]) for r in good),
        }
        summary["agents"][name] = entry
        failed |= entry["passed"] < entry["trials"]
        print(f"{name}: {entry['passed']} of {entry['trials']} trials passed, {entry['errors']} errors", flush=True)
        for m, v in entry["metrics"].items():
            print(f"  {m}: {v['passed']} of {v['of']}")
        for r in rows:
            bad = r.get("error") or {m: s["explanation"] for m, s in r["scores"].items() if not s["passed"]}
            if bad:
                print(f"  FAILED {r['eval_id']} trial {r['trial']}: {bad}")
    if not summary["agents"]:
        raise SystemExit("no agent with evals matched")
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(f"results in {out.relative_to(ROOT)}")
    return 1 if failed else 0


def main() -> int:
    ap = argparse.ArgumentParser(prog="loopgen", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("sync")
    p.add_argument("--from", dest="source", help="clone from here instead (a URL or a local checkout)")
    p = sub.add_parser("plan")
    p.add_argument("--diff", action="store_true", help="print a unified diff of changed files")
    sub.add_parser("generate")
    sub.add_parser("check")
    p = sub.add_parser("up")
    p.add_argument("--docker", action="store_true", help="build and run the images the deploy uses")
    p = sub.add_parser("ask")
    p.add_argument("prompt")
    p.add_argument("--target", choices=["local", "cloud"], default="local")
    p.add_argument("--width", type=int, default=140)
    p.add_argument("--full", action="store_true", help="print the whole course")
    p.add_argument("--save", help="write the events to this JSON file")
    p = sub.add_parser("eval")
    p.add_argument("--target", choices=["local", "cloud"], default="local")
    p.add_argument("--trials", type=int, default=1)
    p.add_argument("--concurrency", type=int, default=8)
    p.add_argument("--agent", action="append", help="only this agent (repeatable)")
    p = sub.add_parser("apply")
    p.add_argument("--force", action="store_true", help="deploy every service even if unchanged")
    sub.add_parser("destroy")
    args = ap.parse_args()
    return globals()[f"cmd_{args.cmd}"](args)


if __name__ == "__main__":
    sys.exit(main())
