"""The observe -> decide -> act loop, with guardrails. One step = one model decision = one screenshot."""
from __future__ import annotations

import json
import secrets
import sys
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

from agent.actions import ACTION_SCHEMA, describe, parse_action, signature
from agent.browser import Browser
from agent.grounding import check_done, norm
from agent.judge import judge_quote
from agent.llm import LLMError
from agent.netguard import Allowlist
from agent.prompts import SYSTEM_PROMPT, build_user_prompt

STOP_REASONS = ("done", "gave_up", "budget", "loop", "blocked")


def _ask(llm, system: str, prompt: str, schema: dict) -> str:
    try:
        return llm.complete(system, prompt, schema)
    except LLMError:
        return llm.complete(system, prompt, schema)  # one retry for transient failures


def _source_snapshot(snapshots: list, evidence: str):
    """The most recent page the quote appears on (falls back to the latest page)."""
    needle = norm(evidence)
    for url, title, text in reversed(snapshots):
        if needle in norm(text):
            return url, title, text
    return snapshots[-1]


def run_agent(*, goal: str, start: str, out_dir, llm, max_steps: int = 15,
              allow_domains=(), headless: bool = True, log=None, judge: bool = False) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    say = log or (lambda msg: print(msg, file=sys.stderr))
    allow = Allowlist([urlsplit(start).hostname or ""] + list(allow_domains))
    fence = secrets.token_hex(4)
    started = time.time()
    trace = {
        "goal": goal, "start": start, "llm": getattr(llm, "name", "unknown"),
        "allowed_domains": sorted(allow.domains), "max_steps": max_steps, "relevance_check": judge,
        "success_claimed": False, "answer": "", "evidence": "", "final_url": start,
        "stop_reason": None, "stop_detail": "", "steps": [],
    }

    def save():
        trace["elapsed_s"] = round(time.time() - started, 1)
        (out / "trace.json").write_text(json.dumps(trace, indent=2, ensure_ascii=False), encoding="utf-8")

    def stop(reason: str, detail: str = ""):
        trace["stop_reason"], trace["stop_detail"] = reason, detail
        save()

    if not allow.url_allowed(start):
        stop("blocked", "the start URL is not on the allowlist")
        return trace

    corpus_parts: list[str] = []
    snapshots: list[tuple[str, str, str]] = []  # (url, title, text) of every page the model saw
    typed: list[str] = []
    history: list[str] = []
    feedback_parts: list[str] = []
    last_sig, same_count = None, 0
    state_counts: Counter = Counter()
    blocked_streak = 0
    reason, detail = "budget", f"used all {max_steps} steps"

    try:
        with Browser(allow, out, headless=headless) as b:
            try:
                b.page.goto(start, wait_until="domcontentloaded", timeout=15000)
                b.last_good_url = b.page.url
            except Exception as exc:  # start page unreachable: report it, don't crash
                stop("gave_up", f"start page failed to load: {str(exc).splitlines()[0][:160]}")
                return trace

            for n in range(1, max_steps + 1):
                obs = b.observe()
                snapshots.append((obs.url, obs.title, obs.text))
                corpus_parts.append(obs.text)
                corpus_parts.extend(e["label"] for e in obs.elements)
                step = {"n": n, "url": obs.url, "title": obs.title,
                        "screenshot": b.screenshot(f"steps/{n:02d}.jpg"),
                        "action": None, "blocked": False, "blocked_requests": [],
                        "result": None, "error": None, "feedback": None, "raw_reply": None}
                prompt = build_user_prompt(goal=goal, obs=obs, step=n, max_steps=max_steps,
                                           history=history, feedback=" ".join(feedback_parts), fence=fence)
                feedback_parts = []
                try:
                    raw = _ask(llm, SYSTEM_PROMPT, prompt, ACTION_SCHEMA)
                except LLMError as exc:
                    step["error"] = f"model error: {exc}"
                    trace["steps"].append(step)
                    reason, detail = "gave_up", f"model error: {exc}"
                    break
                step["raw_reply"] = raw[:400]
                action, err = parse_action(raw, obs.valid_indices)
                if err:
                    step["error"] = step["feedback"] = f"reply rejected: {err}"
                    feedback_parts.append(f"Your last reply was rejected: {err}. Reply with one valid JSON action.")
                    history.append(f"step {n}: invalid reply ({err})")
                    trace["steps"].append(step)
                    say(f"  step {n}: invalid reply ({err})")
                    save()
                    continue

                step["action"] = action
                name = action["action"]
                if name == "give_up":
                    step["result"] = f"gave up: {action.get('reason', '')}"
                    trace["steps"].append(step)
                    reason, detail = "gave_up", action.get("reason", "")
                    break

                if name == "done":  # terminal: exempt from loop counting
                    problem = check_done(action["answer"], action["evidence"], "\n".join(corpus_parts), typed)
                    if not problem and judge:
                        src_url, src_title, src_text = _source_snapshot(snapshots, action["evidence"])
                        try:
                            ok, why = judge_quote(llm, goal=goal, answer=action["answer"], evidence=action["evidence"],
                                                  page_url=src_url, page_title=src_title, page_text=src_text,
                                                  fence=fence)
                        except LLMError as exc:
                            ok, why = False, f"relevance check failed: {exc}"
                        step["judge"] = {"answers_goal": ok, "reason": why}
                        if not ok:
                            problem = f"the quote does not answer this goal ({why})"
                    if problem:
                        step["rejected"] = step["feedback"] = problem
                        feedback_parts.append(f"done was rejected: {problem}. Keep browsing, or use give_up if the answer is not on these pages.")
                        history.append(f"step {n}: done rejected ({problem})")
                        trace["steps"].append(step)
                        say(f"  step {n}: done rejected ({problem})")
                        save()
                        continue
                    trace.update(success_claimed=True, answer=action["answer"], evidence=action["evidence"])
                    step["result"] = "accepted"
                    trace["steps"].append(step)
                    reason, detail = "done", "answer accepted: grounded in observed text" + (
                        " and relevant to the goal" if judge else "")
                    break

                # ordinary browser action: loop detection on (page, action) and on (page state)
                sig = signature(action, obs.url)
                same_count = same_count + 1 if sig == last_sig else 1
                last_sig = sig
                state_key = (obs.url, obs.state_hash)
                state_counts[state_key] += 1
                seen = state_counts[state_key]
                if same_count >= 3 or seen >= 4:
                    step["error"] = step["feedback"] = "loop detected"
                    trace["steps"].append(step)
                    reason, detail = "loop", f"repeated {describe(action)} on {obs.url}"
                    break
                if same_count == 2:
                    feedback_parts.append("You repeated the same action; choose a different one.")
                if seen == 3:
                    feedback_parts.append("You are back on a page state you already saw; try something different.")

                if name == "type":
                    typed.append(action["text"])
                res = b.execute(action, obs)
                step.update(result=res.result, error=res.error, blocked=res.blocked,
                            blocked_requests=res.blocked_requests)
                history.append(f"step {n}: {describe(action)} -> {res.result}")
                if res.error:
                    feedback_parts.append(f"The last action failed: {res.error}.")
                trace["steps"].append(step)
                trace["final_url"] = b.page.url if allow.url_allowed(b.page.url) else b.last_good_url
                say(f"  step {n}: {describe(action)} -> {res.result}")
                save()
                blocked_streak = blocked_streak + 1 if res.blocked else 0
                if blocked_streak >= 3:
                    reason, detail = "blocked", "three navigations in a row were refused by the allowlist"
                    break
    except Exception as exc:  # browser or driver crash: keep the trace and say what happened
        reason, detail = "gave_up", f"run stopped by an error: {type(exc).__name__}: {str(exc).splitlines()[0][:200]}"

    trace["blocked_requests_total"] = sum(len(s.get("blocked_requests", [])) for s in trace["steps"])
    stop(reason, detail)
    return trace
