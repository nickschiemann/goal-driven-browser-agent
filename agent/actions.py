"""Structured actions: the JSON the model must reply with, and strict validation of it."""
from __future__ import annotations

import json
import re

ACTION_NAMES = ("click", "type", "select", "goto", "back", "done", "give_up")

# Strict-compatible schema (every field required, no extras). `reason` comes first so the
# model states why before it chooses; unused fields are filled with empty values.
ACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "reason": {"type": "string"},
        "action": {"type": "string", "enum": list(ACTION_NAMES)},
        "index": {"type": "integer"},
        "text": {"type": "string"},
        "submit": {"type": "boolean"},
        "url": {"type": "string"},
        "answer": {"type": "string"},
        "evidence": {"type": "string"},
    },
    "required": ["reason", "action", "index", "text", "submit", "url", "answer", "evidence"],
    "additionalProperties": False,
}

# Fields each action really uses; everything else is dropped during normalisation.
_KEEP = {
    "click": ("index",),
    "type": ("index", "text", "submit"),
    "select": ("index", "text"),
    "goto": ("url",),
    "back": (),
    "done": ("answer", "evidence"),
    "give_up": ("reason",),
}


def _extract_json(raw: str) -> dict | None:
    text = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL).strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, flags=re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    for candidate in (text, text[text.find("{"): text.rfind("}") + 1] if "{" in text else ""):
        try:
            value = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(value, dict):
            return value
    return None


def parse_action(raw: str, valid_indices: set[int]) -> tuple[dict | None, str | None]:
    """Return (normalised_action, None) or (None, error message to feed back to the model)."""
    data = _extract_json(raw)
    if data is None:
        return None, "reply was not a JSON object"
    name = data.get("action")
    if name not in ACTION_NAMES:
        return None, f"unknown action {name!r}; use one of {', '.join(ACTION_NAMES)}"
    out: dict = {"action": name}
    if name in ("click", "type", "select"):
        index = data.get("index")
        if isinstance(index, bool) or not isinstance(index, int):
            return None, f"{name} needs an integer index from the element list"
        if index not in valid_indices:
            return None, f"index {index} is not in the current element list"
        out["index"] = index
    if name in ("type", "select"):
        text = data.get("text")
        if not isinstance(text, str) or not text.strip("\n"):
            return None, f"{name} needs non-empty text"
        out["text"] = text.rstrip("\n") if name == "type" else text
    if name == "type":
        submit = data.get("submit")
        if isinstance(submit, bool):
            out["submit"] = submit
        if isinstance(data.get("text"), str) and data["text"].endswith("\n"):
            out["submit"] = True
    if name == "goto":
        url = data.get("url")
        if not isinstance(url, str) or not url.strip():
            return None, "goto needs a url"
        out["url"] = url.strip()
    if name == "done":
        answer, evidence = data.get("answer"), data.get("evidence")
        if not isinstance(answer, str) or not answer.strip():
            return None, "done needs a non-empty answer"
        if not isinstance(evidence, str) or not evidence.strip():
            return None, "done needs an evidence quote copied from the page"
        out["answer"], out["evidence"] = answer.strip(), evidence.strip()
    if name == "give_up":
        out["reason"] = str(data.get("reason") or "no reason given")
    return out, None


def signature(action: dict, url: str) -> str:
    """Identity of an action for loop detection (includes the page it was taken on)."""
    keep = {k: action.get(k) for k in ("action", "index", "text", "url") if action.get(k) is not None}
    return json.dumps({"page": url, **keep}, sort_keys=True)


def describe(action: dict) -> str:
    name = action["action"]
    if name in ("click", "select", "type"):
        extra = f" {action.get('text')!r}" if name != "click" else ""
        return f"{name} [{action['index']}]{extra}"
    if name == "goto":
        return f"goto {action['url']}"
    if name == "done":
        return f"done answer={action['answer']!r}"
    if name == "give_up":
        return f"give_up ({action.get('reason', '')})"
    return name


extract_json = _extract_json  # public name for the judge
