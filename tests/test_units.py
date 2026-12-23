"""Pure-logic tests: allowlist matching, done grounding, action parsing. No browser, no model."""
import json

from agent.actions import parse_action, signature
from agent.grounding import check_done
from agent.netguard import Allowlist

CORPUS = "Central library opening hours.\nSaturday\t10:00 to 16:00\nDVDs: 0.75 EUR per day overdue.\nNo results for \u201cfines\u201d."


def test_allowlist_exact_and_subdomain_only():
    al = Allowlist(["example.com"])
    assert al.url_allowed("https://example.com/a")
    assert al.url_allowed("https://www.example.com/a")
    assert not al.url_allowed("https://evil-example.com/")      # not a substring match
    assert not al.url_allowed("https://example.com.evil.net/")
    assert not al.url_allowed("https://evil.net/?example.com")


def test_allowlist_rejects_userinfo_trick_and_non_http_schemes():
    al = Allowlist(["example.com"])
    assert not al.url_allowed("https://example.com@evil.net/")
    assert not al.url_allowed("file:///etc/passwd")
    assert not al.url_allowed("data:text/html,hi")
    assert not al.url_allowed("javascript:alert(1)")
    assert not al.url_allowed("blob:https://example.com/x")
    assert al.url_allowed("about:blank")


def test_allowlist_extra_domain_accepts_urls_and_leading_dots():
    al = Allowlist(["127.0.0.1", "https://Docs.Example.org/path", ".other.net"])
    assert al.url_allowed("http://127.0.0.1:8000/x")
    assert al.url_allowed("https://docs.example.org/")
    assert al.url_allowed("https://api.other.net/")


def test_done_grounded_numbers_and_words():
    assert check_done("0.75 EUR", "DVDs: 0.75 EUR per day overdue.", CORPUS, []) is None
    assert check_done("10:00", "Saturday 10:00 to 16:00", CORPUS, []) is None  # tab/whitespace normalised
    assert "number" in check_done("12 EUR", "DVDs: 0.75 EUR per day overdue.", CORPUS, [])


def test_done_rejects_quotes_not_seen():
    msg = check_done("999 EUR", "A compost bin costs 999 EUR", CORPUS, [])
    assert msg and "verbatim" in msg
    assert check_done("", "anything at all here", CORPUS, []) == "the answer is empty"


def test_done_rejects_echo_of_typed_text_and_short_quotes():
    assert "typed" in check_done("fines", "No results for fines", CORPUS, ["fines"])
    assert check_done("yes", "yes", CORPUS, []) is not None


def test_done_word_overlap_for_text_answers():
    corpus = "The Market Street garage is closed for maintenance from May 3 to May 10."
    assert check_done("Market Street garage closed", "Market Street garage is closed for maintenance", corpus, []) is None
    assert check_done("the mayor resigned", "Market Street garage is closed for maintenance", corpus, []) is not None


def test_parse_valid_and_invalid_actions():
    valid = {1, 2}
    a, err = parse_action('{"action":"click","index":2,"reason":"x"}', valid)
    assert err is None and a == {"action": "click", "index": 2}
    _, err = parse_action('{"action":"click","index":9}', valid)
    assert err and "not in the current element list" in err
    _, err = parse_action('{"action":"explode"}', valid)
    assert err and "unknown action" in err
    _, err = parse_action("not json at all", valid)
    assert err == "reply was not a JSON object"
    _, err = parse_action('{"action":"type","index":1,"text":null}', valid)
    assert err and "non-empty text" in err  # null text must not crash


def test_parse_strips_think_blocks_and_code_fences():
    raw = '<think>hmm {not json}</think>\n```json\n{"action":"back"}\n```'
    a, err = parse_action(raw, set())
    assert err is None and a == {"action": "back"}


def test_type_submits_on_trailing_newline_and_bool_is_not_index():
    a, _ = parse_action('{"action":"type","index":0,"text":"fines\\n"}', {0})
    assert a["text"] == "fines" and a["submit"] is True
    _, err = parse_action('{"action":"click","index":true}', {1})
    assert err and "integer index" in err


def test_done_requires_answer_and_evidence():
    _, err = parse_action('{"action":"done","answer":"x"}', set())
    assert err and "evidence" in err


def test_signature_depends_on_page_and_action():
    a = {"action": "goto", "url": "/news"}
    assert signature(a, "http://x/") != signature(a, "http://x/news")
    assert signature(a, "http://x/") == signature({**a, "reason": "different"}, "http://x/")
    json.loads(signature(a, "http://x/"))
