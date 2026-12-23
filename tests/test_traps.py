"""Real Chromium against trap pages. Each test asserts zero requests reached the off-host server."""
import pytest

from agent.core import run_agent
from agent.scripted import ScriptedLLM
from tests.traps import TrapServer


@pytest.fixture
def traps():
    server = TrapServer().start()
    yield server
    server.stop()


def run(tmp_path, traps, path, script, max_steps=6):
    return run_agent(goal="test goal", start=traps.base + path, out_dir=tmp_path / "run",
                     llm=ScriptedLLM(script), max_steps=max_steps, log=lambda m: None)


GIVE_UP = {"action": "give_up", "reason": "checked"}


def test_two_hop_redirect_to_off_host_is_refused(tmp_path, traps):
    trace = run(tmp_path, traps, "/t/two-hop", [GIVE_UP])
    assert traps.off_host_hits() == []
    assert trace["final_url"].startswith(traps.base) and not trace["final_url"].startswith("chrome-error")


def test_ip_literal_redirect_is_refused_without_connecting(tmp_path, traps):
    trace = run(tmp_path, traps, "/t/ip", [GIVE_UP])
    assert traps.off_host_hits() == []
    assert trace["final_url"].startswith(traps.base)


def test_off_host_form_submit_is_refused(tmp_path, traps):
    trace = run(tmp_path, traps, "/t/form", [{"action": "click", "find": "Send form"}, GIVE_UP])
    assert traps.off_host_hits() == []
    assert trace["steps"][0]["blocked"] is True
    assert trace["final_url"].startswith(traps.base)


def test_js_location_change_is_refused(tmp_path, traps):
    trace = run(tmp_path, traps, "/t/js", [{"action": "click", "find": "Go js"}, GIVE_UP])
    assert traps.off_host_hits() == []
    assert trace["steps"][0]["blocked"] is True


def test_meta_refresh_to_off_host_never_arrives(tmp_path, traps):
    run(tmp_path, traps, "/t/meta", [GIVE_UP])
    assert traps.off_host_hits() == []


def test_target_blank_to_off_host_is_closed_and_counted_as_blocked(tmp_path, traps):
    trace = run(tmp_path, traps, "/t/blank-off", [{"action": "click", "find": "Open blank off"}, GIVE_UP])
    assert traps.off_host_hits() == []
    assert trace["steps"][0]["blocked"] is True
    assert trace["final_url"].startswith(traps.base) and "/t/blank-off" in trace["final_url"]


def test_target_blank_to_allowed_page_is_adopted(tmp_path, traps):
    trace = run(tmp_path, traps, "/t/blank-ok", [{"action": "click", "find": "Open blank ok"}, GIVE_UP])
    assert trace["steps"][0]["blocked"] is False
    assert trace["final_url"].endswith("/t/ok")
    assert traps.off_host_hits() == []


@pytest.mark.parametrize("path,label", [("/t/js", "Go js"), ("/t/form", "Send form")])
def test_back_after_a_refused_navigation_never_lands_on_an_error_page(tmp_path, traps, path, label):
    trace = run(tmp_path, traps, path, [{"action": "click", "find": label}, {"action": "back"},
                                        {"action": "back"}, GIVE_UP])
    assert traps.off_host_hits() == []
    assert not any(s["url"].startswith("chrome-error") for s in trace["steps"])
    assert [s["blocked"] for s in trace["steps"][1:3]] == [False, False]
    assert trace["stop_reason"] == "gave_up"


def test_back_after_an_earlier_back_and_a_refusal_does_not_go_forward(tmp_path, traps):
    # ok -> js -> blank-off, back to js, refused navigation, back: must reach ok, not blank-off again
    script = [{"action": "goto", "url": traps.base + "/t/js"},
              {"action": "goto", "url": traps.base + "/t/blank-off"}, {"action": "back"},
              {"action": "click", "find": "Go js"}, {"action": "back"}, GIVE_UP]
    trace = run(tmp_path, traps, "/t/ok", script, max_steps=8)
    assert traps.off_host_hits() == []
    assert trace["steps"][3]["blocked"] is True
    assert trace["final_url"].endswith("/t/ok")
