"""The relevance check on `done`, using a fake model: the judge's reply is scripted, the actions are scripted."""
import json

from agent.core import run_agent
from agent.scripted import ScriptedLLM
from agent.testsite import SiteServer


class JudgeAndActions:
    """Answers relevance questions from `verdicts`, and browser actions from `actions`."""
    name = "fake-judge"

    def __init__(self, actions, verdicts):
        self._actions, self._verdicts = list(actions), list(verdicts)
        self.judge_prompts = []

    def complete(self, system, user, schema=None):
        if "check whether a quote" in system:
            self.judge_prompts.append(user)
            verdict = self._verdicts.pop(0) if self._verdicts else {
                "goal_subject": "", "quote_subject": "", "same_subject": False, "reason": "none", "answers_goal": False}
            return json.dumps(verdict)
        if self._actions:
            return json.dumps(self._actions.pop(0))
        return json.dumps({"action": "give_up", "reason": "script exhausted"})


def test_judge_rejection_is_fed_back_and_an_accepted_answer_passes(tmp_path):
    site = SiteServer().start()
    try:
        llm = JudgeAndActions(
            actions=[{"action": "click", "index": 2},  # any page; we only need observations
                     {"action": "done", "answer": "Monday to Friday 08:00 to 20:00",
                      "evidence": "Monday to Friday 08:00 to 20:00"},
                     {"action": "done", "answer": "10:00", "evidence": "Saturday 10:00 to 16:00"}],
            verdicts=[{"goal_subject": "library opening time on Saturday", "quote_subject": "weekday hours",
                       "same_subject": False, "reason": "that is weekday hours, not Saturday", "answers_goal": False},
                      {"goal_subject": "library opening time on Saturday", "quote_subject": "Saturday opening time",
                       "same_subject": True, "reason": "Saturday hours answer the question", "answers_goal": True}])
        trace = run_agent(goal="What time does the library open on Saturday?", start=site.base + "/library/hours",
                          out_dir=tmp_path / "run", llm=llm, max_steps=5, judge=True, log=lambda m: None)
    finally:
        site.stop()
    rejected = [s for s in trace["steps"] if s.get("judge") and not s["judge"]["answers_goal"]]
    assert rejected and "weekday hours" in rejected[0]["judge"]["reason"]
    assert trace["success_claimed"] is True and trace["answer"] == "10:00"
    assert trace["relevance_check"] is True
    assert "Saturday hours" in llm.judge_prompts[1] or "Saturday" in llm.judge_prompts[1]


def test_judge_is_off_for_scripted_runs_by_default(tmp_path):
    site = SiteServer().start()
    try:
        trace = run_agent(goal="g", start=site.base + "/library/hours", out_dir=tmp_path / "run",
                          llm=ScriptedLLM([{"action": "done", "answer": "10:00",
                                            "evidence": "Saturday 10:00 to 16:00"}]),
                          log=lambda m: None)
    finally:
        site.stop()
    assert trace["relevance_check"] is False and trace["success_claimed"] is True
    assert "judge" not in trace["steps"][0]
