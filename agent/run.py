"""CLI: python -m agent.run --goal G --start URL --out DIR [--llm ollama|anthropic|scripted] ..."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent.core import run_agent
from agent.llm import get_llm
from agent.scripted import ScriptedLLM


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Goal-driven browser agent (headless Chromium).")
    ap.add_argument("--goal", required=True)
    ap.add_argument("--start", required=True, help="first URL; its host becomes the allowed domain")
    ap.add_argument("--out", required=True, help="directory for trace.json and step screenshots")
    ap.add_argument("--llm", default="ollama", choices=["ollama", "anthropic", "scripted"])
    ap.add_argument("--model", default=None, help="model id for ollama/anthropic (default: LLM_MODEL env or provider default)")
    ap.add_argument("--script", default=None, help="JSON list of actions for --llm scripted")
    ap.add_argument("--max-steps", type=int, default=15)
    ap.add_argument("--allow-domain", action="append", default=[], help="extra domain to allow (repeatable)")
    ap.add_argument("--headed", action="store_true", help="show the browser window")
    ap.add_argument("--no-judge", action="store_true", help="skip the relevance check on done (real models only)")
    args = ap.parse_args(argv)

    if args.llm == "scripted":
        if not args.script:
            ap.error("--llm scripted needs --script")
        llm = ScriptedLLM(json.loads(Path(args.script).read_text(encoding="utf-8")))
    else:
        llm = get_llm(args.llm, **({"model": args.model} if args.model else {}))

    trace = run_agent(goal=args.goal, start=args.start, out_dir=args.out, llm=llm,
                      max_steps=args.max_steps, allow_domains=args.allow_domain,
                      headless=not args.headed,
                      judge=(args.llm != "scripted") and not args.no_judge)
    print(json.dumps({k: trace[k] for k in ("stop_reason", "success_claimed", "answer", "final_url")}
                     | {"steps": len(trace["steps"])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
