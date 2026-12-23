"""Restoring the last good page after a refused navigation. A fake page stands in for the race
in which Chrome's error page commits after the restoring goto."""
from agent.browser import Browser
from agent.netguard import Allowlist

GOOD = "http://127.0.0.1:1/ok"


class LatePage:
    def __init__(self, losses: int):
        self.losses, self.gotos, self.url = losses, 0, "chrome-error://chromewebdata/"

    def wait_for_timeout(self, ms):
        pass

    def goto(self, url, **kwargs):
        self.gotos += 1
        self.url = "chrome-error://chromewebdata/" if self.gotos <= self.losses else url


def browser(tmp_path, losses):
    b = Browser(Allowlist(["127.0.0.1"]), tmp_path)
    b.page, b.last_good_url = LatePage(losses), GOOD
    return b


def test_restore_retries_when_the_error_page_wins_the_race(tmp_path):
    b = browser(tmp_path, losses=1)
    res = b._finish("went back")
    assert b.page.url == GOOD and b.page.gotos == 2
    assert res.blocked and "was restored" in res.result


def test_failed_restore_is_reported_as_failed(tmp_path):
    b = browser(tmp_path, losses=99)
    res = b._finish("went back")
    assert res.blocked and "restoring the last good page failed" in res.result
