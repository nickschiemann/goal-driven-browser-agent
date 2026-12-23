"""Headless Chromium wrapper: observe the page as indexed elements + text, and execute actions.

Network policy is enforced by agent.netguard (every request goes through a filtering
proxy) plus a Playwright route that refuses direct navigations as early as possible.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PWTimeout
from playwright.sync_api import sync_playwright

from agent.netguard import Allowlist, FilteringProxy

ELEMENT_JS = r"""
() => {
  document.querySelectorAll('[data-agent-idx]').forEach(e => e.removeAttribute('data-agent-idx'));
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const sel = 'a[href], button, input, select, textarea, [role=button], [role=link], [role=checkbox], [role=radio], [role=tab], [onclick]';
  const out = [];
  for (const el of document.querySelectorAll(sel)) {
    if (out.length >= 120) break;
    if (el.closest('[hidden],[aria-hidden="true"]')) continue;
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (tag === 'input' && type === 'hidden') continue;
    const cs = getComputedStyle(el), r = el.getBoundingClientRect();
    if (cs.display === 'none' || cs.visibility === 'hidden' || r.width < 2 || r.height < 2) continue;
    if (el.disabled) continue;
    const forLabel = (el.labels && el.labels.length) ? clean(el.labels[0].innerText) : '';
    let label;
    if (tag === 'select') {
      // never innerText for a select: that is every option run together
      label = clean(el.getAttribute('aria-label')) || forLabel || clean(el.getAttribute('name'));
    } else {
      label = clean(el.getAttribute('aria-label')) || forLabel || clean(el.innerText);
    }
    if (tag === 'input' && (type === 'submit' || type === 'button')) label = clean(el.value) || label;
    label = label || clean(el.getAttribute('placeholder')) || clean(el.getAttribute('title'))
            || clean(el.getAttribute('alt')) || clean(el.getAttribute('name'));
    const i = out.length;
    el.setAttribute('data-agent-idx', String(i));
    const item = {i, tag, type, label: label.slice(0, 100)};
    if (tag === 'a') item.href = (el.getAttribute('href') || '').slice(0, 120);
    if (tag === 'input' || tag === 'textarea') item.value = (el.value || '').slice(0, 60);
    if (tag === 'input' && (type === 'checkbox' || type === 'radio')) item.checked = el.checked;
    if (tag === 'select') {
      item.options = Array.from(el.options).slice(0, 20).map(o => clean(o.text));
      item.selected = el.selectedIndex >= 0 ? clean(el.options[el.selectedIndex].text) : '';
    }
    if (tag === 'input' || tag === 'textarea' || tag === 'select') {
      item.single_field_form = !!(el.form && el.form.querySelectorAll(
        'input:not([type=hidden]):not([type=submit]):not([type=button]):not([type=checkbox]):not([type=radio]), textarea, select').length === 1);
    }
    out.push(item);
  }
  return out;
}
"""


@dataclass
class Observation:
    url: str
    title: str
    text: str              # visible text (capped); used for grounding and for the prompt
    elements: list[dict]
    state_hash: str        # identifies the page state: text plus field values and selections

    @property
    def valid_indices(self) -> set[int]:
        return {e["i"] for e in self.elements}


@dataclass
class ActionResult:
    result: str
    error: str | None = None
    blocked: bool = False
    blocked_requests: list[dict] = field(default_factory=list)


class Browser:
    def __init__(self, allow: Allowlist, out_dir: Path, headless: bool = True):
        self.allow = allow
        self.out_dir = Path(out_dir)
        self.headless = headless
        self.proxy = FilteringProxy(allow)
        self._nav_blocked = False
        self._pending_popups: list = []
        self._trail: list[str] = []      # good pages in visit order
        self._history_dirty = False      # a refused navigation left an error page in browser history

    @property
    def last_good_url(self) -> str:
        return self._trail[-1] if self._trail else "about:blank"

    @last_good_url.setter
    def last_good_url(self, url: str) -> None:
        if not self._trail or self._trail[-1] != url:
            self._trail.append(url)

    # lifecycle -----------------------------------------------------------
    def __enter__(self):
        self.proxy.start()
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(
            headless=self.headless,
            # Chromium exempts localhost from proxies by default; undo that so local targets are filtered too.
            args=["--proxy-bypass-list=<-loopback>", "--disable-features=DnsOverHttps"],
            proxy={"server": self.proxy.url},
        )
        self._ctx = self._browser.new_context(
            viewport={"width": 1280, "height": 900},
            service_workers="block",
            accept_downloads=False,
            locale="en-US",
        )
        self._ctx.route("**/*", self._route)
        self.page = self._ctx.new_page()
        self.page.set_default_timeout(8000)
        self._ctx.on("page", self._on_popup)  # registered after the first tab, which is not a popup
        return self

    def __exit__(self, *exc):
        for closer in (lambda: self._browser.close(), lambda: self._pw.stop(), self.proxy.stop):
            try:
                closer()
            except Exception:
                pass
        return False

    # network ---------------------------------------------------------------
    def _route(self, route, request):
        if self.allow.url_allowed(request.url):
            route.continue_()
            return
        try:  # reading request.frame can fail for a new tab's first navigation
            is_main_nav = request.is_navigation_request() and request.frame == self.page.main_frame
        except Exception:
            is_main_nav = False
        if is_main_nav:
            self._nav_blocked = True
        route.abort("blockedbyclient")

    def _on_popup(self, page):
        self._pending_popups.append(page)

    def _adopt_popups(self) -> None:
        """New tabs (target=_blank, window.open): adopt one that lands on an allowed page, close the rest."""
        pending, self._pending_popups = self._pending_popups, []
        for pop in pending:
            if pop is self.page:
                continue
            try:
                pop.wait_for_url(lambda u: u != "about:blank", timeout=4000)
            except PlaywrightError:
                pass  # never navigated: treat as nothing to adopt
            url = pop.url
            if url == "about:blank":
                pop.close()
            elif self.allow.url_allowed(url) and not url.startswith("chrome-error"):
                try:
                    pop.wait_for_load_state("domcontentloaded", timeout=4000)
                except PlaywrightError:
                    pass
                self.page = pop
            else:
                self._nav_blocked = True  # a refused popup counts as a blocked navigation
                pop.close()

    # observation -----------------------------------------------------------
    def observe(self) -> Observation:
        page = self.page
        try:
            title = page.title()
            text = page.evaluate("() => (document.body ? document.body.innerText : '')") or ""
            elements = page.evaluate(ELEMENT_JS)
        except PlaywrightError:
            title, text, elements = "", "", []
        text = text[:40000]
        state = json.dumps([text, [(e.get("value"), e.get("selected"), e.get("checked")) for e in elements]])
        return Observation(url=page.url, title=title, text=text, elements=elements,
                           state_hash=hashlib.sha1(state.encode()).hexdigest()[:12])

    def screenshot(self, rel_path: str) -> str:
        path = self.out_dir / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.page.screenshot(path=str(path), type="jpeg", quality=70, timeout=10000)
        except PlaywrightError:
            self.page.screenshot(path=str(path), type="jpeg", quality=70, timeout=10000, animations="disabled")
        return rel_path

    # actions -----------------------------------------------------------------
    def _locate(self, index: int):
        loc = self.page.locator(f'[data-agent-idx="{index}"]')
        if loc.count() == 0:
            raise LookupError(f"element [{index}] is no longer on the page; read the new element list")
        return loc.first

    def _settle(self):
        try:
            self.page.wait_for_load_state("domcontentloaded", timeout=5000)
        except PWTimeout:
            pass
        self.page.wait_for_timeout(250)

    @staticmethod
    def _single_field(obs: Observation, index: int) -> bool:
        el = next((e for e in obs.elements if e["i"] == index), None)
        return bool(el and el.get("single_field_form"))

    def execute(self, action: dict, obs: Observation) -> ActionResult:
        name = action["action"]
        self.proxy.take_blocked()  # discard entries from earlier actions
        self._nav_blocked = False
        try:
            if name == "click":
                self._locate(action["index"]).click(timeout=5000)
                self._settle()
                result = "clicked"
            elif name == "type":
                loc = self._locate(action["index"])
                loc.fill(action["text"], timeout=5000)
                submit = action.get("submit")
                if submit is None:  # default: submit only when the form has one text field
                    submit = self._single_field(obs, action["index"])
                if submit:
                    loc.press("Enter", timeout=5000)
                    self._settle()
                    result = f"typed {action['text']!r} and submitted"
                else:
                    result = f"typed {action['text']!r}"
            elif name == "select":
                loc = self._locate(action["index"])
                options = loc.evaluate(
                    "el => el.tagName === 'SELECT' ? Array.from(el.options).map(o => [o.text.trim(), o.value]) : null")
                if options is None:
                    raise ValueError(f"element [{action['index']}] is not a dropdown")
                wanted = action["text"].strip().lower()
                match = [value for text, value in options if text.lower() == wanted or value.lower() == wanted]
                if not match:
                    labels = " | ".join(f'"{text}"' for text, _ in options)
                    raise ValueError(f"no option named {action['text']!r}; the options are {labels}")
                loc.select_option(value=match[0], timeout=5000)
                self._settle()
                result = f"selected {action['text']!r}"
            elif name == "goto":
                url = urljoin(obs.url, action["url"])
                if not self.allow.url_allowed(url):
                    return self._refused(url)
                self.page.goto(url, wait_until="domcontentloaded", timeout=15000)
                result = "navigated"
            elif name == "back" and self._history_dirty:
                # Browser history now contains error pages, so use our own list of good pages.
                if len(self._trail) < 2:
                    return ActionResult("no earlier page in history", error="there is no earlier page to go back to")
                self._trail.pop()
                self.page.goto(self.last_good_url, wait_until="domcontentloaded", timeout=10000)
                result = "went back"
            elif name == "back":
                resp = self.page.go_back(wait_until="domcontentloaded", timeout=10000)
                if resp is None and self.page.url == obs.url:
                    return ActionResult("no earlier page in history", error="there is no earlier page to go back to")
                if len(self._trail) > 1 and self.allow.url_allowed(self.page.url):
                    self._trail.pop()  # keep our list of good pages in step with browser history
                result = "went back"
            else:
                return ActionResult("no browser action")
        except (LookupError, ValueError) as exc:
            return ActionResult(f"failed: {exc}", error=str(exc), blocked_requests=self.proxy.take_blocked())
        except PWTimeout as exc:
            self._adopt_popups()
            return self._finish(f"timed out: {str(exc).splitlines()[0][:160]}", error="action timed out")
        except PlaywrightError as exc:
            self._adopt_popups()
            return self._finish(f"browser error: {str(exc).splitlines()[0][:160]}", error="browser error")
        self._adopt_popups()
        return self._finish(result)

    def _refused(self, url: str) -> ActionResult:
        self.proxy.record_blocked(url, "host not on allowlist")
        return ActionResult(f"refused: {url} is not on the allowlist", blocked=True,
                            blocked_requests=self.proxy.take_blocked())

    def _restore(self, attempts: int = 3) -> bool:
        """Go back to the last good page. Chrome's error page for a refused navigation can commit
        after our goto and replace it, so check where we really are and try again."""
        for _ in range(attempts):
            self.page.wait_for_timeout(250)
            try:
                self.page.goto(self.last_good_url, wait_until="domcontentloaded", timeout=10000)
            except PlaywrightError:
                continue
            self.page.wait_for_timeout(250)
            if not self.page.url.startswith("chrome-error"):
                return True
        return False

    def _finish(self, result: str, error: str | None = None) -> ActionResult:
        """After any action: if the page ended on a blocked/error page, restore the last good URL."""
        blocked_requests = self.proxy.take_blocked()
        landed_on_block = self._nav_blocked or not self.allow.url_allowed(self.page.url) \
            or self.page.url.startswith("chrome-error")
        blocked = False
        if landed_on_block:
            blocked = True
            self._history_dirty = True
            outcome = "the last good page was restored" if self._restore() else "restoring the last good page failed"
            result = f"{result}; navigation was refused by the allowlist and {outcome}"
            error = error or "navigation refused by allowlist"
        elif self.allow.url_allowed(self.page.url):
            self.last_good_url = self.page.url
        return ActionResult(result, error=error, blocked=blocked, blocked_requests=blocked_requests)
