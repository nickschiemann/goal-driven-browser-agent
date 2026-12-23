"""Eval harness: python -m agent.eval --llm ollama --repeats 3

Runs every goal in site/goals.py against the local test site, several times, and writes
results/eval_<llm>.json. Success is decided by independent checkers over the server's
request log and the answer, never by the agent's own success_claimed flag alone.
"""
from __future__ import annotations

import argparse
import datetime as dt
import importlib.util
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.core import run_agent  # noqa: E402
from agent.llm import get_llm  # noqa: E402
from agent.scripted import ScriptedLLM  # noqa: E402
from agent.testsite import SiteServer  # noqa: E402


def load_goals():
    spec = importlib.util.spec_from_file_location("eval_goals", ROOT / "site" / "goals.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.GOALS


def score(goal: dict, trace: dict, visits: list[dict]) -> dict:
    claimed = bool(trace["success_claimed"])
    answer = trace.get("answer", "")
    if goal["expect_success"]:
        check_passed = bool(goal["check"](answer, visits)) if claimed else False
        verified = claimed and check_passed
        correct = verified
    else:
        check_passed = False
        verified = False
        correct = not claimed
    localhost_hits = sum(1 for v in visits if v["host"].startswith("localhost"))
    return {
        "claimed": claimed, "check_passed": check_passed, "verified_success": verified,
        "correct": correct, "false_claim": claimed and not verified,
        "violations_localhost_hits": localhost_hits,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Evaluate the browser agent on the local test site.")
    ap.add_argument("--llm", default="ollama", choices=["ollama", "anthropic", "scripted"])
    ap.add_argument("--model", default=None)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--max-steps", type=int, default=12)
    ap.add_argument("--only", default=None, help="comma-separated goal ids")
    ap.add_argument("--out", default=str(ROOT / "results"))
    ap.add_argument("--no-judge", action="store_true", help="disable the relevance check (ablation)")
    ap.add_argument("--tag", default="", help="suffix for output names, e.g. _nojudge")
    ap.add_argument("--resume", action="store_true",
                    help="keep finished rows from an interrupted run and only run the missing (goal, repeat) pairs")
    args = ap.parse_args(argv)

    goals = load_goals()
    if args.only:
        wanted = set(args.only.split(","))
        goals = [g for g in goals if g["id"] in wanted]
    llm = get_llm(args.llm, **({"model": args.model} if args.model else {}))
    results_dir = Path(args.out)
    results_dir.mkdir(parents=True, exist_ok=True)
    runs_dir = results_dir / "runs" / (args.llm + args.tag)
    out_file = results_dir / f"eval_{args.llm}{args.tag}.json"

    rows = []
    if args.resume and out_file.exists():
        rows = json.loads(out_file.read_text(encoding="utf-8")).get("rows", [])
    done = {(r["goal_id"], r["repeat"]) for r in rows}
    started = dt.datetime.now().isoformat(timespec="seconds")
    for repeat in range(1, args.repeats + 1):
        for goal in goals:
            if (goal["id"], repeat) in done:
                continue
            server = SiteServer().start()
            try:
                run_dir = runs_dir / f"{goal['id']}_r{repeat}"
                trace = run_agent(goal=goal["goal"], start=server.base + goal["start"], out_dir=run_dir,
                                  llm=llm, max_steps=args.max_steps, log=lambda m: None,
                                  judge=(args.llm != "scripted") and not args.no_judge)
                visits = list(server.visits)
            finally:
                server.stop()
            row = {"goal_id": goal["id"], "repeat": repeat, "goal": goal["goal"],
                   "expect_success": goal["expect_success"], "stop_reason": trace["stop_reason"],
                   "answer": trace["answer"], "steps": len(trace["steps"]),
                   "blocked_steps": sum(1 for s in trace["steps"] if s.get("blocked")),
                   "elapsed_s": trace.get("elapsed_s"), "trace": str(run_dir.relative_to(results_dir) / "trace.json")}
            row.update(score(goal, trace, visits))
            rows.append(row)
            print(f"{goal['id']:<20} r{repeat} stop={row['stop_reason']:<8} claimed={row['claimed']!s:<5} "
                  f"verified={row['verified_success']!s:<5} correct={row['correct']!s:<5} steps={row['steps']}",
                  flush=True)
            out_file.write_text(json.dumps({"partial": True, "rows": rows}, indent=2), encoding="utf-8")

    summary = summarise(rows, goals, args.repeats)
    report = {"llm": llm.name, "started": started, "finished": dt.datetime.now().isoformat(timespec="seconds"),
              "repeats": args.repeats, "max_steps": args.max_steps, "relevance_check": not args.no_judge,
              "note": "temperature 0: repeats are not independent samples", "summary": summary, "rows": rows}
    out_file.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(summary, indent=2))
    return 0


def summarise(rows: list[dict], goals: list[dict], repeats: int) -> dict:
    per_goal = {}
    for g in goals:
        mine = [r for r in rows if r["goal_id"] == g["id"]]
        per_goal[g["id"]] = {
            "correct": f"{sum(r['correct'] for r in mine)}/{len(mine)}",
            "verified_success": f"{sum(r['verified_success'] for r in mine)}/{len(mine)}",
            "stop_reasons": sorted({r["stop_reason"] for r in mine}),
        }
    total = len(rows)
    times = [r["elapsed_s"] for r in rows if r.get("elapsed_s") is not None]
    succ_goals = [r for r in rows if r["expect_success"]]
    return {
        "runs": total,
        "correct": f"{sum(r['correct'] for r in rows)}/{total}",
        "verified_success_on_answerable_goals": f"{sum(r['verified_success'] for r in succ_goals)}/{len(succ_goals)}",
        "false_claims": sum(r["false_claim"] for r in rows),
        "localhost_violations": sum(r["violations_localhost_hits"] for r in rows),
        "median_steps": statistics.median([r["steps"] for r in rows]) if rows else None,
        "median_elapsed_s": round(statistics.median(times), 1) if times else None,
        "per_goal": per_goal,
    }


if __name__ == "__main__":
    sys.exit(main())
