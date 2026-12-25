"""Print the figures the article quotes, from the runs in results/."""

import json
import statistics as st
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "results"


def load(d):
    return {p.stem: json.loads(p.read_text())["events"] for p in sorted((ROOT / d).glob("*.json"))}


for d in ("20261225-local", "20261225-aws"):
    runs = load(d)
    topics = [e[-1] for n, e in runs.items() if "hard" not in n]
    rounds = [r["loops"]["research_loop"] for r in topics]
    secs = [r["seconds"] for r in topics]
    print(f"{d}: {len(runs)} runs, {sum(e[-1]['type'] == 'result' for e in runs.values())} with a course")
    print(f"  topics: {sum(r['rounds'] == 1 and r['exited'] for r in rounds)} of {len(rounds)} passed in round one")
    never = sum(not e[-1]["loops"]["research_loop"]["exited"] for e in runs.values())
    print(f"  never passed: {never} of {len(runs)}")
    print(f"  topics: min {min(secs):.1f} s, median {st.median(secs):.1f} s, max {max(secs):.1f} s")
    for agent in ("researcher", "judge", "content_builder"):
        s = [t["seconds"] for e in runs.values() for t in e if t["type"] == "turn" and t["agent"] == agent]
        print(f"  {agent}: {len(s)} calls, median {st.median(s):.1f} s")
    for n, e in runs.items():
        loop = e[-1]["loops"]["research_loop"]
        if "hard" in n or loop["rounds"] > 1:
            print(f"  {n}: rounds {loop['rounds']}, exited {loop['exited']}, {e[-1]['seconds']:.1f} s")
    print(f"  turns with <thinking>: {sum('<thinking>' in t['text'] for e in runs.values() for t in e)}")
runs = load("20261225-aws-unfiltered")
hit = sum(any("<thinking>" in t["text"] for t in e) for e in runs.values())
print(f"20261225-aws-unfiltered: a researcher reply opened with <thinking> in {hit} of {len(runs)} runs")
ev = json.loads((max(ROOT.glob("20261225T*-local")) / "summary.json").read_text())
print("evals, five trials per case:", json.dumps(ev))
