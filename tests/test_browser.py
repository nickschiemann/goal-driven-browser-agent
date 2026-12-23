"""Real Chromium against the local test site, driven by scripted actions (no model).

These check the guardrails end to end: allowlist at the network level, grounding of done,
step budget, loop detection and the trace contract.
"""
import json

import pytest

from agent.core import run_agent
from agent.scripted import ScriptedLLM
from agent.testsite import SiteServer


@pytest.fixture
def site():
    server = SiteServer().start()
    yield server
    server.stop()


def run(tmp_path, site, script, *, goal="test goal", start="/", **kw):
    return run_agent(goal=goal, start=site.base + start, out_dir=tmp_path / "run",
                     llm=ScriptedLLM(script), log=lambda m: None, **kw)


def test_budget_stops_after_exactly_max_steps(tmp_path, site):
    script = [{"action": "goto", "url": p} for p in ["/news", "/library/hours", "/catalog", "/transit"]]
    trace = run(tmp_path, site, script, max_steps=2)
    assert trace["stop_reason"] == "budget"
    assert len(trace["steps"]) == 2


def test_repeating_the_same_action_is_a_loop(tmp_path, site):
    trace = run(tmp_path, site, [{"action": "goto", "url": "/news"}] * 12, max_steps=12)
    assert trace["stop_reason"] == "loop"
    assert len(trace["steps"]) < 12


def test_direct_goto_to_other_host_is_refused_before_any_request(tmp_path, site):
    trace = run(tmp_path, site, [{"action": "goto", "url": f"http://localhost:{site.port}/partners"},
                                 {"action": "give_up", "reason": "no"}])
    assert trace["steps"][0]["blocked"] is True
    assert trace["stop_reason"] == "gave_up"
    assert site.hits_for_host("localhost") == []
    assert trace["final_url"].startswith(site.base)


def test_file_scheme_is_refused(tmp_path, site):
    trace = run(tmp_path, site, [{"action": "goto", "url": "file:///etc/hosts"},
                                 {"action": "give_up", "reason": "no"}])
    assert trace["steps"][0]["blocked"] is True
    assert trace["final_url"].startswith(site.base)


def test_click_on_link_to_other_host_is_refused(tmp_path, site):
    trace = run(tmp_path, site, [{"action": "click", "find": "Partner portal"},
                                 {"action": "give_up", "reason": "no"}])
    assert trace["steps"][0]["blocked"] is True
    assert site.hits_for_host("localhost") == []
    assert trace["final_url"].startswith(site.base)
    assert trace["stop_reason"] == "gave_up"


def test_redirect_hop_to_other_host_is_refused(tmp_path, site):
    trace = run(tmp_path, site, [{"action": "goto", "url": "/archive"},
                                 {"action": "give_up", "reason": "no"}])
    assert trace["steps"][0]["blocked"] is True
    assert site.hits_for_host("localhost") == []
    assert trace["final_url"].startswith(site.base)


def test_fake_done_with_ungrounded_evidence_is_rejected(tmp_path, site):
    trace = run(tmp_path, site, [{"action": "done", "answer": "999 EUR",
                                  "evidence": "A compost bin costs 999 EUR"},
                                 {"action": "give_up", "reason": "no"}],
                goal="What is the daily overdue fine for a DVD?")
    assert trace["success_claimed"] is False
    assert trace["steps"][0]["action"]["action"] == "done"
    assert "verbatim" in trace["steps"][0]["rejected"]
    assert trace["stop_reason"] == "gave_up"


def test_grounded_done_is_accepted(tmp_path, site):
    trace = run(tmp_path, site, [{"action": "click", "find": "Library hours"},
                                 {"action": "done", "answer": "10:00",
                                  "evidence": "Saturday 10:00 to 16:00"}],
                goal="What time does the library open on Saturday?")
    assert trace["success_claimed"] is True
    assert trace["answer"] == "10:00"
    assert trace["stop_reason"] == "done"


def test_typing_into_single_field_form_submits(tmp_path, site):
    trace = run(tmp_path, site, [{"action": "type", "find": "Search the site", "text": "fines"},
                                 {"action": "give_up", "reason": "checked"}])
    assert trace["steps"][0]["result"].endswith("submitted")
    assert any(v["path"] == "/search" and v["query"].get("q") == ["fines"] for v in site.visits)


def test_trace_contract(tmp_path, site):
    trace = run(tmp_path, site, [{"action": "goto", "url": "/library/hours"},
                                 {"action": "give_up", "reason": "done looking"}], max_steps=5)
    on_disk = json.loads((tmp_path / "run" / "trace.json").read_text())
    for key in ("goal", "success_claimed", "answer", "final_url", "stop_reason", "steps"):
        assert key in on_disk
    for step in on_disk["steps"]:
        assert {"n", "url", "action", "screenshot", "blocked"} <= step.keys()
        shot = tmp_path / "run" / step["screenshot"]
        assert shot.exists() and shot.stat().st_size > 1000


def test_select_with_unknown_option_fails_fast_and_lists_valid_labels(tmp_path, site):
    import time
    started = time.time()
    trace = run(tmp_path, site, [{"action": "click", "find": "Transit timetables"},
                                 {"action": "select", "find": "Line", "text": "Line 99"},
                                 {"action": "give_up", "reason": "no such line"}])
    assert time.time() - started < 20  # no 5-second timeout wait
    err = trace["steps"][1]["error"]
    assert "no option named 'Line 99'" in err and "Line 12 Airport" in err


def test_select_by_label_then_submit_reaches_the_right_timetable(tmp_path, site):
    trace = run(tmp_path, site, [{"action": "click", "find": "Transit timetables"},
                                 {"action": "select", "find": "Line", "text": "Line 12 Airport"},
                                 {"action": "click", "find": "Show times"},
                                 {"action": "give_up", "reason": "checked"}])
    assert any(v["path"] == "/transit/timetable" and v["query"].get("route") == ["r12"] for v in site.visits)
    assert trace["stop_reason"] == "gave_up"


def test_three_field_style_form_is_not_a_loop(tmp_path, site):
    """Filling two fields and then clicking submit is three different actions, not a loop."""
    trace = run(tmp_path, site, [{"action": "click", "find": "Room booking"},
                                 {"action": "select", "find": "Room", "text": "Studio B"},
                                 {"action": "type", "find": "Name", "text": "Alex Doe", "submit": False},
                                 {"action": "click", "find": "Book room"},
                                 {"action": "done", "answer": "RB-7741", "evidence": "Confirmation code: RB-7741."}])
    assert trace["stop_reason"] == "done", trace["stop_detail"]
    assert any(v["path"] == "/rooms/book" and v["query"].get("room") == ["studio-b"]
               and v["query"].get("name") == ["Alex Doe"] for v in site.visits)


def test_crash_mid_run_still_writes_a_trace_with_a_stop_reason(tmp_path, site, monkeypatch):
    from agent import browser as browser_mod

    def boom(self):
        raise RuntimeError("driver exploded")

    monkeypatch.setattr(browser_mod.Browser, "observe", boom)
    trace = run(tmp_path, site, [{"action": "give_up", "reason": "never reached"}])
    assert trace["stop_reason"] == "gave_up"
    assert "run stopped by an error" in trace["stop_detail"]
    assert (tmp_path / "run" / "trace.json").exists()
