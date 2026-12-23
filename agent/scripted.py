"""Replays a fixed list of actions. Used by tests and by the guardrail checks (no real model).

When the list runs out it gives up, so a script can never loop forever.
A script entry may say {"action": "click", "find": "Partner portal"} instead of an index:
the index is then looked up from the element list in the prompt (test convenience only).
"""
from __future__ import annotations

import json
import re


class ScriptedLLM:
    name = "scripted"

    def __init__(self, actions: list[dict]):
        self._actions = list(actions)
        self._pos = 0

    def complete(self, system: str, user: str, schema: dict | None = None) -> str:
        if self._pos >= len(self._actions):
            return json.dumps({"action": "give_up", "reason": "script exhausted"})
        action = dict(self._actions[self._pos])
        self._pos += 1
        if "find" in action:
            wanted = action.pop("find").lower()
            found = {}  # exact label match wins; otherwise the first substring match
            for line in user.splitlines():
                m = re.match(r"\[(\d+)\] .*?\"(.*?)\"", line)
                if not m:
                    continue
                label = m.group(2).lower()
                if label == wanted:
                    found.setdefault("exact", int(m.group(1)))
                elif wanted in label:
                    found.setdefault("sub", int(m.group(1)))
            action["index"] = found.get("exact", found.get("sub", -1))  # -1: reported as an invalid index
        return json.dumps(action)
