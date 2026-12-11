"""Run against compose.test.yml: uv run python tests/integration/browser_check.py."""

import json
import re
import time
from pathlib import Path

import httpx
from playwright.sync_api import Locator, Page, Request, Route, expect, sync_playwright

# An answer is being written: the header's Stop, or the composer's while it is shown.
STOPPABLE = (
    "!document.querySelector('.ai-stop').hidden"
    " || document.querySelector('.ai-follow-up').dataset.busy === 'true'"
)


def main() -> None:
    output = Path("artifacts")
    output.mkdir(exist_ok=True)
    deadline = time.monotonic() + 30
    while True:
        try:
            if httpx.get("http://127.0.0.1:8899/healthz", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError("Test SearXNG did not become ready on port 8899")
        time.sleep(0.2)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 1000})
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        # A stalled catalog must not block the default overview.
        pending_catalog: list[Route] = []
        page.route("**/ai-overview/models", lambda route: pending_catalog.append(route))
        page.goto("http://127.0.0.1:8899/search?q=why+is+the+sky+blue%3F")
        panel = page.locator(".ai-overview")
        expect(panel).to_be_visible()
        expect(panel.locator(".ai-status")).to_have_text("", timeout=20000)
        assert len(pending_catalog) == 1
        expect(panel.get_by_label("Overview model")).to_be_disabled()
        pending_catalog.pop().continue_()
        page.unroute("**/ai-overview/models")
        expect(panel.get_by_label("Overview model")).to_be_enabled()
        expect(panel.locator(".ai-answer a")).to_have_count(2)
        expect(panel.locator("h2")).to_have_text("AI Summary")
        expect(panel.locator(".ai-provenance")).to_have_text("Based on search snippets")
        expect(panel.locator(".ai-provenance")).to_be_hidden()
        expect(panel.locator(".ai-more")).to_be_hidden()
        expect(panel.locator(".ai-follow-up")).to_be_visible()
        panel.get_by_role("button", name="Copy answer").focus()
        page.keyboard.press("Escape")
        expect(panel.get_by_role("button", name="Copy answer")).to_be_focused()
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        panel.get_by_role("button", name="Copy answer").click()
        expect(panel.locator(".ai-copy-status")).to_have_text("Answer copied.")
        # Copying confirms on the button itself, then settles back.
        expect(panel.locator(".ai-copy")).to_have_attribute("data-copied", "true")
        expect(panel.locator(".ai-copy .ai-copied-icon")).to_have_css("opacity", "1")
        expect(panel.locator(".ai-copy")).not_to_have_attribute("data-copied", "true")
        assert "[1]" in page.evaluate("navigator.clipboard.readText()")
        expect(page.locator("#urls .result")).to_have_count(2)
        panel.locator(".ai-answer a").first.click()
        expect(panel.locator(".ai-sources").first).to_have_attribute("open", "")
        expect(panel.locator(".ai-sources .ai-provenance").first).to_be_visible()
        expect(panel.locator(".ai-sources li").first).to_be_focused()
        expect(panel.locator(".ai-sources li p").first).not_to_be_empty()
        panel.locator(".ai-sources summary").first.click()
        first_href = panel.locator(".ai-answer a").first.get_attribute("href")
        composer = panel.get_by_role("textbox", name="Ask a follow-up")
        expect(panel.get_by_role("button", name="Ask", exact=True)).to_be_disabled()
        composer.fill("Why is sunset different?")
        composer.press("Enter")
        expect(composer).to_have_value("")
        expect(panel.locator(".ai-question")).to_have_text("Why is sunset different?")
        expect(panel.locator(".ai-answer")).to_have_count(2)
        expect(panel.locator(".ai-status")).to_have_text("", timeout=20000)
        expect(panel.locator(".ai-follow-up")).to_be_visible()
        expect(composer).to_be_focused()
        expect(panel.get_by_role("button", name="Copy conversation")).to_be_enabled()
        assert panel.locator(".ai-answer a").first.get_attribute("href") == first_href
        panel.get_by_role("button", name="Show less", exact=True).click()
        expect(panel.locator(".ai-turns > article").nth(1)).to_be_hidden()
        panel.get_by_role("button", name="Show conversation", exact=True).click()
        expect(panel.locator(".ai-turns > article").nth(1)).to_be_visible()
        expect(panel.locator(".ai-answer")).to_have_count(2)
        picker = panel.get_by_label("Overview model")
        expect(picker).to_be_hidden()
        panel.get_by_role("button", name="Summary settings", exact=True).click()
        expect(picker).to_be_visible()
        expect(picker).to_be_enabled()
        target = picker.locator("option", has_text="go-fixture / glm-5.2").get_attribute("value")
        assert target is not None
        expect(panel.locator(".ai-options")).to_be_focused()
        expect(panel.locator(".ai-apply-model")).to_be_hidden()
        picker.select_option(target)
        expect(panel.locator(".ai-regenerate")).to_be_hidden()
        page.keyboard.press("Escape")
        expect(panel.get_by_role("button", name="Summary settings")).to_be_focused()
        panel.get_by_role("button", name="Summary settings").click()
        expect(picker.locator("option:checked")).to_have_text("fixture / fixture")
        expect(panel.locator(".ai-apply-model")).to_be_hidden()
        panel.get_by_role("button", name="Close settings").click()
        expect(panel.get_by_role("button", name="Summary settings")).to_be_focused()
        panel.get_by_role("button", name="Summary settings").click()
        panel.locator(".ai-regenerate").focus()
        page.keyboard.press("Tab")
        expect(panel.locator(".ai-options")).to_be_hidden()
        panel.get_by_role("button", name="Summary settings").click()
        panel.locator("h2").click()
        expect(panel.locator(".ai-options")).to_be_hidden()
        panel.get_by_role("button", name="Summary settings").click()
        picker.select_option(target)
        expect(panel.locator(".ai-answer")).to_have_count(2)
        panel.get_by_role("button", name="Apply and regenerate", exact=True).click()
        expect(panel.locator(".ai-answer")).to_have_count(1)
        expect(panel.locator(".ai-status")).to_have_text("", timeout=20000)
        expect(picker.locator("option:checked")).to_have_text("go-fixture / glm-5.2")
        expect(picker).to_be_hidden()
        expect(picker.locator("option", has_text="unknown-model")).not_to_have_attribute(
            "disabled", ""
        )
        page.reload()
        expect(panel.locator(".ai-status")).to_have_text("", timeout=20000)
        expect(picker.locator("option:checked")).to_have_text("go-fixture / glm-5.2")
        # The model's thinking levels: choosing one restarts with it, and it is remembered.
        panel.get_by_role("button", name="Summary settings").click()
        thinking = panel.get_by_role("group", name="Thinking")
        expect(thinking.locator("label")).to_have_text(["Default", "Off", "Low", "Medium", "High"])
        expect(thinking.get_by_role("radio", name="Default")).to_be_checked()
        thinking.get_by_role("radio", name="Off").check()
        with page.expect_request(lambda request: request.url.endswith("/select")) as chosen:
            panel.get_by_role("button", name="Apply and regenerate", exact=True).click()
        assert json.loads(chosen.value.post_data or "{}")["thinking"] == "off"
        expect(panel.locator(".ai-status")).to_have_text("", timeout=20000)
        expect(panel.locator(".ai-current-model")).to_have_text(
            "Answering with glm-5.2, thinking off."
        )
        page.reload()
        expect(panel.locator(".ai-status")).to_have_text("", timeout=20000)
        expect(panel.locator(".ai-current-model")).to_have_text(
            "Answering with glm-5.2, thinking off."
        )
        page.screenshot(path=str(output / "overview-desktop.png"), full_page=True)
        # Collapsing glides like Show full answer: the panel's height eases down with
        # the content clipped inside it, and the content is hidden once it is shut.
        folding = panel.evaluate("""async panel => {
          const before = panel.getBoundingClientRect().height;
          panel.querySelector('.ai-collapse').click();
          const animation = panel.getAnimations().find(a => a.effect.getKeyframes()[0].height);
          animation.pause();
          animation.currentTime = 130;
          const middle = panel.getBoundingClientRect().height;
          const contentShown = !panel.querySelector('.ai-content').hidden;
          const previewShown = !panel.querySelector('.ai-collapsed-preview').hidden;
          animation.finish();
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          return {before, middle, after: panel.getBoundingClientRect().height, contentShown, previewShown};
        }""")
        assert folding["before"] > folding["middle"] > folding["after"], folding
        # The preview line comes in while the panel closes, not after it.
        assert folding["contentShown"] and folding["previewShown"], folding
        expect(panel.locator(".ai-content")).to_be_hidden()
        expect(panel.locator(".ai-collapsed-preview")).to_contain_text("sky")
        # The preview is prose, without the answer's citation numbers.
        expect(panel.locator(".ai-collapsed-preview")).not_to_contain_text("[")
        panel.get_by_role("button", name="Summary settings").click()
        expect(panel.locator(".ai-content")).to_be_hidden()
        page.keyboard.press("Escape")
        expect(panel.locator(".ai-options")).to_be_hidden()
        panel.get_by_role("button", name="Expand overview").click()

        page.set_viewport_size({"width": 390, "height": 844})
        page.screenshot(path=str(output / "overview-mobile.png"), full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.emulate_media(color_scheme="dark")
        page.screenshot(path=str(output / "overview-dark.png"), full_page=True)
        page.emulate_media(color_scheme="light")
        panel.get_by_role("button", name="Summary settings").click()
        # On a phone the sheet spans the panel rather than leaving a sliver beside it.
        expect(panel.locator(".ai-options")).to_have_css("opacity", "1")
        sheet = panel.locator(".ai-options").bounding_box()
        box = panel.bounding_box()
        assert sheet and box and abs(sheet["width"] - box["width"]) < 1, (sheet, box)
        page.screenshot(path=str(output / "overview-settings-mobile.png"), full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.keyboard.press("Escape")
        panel.get_by_role("button", name="Summary settings").click()
        with page.expect_request(lambda request: request.url.endswith("/stream")) as regen:
            panel.get_by_role("button", name="Regenerate overview").click()
        # Regenerate bypasses the answer cache for this browser.
        client = page.evaluate("localStorage.getItem('searxng-ai-overview-client')")
        body = regen.value.post_data_json or {}
        assert body.get("fresh") is True and body.get("client") == client
        expect(panel.locator(".ai-status")).to_have_text("", timeout=20000)
        expect(panel.locator(".ai-answer")).to_have_count(1)
        expect(panel.locator(".ai-follow-up")).to_be_visible()
        expect(panel.locator(".ai-more")).to_be_hidden()

        # A failed model selection keeps the existing answer and reports the error.
        page.route(
            "**/ai-overview/select",
            lambda route: route.fulfill(
                status=503,
                content_type="application/json",
                body='{"message":"Model settings are temporarily unavailable."}',
            ),
        )
        panel.get_by_role("button", name="Summary settings").click()
        panel.get_by_role("button", name="Regenerate overview").click()
        expect(panel.locator(".ai-status")).to_contain_text("temporarily unavailable")
        expect(panel.locator(".ai-answer")).to_have_count(1)
        panel.get_by_role("button", name="Summary settings").click()
        previous = picker.input_value()
        other = picker.locator("option", has_text="fixture / fixture").get_attribute("value")
        assert other is not None
        picker.select_option(other)
        panel.get_by_role("button", name="Apply and regenerate").click()
        expect(panel.locator(".ai-model-status")).to_contain_text("temporarily unavailable")
        expect(panel.locator(".ai-options")).to_be_visible()
        expect(picker).to_have_value(other)
        expect(panel.locator(".ai-answer")).to_have_count(1)
        expect(panel.locator(".ai-apply-model")).to_be_enabled()
        page.keyboard.press("Escape")
        panel.get_by_role("button", name="Summary settings").click()
        expect(picker).to_have_value(previous)
        page.keyboard.press("Escape")
        page.unroute("**/ai-overview/select")

        # Model text is always text, and unknown citation IDs never become links.
        assert page.evaluate("""async () => {
          const {renderCitations} = await import('/ai-overview/static/overview.js');
          const box = document.createElement('div');
          renderCitations(box, '<img src=x onerror=alert(1)> [1] [99]',
            [{id:1, url:'https://example.com', title:'Source'}]);
          return box.querySelectorAll('img').length === 0 &&
            box.querySelectorAll('a').length === 1 && box.textContent.includes('[99]');
        }""")

        page.goto("http://127.0.0.1:8899/search?q=why+is+the+sky+blue")
        expect(page.locator(".ai-overview")).to_have_count(0)
        page.goto("http://127.0.0.1:8899/search?q=empty%3F")
        expect(page.locator(".ai-status")).to_contain_text(
            "not enough search snippets", timeout=15000
        )
        page.goto("http://127.0.0.1:8899/search?q=fail-stream%3F")
        expect(page.locator(".ai-status")).to_contain_text("usage limit", timeout=15000)
        expect(page.get_by_role("button", name="Retry")).to_be_visible()
        # A failure is marked as one, and sources for an answer never written stay away.
        expect(page.locator(".ai-status")).to_have_attribute("data-tone", "error")
        expect(page.locator(".ai-sources")).to_be_hidden()

        page.goto("http://127.0.0.1:8899/search?q=slow-stream%3F")
        expect(page.locator(".ai-answer")).to_contain_text("sky", timeout=15000)
        # Streamed text fades in, and the mark in the title turns while it does.
        assert page.locator(".ai-answer .ai-fresh").count() > 0
        assert (
            page.locator(".ai-sparkle").evaluate("el => getComputedStyle(el).animationName")
            == "ai-sparkle-turn, ai-sparkle-breathe"
        )
        # The mark turns about the star's centre: it is drawn, not a font's glyph, and
        # the drawing fills the turning box, so a quarter turn looks the same.
        mark = page.locator(".ai-sparkle").evaluate(
            """el => { el.style.animation = 'none'; const box = el.getBoundingClientRect();
              const art = el.querySelector('svg').getBoundingClientRect(); el.style.animation = '';
              return {text: el.textContent.trim(), viewBox: el.querySelector('svg').getAttribute('viewBox'),
                      offset: Math.max(...['x', 'y', 'width', 'height'].map(k => Math.abs(box[k] - art[k])))}; }"""
        )
        assert (
            mark["text"] == "" and mark["viewBox"] == "-12 -12 24 24" and mark["offset"] < 0.01
        ), mark
        page.get_by_role("button", name="Stop generating", exact=True).click()
        # Stopped, the mark finishes its breath and quarter turn rather than snapping.
        page.wait_for_function(
            "document.querySelector('.ai-sparkle').hasAttribute('data-settling')", polling="raf"
        )
        settling = page.locator(".ai-sparkle").evaluate(
            "el => el.getAnimations().map(a => [a.animationName, a.effect.getTiming().iterations])"
        )
        assert settling and all(count != float("inf") for _, count in settling), settling
        expect(page.locator(".ai-status")).to_have_text("Stopped. This answer is incomplete.")
        expect(page.get_by_role("button", name="Retry")).to_be_visible()
        # Stopping is not an error; what happened sits under the partial answer, once.
        expect(page.locator(".ai-turns > article .ai-answer + .ai-status")).to_be_visible()
        expect(page.locator(".ai-status")).to_have_attribute("data-tone", "stopped")
        expect(page.locator(".ai-turns > article .ai-retry")).to_be_visible()
        expect(page.locator(".ai-sparkle")).to_have_css("animation-name", "none", timeout=3000)
        # Selection and its restart reserve one operation, even if Retry is dispatched
        # programmatically while the selection response is delayed.
        pending_selection: list[Route] = []
        pending_generation: list[Route] = []
        page.route("**/ai-overview/select", lambda route: pending_selection.append(route))
        page.route("**/ai-overview/stream", lambda route: pending_generation.append(route))
        panel.get_by_role("button", name="Summary settings").click()
        expect(picker).to_be_enabled()
        target = picker.locator("option", has_text="fixture / fixture").get_attribute("value")
        assert target is not None
        picker.select_option(target)
        with page.expect_request(lambda request: request.url.endswith("/select")):
            panel.get_by_role("button", name="Apply and regenerate").click()
        expect(panel.get_by_role("button", name="Retry")).to_be_disabled()
        panel.locator(".ai-retry").evaluate(
            "button => button.dispatchEvent(new MouseEvent('click'))"
        )
        assert not pending_generation
        assert len(pending_selection) == 1
        pending_selection.pop().fulfill(
            content_type="application/json", body='{"token":"selected-search"}'
        )
        expect(panel).to_have_attribute("data-loading", "true")
        # Flush browser tasks before inspecting the routed generation request.
        page.wait_for_function(STOPPABLE)
        assert len(pending_generation) == 1
        generation = pending_generation.pop()
        assert generation.request.post_data_json == {"token": "selected-search", "client": client}
        generation.fulfill(
            content_type="text/event-stream",
            body='event: text_delta\ndata: {"text":"Selected model answer"}\n\n'
            'event: done\ndata: {"token":"selected-continuation","can_follow_up":true}\n\n',
        )
        expect(panel.locator(".ai-status")).to_have_text("")
        expect(panel.locator(".ai-answer")).to_have_count(1)
        expect(panel.locator(".ai-answer")).to_have_text("Selected model answer")
        expect(panel.locator(".ai-more")).to_be_hidden()
        expect(panel.locator(".ai-follow-up")).to_be_visible()
        with page.expect_request(lambda request: request.url.endswith("/stream")):
            panel.get_by_role("textbox", name="Ask a follow-up").fill("Why?")
            panel.get_by_role("button", name="Ask", exact=True).click()
        # While the follow-up streams, the composer's button stops it, and it is the
        # only Stop: the header's slot stays quiet.
        expect(
            panel.locator(".ai-follow-up").get_by_role("button", name="Stop generating")
        ).to_be_visible()
        expect(panel.get_by_role("button", name="Stop generating")).to_have_count(1)
        expect(panel.locator(".ai-header-actions .ai-stop")).to_be_hidden()
        expect(panel.locator(".ai-copy")).to_be_disabled()
        assert len(pending_generation) == 1
        followup = pending_generation.pop()
        assert followup.request.post_data_json == {
            "token": "selected-continuation",
            "question": "Why?",
            "client": client,
        }
        followup.fulfill(
            content_type="text/event-stream",
            body='event: done\ndata: {"token":"next","can_follow_up":true}\n\n',
        )
        expect(panel.locator(".ai-status")).to_have_text("")
        # A follow-up's failure, and its Retry, sit under that turn's partial answer.
        sources = {
            "sources": [
                {
                    "id": 1,
                    "url": "https://example.org/sunset",
                    "title": "Sunset colors",
                    "snippet": "Longer paths scatter blue.",
                }
            ]
        }

        def ask(question: str) -> Route:
            with page.expect_request(lambda request: request.url.endswith("/stream")):
                composer = panel.get_by_role("textbox", name="Ask a follow-up")
                composer.fill(question)
                composer.press("Enter")
            page.wait_for_function(STOPPABLE)
            return pending_generation.pop()

        def sse(*events: tuple[str, object]) -> str:
            return "".join(f"event: {name}\ndata: {json.dumps(data)}\n\n" for name, data in events)

        ask("And at sunset?").fulfill(
            content_type="text/event-stream",
            body=sse(
                ("sources", sources),
                ("text_delta", {"text": "Light crosses more air. [1]"}),
                ("done", {"token": "sunset", "can_follow_up": True}),
            ),
        )
        expect(panel.locator(".ai-status")).to_have_text("")
        ask("Why orange?").fulfill(
            content_type="text/event-stream",
            body=sse(
                ("sources", sources),
                ("text_delta", {"text": "Blue scatters out along"}),
                ("error", {"code": "interrupted", "message": "The connection ended early."}),
            ),
        )
        failed = panel.locator(".ai-turns > article").last
        expect(failed.locator(".ai-status")).to_have_text("The connection ended early.")
        expect(failed.get_by_role("button", name="Retry")).to_be_visible()
        expect(failed.locator(".ai-status")).to_have_attribute("data-tone", "error")
        with page.expect_request(lambda request: request.url.endswith("/stream")):
            failed.get_by_role("button", name="Retry").click()
        page.wait_for_function(STOPPABLE)
        pending_generation.pop().fulfill(
            content_type="text/event-stream",
            body=sse(
                ("sources", sources),
                ("text_delta", {"text": "Blue scatters out along the longer path. [1]"}),
                ("done", {"token": "orange", "can_follow_up": True}),
            ),
        )
        expect(panel.locator(".ai-status")).to_have_text("")
        expect(panel.locator(".ai-turns > article")).to_have_count(4)
        # Reused evidence says so instead of repeating the same sites.
        expect(panel.locator(".ai-sources summary span").last).to_have_text("Same as above")
        page.unroute("**/ai-overview/select")
        page.unroute("**/ai-overview/stream")
        # Long answers disclose on demand and on keyboard focus into citations.
        long_answer = "Air scatters blue light more strongly than red light. " * 20 + "[1]"
        stream = "".join(
            f"event: {name}\ndata: {json.dumps(data)}\n\n"
            for name, data in [
                (
                    "sources",
                    {
                        "sources": [
                            {
                                "id": 1,
                                "url": "https://example.org/sky",
                                "title": "Why the sky is blue",
                                "snippet": "Blue light scatters.",
                            }
                        ]
                    },
                ),
                ("text_delta", {"text": long_answer}),
                ("done", {"token": "fixture", "can_follow_up": True}),
            ]
        )
        page.route(
            "**/ai-overview/stream",
            lambda route: route.fulfill(
                content_type="text/event-stream",
                body=stream,
            ),
        )
        page.goto("http://127.0.0.1:8899/search?q=long-answer%3F")
        expect(panel.locator(".ai-status")).to_have_text("", timeout=20000)
        expect(panel.get_by_role("button", name="Show full answer", exact=True)).to_be_visible()
        expect(panel.locator(".ai-follow-up")).to_be_hidden()
        answer = panel.locator(".ai-answer")
        assert answer.evaluate("el => el.scrollHeight > el.clientHeight")
        # Measure a paused midpoint: expansion must interpolate without moving the top.
        page.emulate_media(reduced_motion="no-preference")
        dimensions = panel.evaluate("""panel => {
          const turns = panel.querySelector('.ai-turns');
          const before = turns.getBoundingClientRect();
          panel.querySelector('.ai-more').click();
          const animation = turns.getAnimations()[0];
          animation.pause();
          animation.currentTime = 130;
          const middle = turns.getBoundingClientRect();
          return {before: before.height, middle: middle.height,
            full: turns.scrollHeight, topBefore: before.top, topAfter: middle.top};
        }""")
        assert dimensions["before"] < dimensions["middle"] < dimensions["full"]
        assert abs(dimensions["topBefore"] - dimensions["topAfter"]) < 1
        page.screenshot(path=str(output / "overview-expanding.png"), full_page=True)
        panel.locator(".ai-turns").evaluate("el => el.getAnimations()[0].finish()")
        expect(panel.locator(".ai-follow-up")).to_be_visible()
        assert answer.evaluate("el => el.scrollHeight <= el.clientHeight + 1")
        # Rapid reversal leaves one animation and settles at the intended size.
        panel.evaluate("""panel => {
          const button = panel.querySelector('.ai-more');
          button.click(); button.click(); button.click();
        }""")
        expect(panel).to_have_attribute("data-expanded", "false")
        panel.locator(".ai-turns").evaluate(
            "async el => { await Promise.all(el.getAnimations().map(a => a.finished)); }"
        )
        assert answer.evaluate("el => el.scrollHeight > el.clientHeight")
        answer.locator("a").focus()
        expect(panel).to_have_attribute("data-expanded", "false")
        expect(panel.locator(".ai-follow-up")).to_be_hidden()
        assert answer.evaluate("el => el.scrollHeight <= el.clientHeight + 1")
        page.set_viewport_size({"width": 320, "height": 740})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        page.emulate_media(reduced_motion="reduce")
        panel.get_by_role("button", name="Show full answer", exact=True).click()
        assert panel.locator(".ai-turns").evaluate("el => el.getAnimations().length") == 0
        panel.get_by_role("button", name="Show less", exact=True).click()
        expect(panel.locator(".ai-follow-up")).to_be_hidden()
        panel.get_by_role("button", name="Summary settings").click()
        # Reduced motion keeps a short fade, without the scale and slide.
        motion = panel.locator(".ai-options").evaluate(
            "el => [getComputedStyle(el).transitionProperty, getComputedStyle(el).scale]"
        )
        assert motion == ["opacity, display", "none"], motion
        page.keyboard.press("Escape")
        expect(panel.get_by_role("button", name="Summary settings")).to_be_focused()
        # With motion allowed, the sheet eases in from its toggle and out again.
        page.emulate_media(reduced_motion="no-preference")
        panel.get_by_role("button", name="Summary settings").click()
        assert "opacity" in panel.locator(".ai-options").evaluate(
            "el => getComputedStyle(el).transitionProperty"
        )
        expect(panel.locator(".ai-options")).to_have_css("opacity", "1")
        page.keyboard.press("Escape")
        expect(panel.locator(".ai-options")).to_be_hidden()
        page.emulate_media(reduced_motion="reduce")
        # The preview keeps the answer's paragraphs and fades out where it is cut,
        # instead of flattening them into one run of text.
        paragraph_answer = "First line.\nSecond line.\nThird line.\n\n" + long_answer
        page.unroute("**/ai-overview/stream")
        paragraph_stream = (
            "event: text_delta\ndata: "
            + json.dumps({"text": paragraph_answer})
            + '\n\nevent: done\ndata: {"token":"fixture","can_follow_up":true}\n\n'
        )
        page.route(
            "**/ai-overview/stream",
            lambda route: route.fulfill(content_type="text/event-stream", body=paragraph_stream),
        )
        page.goto("http://127.0.0.1:8899/search?q=paragraph+wrapping%3F")
        expect(panel.locator(".ai-status")).to_have_text("")
        answer = panel.locator(".ai-answer")
        for width in [320, 390, 1280]:
            page.set_viewport_size({"width": width, "height": 900})
            expect(panel).to_have_attribute("data-clipped", "true")
            preview = answer.evaluate("""answer => {
              const style = getComputedStyle(answer);
              const lines = Number(getComputedStyle(answer.closest('.ai-overview'))
                .getPropertyValue('--ai-preview-lines'));
              return {lines: answer.clientHeight / parseFloat(style.lineHeight), limit: lines,
                clipped: answer.scrollHeight > answer.clientHeight,
                fades: (style.maskImage || style.webkitMaskImage).includes('gradient'),
                paragraph: getComputedStyle(answer.querySelector('p')).display};
            }""")
            assert preview["clipped"] and preview["fades"], preview
            assert abs(preview["lines"] - preview["limit"]) < 0.1, preview
            assert preview["paragraph"] == "block", preview
        panel.get_by_role("button", name="Show full answer", exact=True).click()
        expect(answer).to_have_text(paragraph_answer)
        assert (
            answer.locator("p").first.evaluate("el => getComputedStyle(el).whiteSpace")
            == "pre-wrap"
        )
        assert answer.evaluate("el => getComputedStyle(el).maskImage") == "none"
        panel.get_by_role("button", name="Show less", exact=True).click()
        page.set_viewport_size({"width": 390, "height": 844})
        page.screenshot(path=str(output / "overview-preview-fade.png"), full_page=True)
        # A short answer is shown whole, with nothing to fade or disclose.
        page.unroute("**/ai-overview/stream")
        page.goto("http://127.0.0.1:8899/search?q=why+is+the+sky+blue%3F")
        expect(panel.locator(".ai-status")).to_have_text("", timeout=20000)
        expect(panel).to_have_attribute("data-clipped", "false")
        assert (
            panel.locator(".ai-answer").evaluate("el => getComputedStyle(el).maskImage") == "none"
        )

        # Instant answers and AI Summary must not share one continuous card.
        page.goto("http://127.0.0.1:8899/search?q=stacked+answers%3F")
        cards = page.locator("#answers > .answer")
        expect(cards).to_have_count(2)
        for width, scheme in [(390, "dark"), (1280, "light")]:
            page.set_viewport_size({"width": width, "height": 900})
            page.emulate_media(color_scheme="dark" if scheme == "dark" else "light")
            geometry = page.locator("#answers").evaluate("""group => {
              const cards = [...group.querySelectorAll(':scope > .answer')];
              const first = cards[0].getBoundingClientRect();
              const second = cards[1].getBoundingClientRect();
              return {gap: second.top - first.bottom,
                background: getComputedStyle(group).backgroundColor,
                radii: cards.map(c => getComputedStyle(c).borderRadius)};
            }""")
            assert geometry["gap"] >= 12
            assert geometry["background"] == "rgba(0, 0, 0, 0)"
            assert geometry["radii"] == ["10px", "10px"]
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.screenshot(path=str(output / f"overview-stacked-{scheme}.png"), full_page=True)
        check_chat_mode(page, output)
        check_chat_switch(page)
        check_simple_options(page, output)
        assert not errors, errors
        browser.close()
    print(
        "Browser checks passed: generation, citations, fresh-search follow-up, chat mode, chat switch, mobile, collapse, XSS, activation, empty/error states, cancellation, center alignment, right-to-left."
    )


def check_chat_mode(page: Page, output: Path) -> None:
    """The Chat category swaps results for the conversation and back, in page memory."""
    page.unroute("**/ai-overview/stream")
    page.set_viewport_size({"width": 1280, "height": 900})
    page.emulate_media(color_scheme="light", reduced_motion="reduce")
    tab = page.locator("#ai-chat-tab")
    general = page.locator('#categories_container button[name="category_general"]')
    panel = page.locator(".ai-overview")
    composer = panel.get_by_role("textbox", name="Ask a follow-up")
    results = page.locator("#urls")
    page.goto("http://127.0.0.1:8899/search?q=why+is+the+sky+blue%3F")
    expect(tab).to_be_visible()
    expect(panel.locator(".ai-follow-up")).to_be_visible(timeout=20000)
    expect(tab).to_have_attribute("type", "button")
    expect(tab).to_have_attribute("aria-pressed", "false")
    expect(tab.locator(".category_name")).to_have_text("chat")
    expect(page.locator("#categories_container .category_button")).to_have_count(2)
    page.evaluate("window.chatModeMarker = true")
    searches: list[str] = []

    def record_search(request: Request) -> None:
        if "/search" in request.url:
            searches.append(request.url)

    page.on("request", record_search)
    url = page.url
    page.evaluate("window.scrollTo(0, 120)")
    scroll = page.evaluate("window.scrollY")

    def expect_chat() -> None:
        expect(tab).to_have_attribute("aria-pressed", "true")
        expect(tab).to_have_class("category category_button selected")
        expect(general).not_to_have_class("selected")
        for hidden in ["#urls", "#sidebar", ".search_filters"]:
            expect(page.locator(hidden)).to_be_hidden()
        expect(panel.locator(".ai-more-row")).to_be_hidden()
        expect(panel.locator(".ai-collapse")).to_be_hidden()
        expect(panel.locator(".ai-follow-up")).to_be_visible()

    def expect_results() -> None:
        expect(tab).to_have_attribute("aria-pressed", "false")
        expect(general).to_have_class("category category_button selected")
        expect(results).to_be_visible()
        expect(results.locator(".result")).to_have_count(2)
        expect(page.locator(".search_filters")).to_be_visible()
        assert page.url == url and page.evaluate("window.chatModeMarker") is True

    tab.click()
    expect_chat()
    expect(composer).to_be_focused()
    # Wide screens annotate the thread: the search becomes its first question and
    # each turn's sources sit open beside the answer, lit by the citation in use.
    expect(panel.locator(".ai-chat-query")).to_have_text("why is the sky blue?")
    # Citations name their site for tooltips and screen readers.
    expect(panel.locator('.ai-answer a[data-source-id="1"]').first).to_have_attribute(
        "aria-label", re.compile(r"^Source 1, example\.org: ")
    )
    suggestions = panel.get_by_role("list", name="Ask next")
    expect(suggestions.get_by_role("button")).to_have_text(
        ["Why are clouds white?", "Is the sky blue on Mars?"]
    )
    expect(panel.locator(".ai-sources").first).to_have_attribute("open", "")
    panel.locator('.ai-answer a[data-source-id="1"]').first.hover()
    expect(panel.locator('.ai-sources li[data-source-id="1"]').first).to_have_class("ai-chat-cited")
    page.screenshot(path=str(output / "overview-chat-desktop.png"), full_page=True)
    page.emulate_media(color_scheme="dark")
    page.screenshot(path=str(output / "overview-chat-desktop-dark.png"), full_page=True)
    page.emulate_media(color_scheme="light")
    page.keyboard.press("Escape")
    expect_results()
    assert page.evaluate("window.scrollY") == scroll
    expect(panel.locator(".ai-chat-query")).to_have_count(0)
    expect(panel.locator(".ai-sources").first).not_to_have_attribute("open", "")
    expect(panel.locator(".ai-turns > article")).to_have_count(1)

    # A follow-up asked in chat mode survives the return to results.
    tab.click()
    composer.fill("Why is sunset different?")
    composer.press("Enter")
    expect(panel.locator(".ai-answer")).to_have_count(2)
    expect(panel.locator(".ai-status")).to_have_text("", timeout=20000)
    expect(composer).to_be_focused()
    general.click()
    expect_results()
    expect(panel.locator(".ai-turns > article")).to_have_count(2)
    expect(panel.locator(".ai-turns > article").nth(1)).to_be_visible()
    expect(panel.locator(".ai-chat-suggestions")).to_be_hidden()
    # A non-chat history entry remains only for the page itself.
    assert page.evaluate("history.state?.aiOverviewChat") in (None, False)

    # Back leaves chat mode instead of the page; Forward returns to it.
    tab.click()
    expect_chat()
    page.go_back()
    expect_results()
    page.go_forward()
    expect_chat()
    page.go_back()
    expect_results()

    page.set_viewport_size({"width": 390, "height": 844})
    tab.scroll_into_view_if_needed()
    tab.click()
    expect_chat()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.screenshot(path=str(output / "overview-chat-mobile.png"), full_page=True)
    page.emulate_media(color_scheme="dark")
    page.screenshot(path=str(output / "overview-chat-mobile-dark.png"), full_page=True)
    page.emulate_media(color_scheme="light")
    tab.focus()
    page.keyboard.press("Escape")
    expect_results()
    assert not searches, searches
    page.remove_listener("request", record_search)
    page.reload()
    expect(tab).to_be_visible(timeout=20000)
    expect(tab).to_have_attribute("aria-pressed", "false")
    expect(results).to_be_visible()
    # A suggestion asks itself; a search ending in "??" opens straight into chat.
    tab.click()
    expect(suggestions.get_by_role("button")).to_have_count(2)
    # While chatting, suggestions are written alongside the answer and arrive on its
    # stream; asked questions are left out, and no separate request is made.
    asked: list[Request] = []

    def record_ask(request: Request) -> None:
        if "/ai-overview/" in request.url and request.method == "POST":
            asked.append(request)

    page.on("request", record_ask)
    suggestions.get_by_role("button", name="Why are clouds white?").click()
    expect(panel.locator(".ai-question").last).to_have_text("Why are clouds white?")
    expect(panel.locator(".ai-status")).to_have_text("", timeout=20000)
    expect(suggestions.get_by_role("button")).to_have_text(["Is the sky blue on Mars?"])
    page.remove_listener("request", record_ask)
    assert [request.url.rsplit("/", 1)[-1] for request in asked] == ["stream"]
    assert json.loads(asked[0].post_data or "{}")["suggest"] is True
    with page.expect_request(lambda request: request.url.endswith("/stream")) as opened:
        page.goto("http://127.0.0.1:8899/search?q=why+is+the+sky+blue%3F%3F")
    # Already chatting when the first answer is requested, before the crossfade ends.
    assert json.loads(opened.value.post_data or "{}").get("suggest") is True
    expect(tab).to_have_attribute("aria-pressed", "true", timeout=20000)
    expect(panel.locator(".ai-chat-query")).to_have_text("why is the sky blue?")
    expect(results).to_be_hidden()
    # Opened straight into chat, the first answer is shown whole, never as a preview.
    expect(panel).to_have_attribute("data-expanded", "true")
    # Beside a finished answer, the margin keeps four cited notes and folds the rest;
    # following a folded citation unfolds the list and focuses its note.
    page.set_viewport_size({"width": 1280, "height": 900})
    sources = [
        {"id": i, "url": f"https://example.org/{i}", "title": f"Source {i}", "snippet": "Evidence."}
        for i in range(1, 9)
    ]
    folded = "".join(
        f"event: {name}\ndata: {json.dumps(data)}\n\n"
        for name, data in [
            ("sources", {"sources": sources}),
            ("text_delta", {"text": "Blue [1]. Red [2]. Violet [3]. Dust [4]. Eyes [6]."}),
            ("done", {"token": "fixture", "can_follow_up": True}),
        ]
    )
    page.route(
        "**/ai-overview/stream",
        lambda route: route.fulfill(content_type="text/event-stream", body=folded),
    )
    page.goto("http://127.0.0.1:8899/search?q=folded+sources%3F")
    expect(tab).to_be_visible(timeout=20000)
    tab.click()
    notes = panel.locator(".ai-sources li")
    expect(panel.locator(".ai-chat-more")).to_have_text("4 more sources")
    expect(notes.filter(visible=True)).to_have_count(4)
    # Pointing at a citation or a note highlights it without resizing the margin.
    margin = panel.locator(".ai-sources").first
    height = margin.evaluate("element => element.offsetHeight")
    panel.locator('.ai-answer a[data-source-id="6"]').hover()
    notes.first.hover()
    expect(notes.filter(visible=True)).to_have_count(4)
    assert margin.evaluate("element => element.offsetHeight") == height, (
        "hovering resized the source margin"
    )
    panel.locator('.ai-answer a[data-source-id="6"]').click()
    expect(panel.locator(".ai-chat-more")).to_have_text("Fewer sources")
    expect(notes.filter(visible=True)).to_have_count(8)
    expect(panel.locator('.ai-sources li[data-source-id="6"]')).to_be_focused()
    page.keyboard.press("Escape")
    expect(panel.locator(".ai-chat-more")).to_have_count(0)
    page.unroute("**/ai-overview/stream")
    # Notes fold from the start and appear as the streaming answer first cites them,
    # so finishing the answer never collapses the margin.
    page.add_init_script(
        """
        if (location.search.includes("live+fold")) {
          const original = window.fetch;
          window.fetch = (input, init) => {
            if (!String(input.url ?? input).endsWith("/stream")) return original(input, init);
            const encoder = new TextEncoder();
            const event = (name, data) => encoder.encode(`event: ${name}\\ndata: ${JSON.stringify(data)}\\n\\n`);
            const sources = Array.from({length: 8}, (_, i) => ({
              id: i + 1, url: `https://example.org/${i + 1}`, title: `Source ${i + 1}`, snippet: "Evidence."}));
            const body = new ReadableStream({async start(controller) {
              controller.enqueue(event("sources", {sources}));
              await new Promise(resolve => (window.continueStream = resolve));
              controller.enqueue(event("text_delta", {text: "Eyes [6]."}));
              await new Promise(resolve => (window.continueStream = resolve));
              controller.enqueue(event("text_delta", {text: " Blue [1]. Red [2]. Violet [3]. Dust [4]."}));
              controller.enqueue(event("done", {token: "fixture", can_follow_up: true}));
              controller.close();
            }});
            return Promise.resolve(new Response(body, {headers: {"Content-Type": "text/event-stream"}}));
          };
        }
        """
    )
    page.goto("http://127.0.0.1:8899/search?q=live+fold%3F%3F")
    expect(tab).to_have_attribute("aria-pressed", "true", timeout=20000)
    expect(panel.locator(".ai-chat-more")).to_have_text("Show 8 sources")
    expect(notes.filter(visible=True)).to_have_count(0)
    page.evaluate("window.continueStream()")
    expect(panel.locator(".ai-chat-more")).to_have_text("7 more sources")
    expect(notes.filter(visible=True)).to_have_count(1)
    page.evaluate("window.continueStream()")
    expect(panel.locator(".ai-follow-up")).to_be_visible()
    # The first four cited, in citation order: [4] is the fifth and stays folded.
    expect(panel.locator(".ai-chat-more")).to_have_text("4 more sources")
    expect(notes.filter(visible=True)).to_have_count(4)
    expect(panel.locator('.ai-sources li[data-source-id="4"]')).to_be_hidden()
    expect(panel.locator('.ai-sources li[data-source-id="6"]')).to_be_visible()
    # Offered while the first answer streams: the answer streams full-width, and the
    # composer appears once the conversation can continue.
    page.goto("http://127.0.0.1:8899/search?q=slow-stream%3F")
    expect(tab).to_be_visible()
    expect(panel.locator(".ai-answer")).to_contain_text("sky", timeout=15000)
    # Reduced motion: streamed text is not wrapped for fading, and the mark holds still.
    assert panel.locator(".ai-answer .ai-fresh").count() == 0
    assert (
        panel.locator(".ai-sparkle").evaluate("el => getComputedStyle(el).animationName") == "none"
    )
    # Entering mid-answer starts its suggestions without waiting for it to finish.
    with page.expect_request(lambda request: request.url.endswith("/suggest")):
        tab.click()
    expect(page.locator("html[data-ai-chat]")).to_have_count(1)
    expect(panel.locator(".ai-follow-up")).to_be_hidden()
    page.get_by_role("button", name="Stop generating", exact=True).click()


# Each switch records its mode and every view-transition name in the page, as it
# starts and once it has finished and cleaned up.
RECORD_SWITCHES = """() => {
  window.switches = [];
  const root = document.documentElement;
  const named = () => [...document.querySelectorAll('body *')]
    .map(element => getComputedStyle(element).viewTransitionName).filter(name => name !== 'none').sort();
  const start = document.startViewTransition.bind(document);
  document.startViewTransition = update => {
    const record = {mode: root.dataset.aiChatSwitch, names: named()};
    window.switches.push(record);
    const transition = start(update);
    transition.finished.then(() => setTimeout(() => {
      record.after = {scoped: root.classList.contains('ai-chat-switch') || 'aiChatSwitch' in root.dataset, names: named()};
    }));
    return transition;
  };
}"""


def check_chat_switch(page: Page) -> None:
    """Switching to chat and back is a view transition of the panel's own parts."""
    page.set_viewport_size({"width": 1280, "height": 900})
    page.emulate_media(color_scheme="light", reduced_motion="no-preference")
    page.goto("http://127.0.0.1:8899/search?q=why+is+the+sky+blue%3F")
    tab = page.locator("#ai-chat-tab")
    general = page.locator('#categories_container button[name="category_general"]')
    panel = page.locator(".ai-overview")
    expect(panel.locator(".ai-follow-up")).to_be_visible(timeout=20000)
    page.evaluate(RECORD_SWITCHES)

    def finished(count: int) -> list[dict]:
        page.wait_for_function(
            "n => switches.length === n && switches.every(s => s.after)", arg=count
        )
        return page.evaluate("switches")

    def expect_results() -> None:
        expect(page.locator("html[data-ai-chat]")).to_have_count(0)
        expect(tab).to_have_attribute("aria-pressed", "false")
        expect(general).to_have_class("category category_button selected")
        expect(page.locator("#urls")).to_be_visible()

    travelling = [
        "ai-chat-answer",
        "ai-chat-copy",
        "ai-chat-panel",
        "ai-chat-settings",
        "ai-chat-title",
    ]
    tab.click()
    entered = finished(1)[0]
    # Only the panel's parts are named, and only while the switch runs.
    assert entered["mode"] == "enter" and entered["names"] == travelling, entered
    assert entered["after"] == {"scoped": False, "names": []}, entered
    expect(page.locator("html[data-ai-chat]")).to_have_count(1)
    general.click()
    left = finished(2)[1]
    assert (
        left["mode"] == "exit" and left["names"] == travelling and left["after"]["names"] == []
    ), left
    expect_results()

    # General clicked mid-switch turns the same switch back: no second transition,
    # and the page ends on the results with General selected. The page's animations
    # run at a tenth of their speed, so each click lands while the switch is moving.
    cdp = page.context.new_cdp_session(page)
    cdp.send("Animation.enable")
    cdp.send("Animation.setPlaybackRate", {"playbackRate": 0.1})
    box = general.bounding_box()
    assert box
    tab.click()
    page.wait_for_timeout(300)
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    assert len(finished(3)) == 3
    expect_results()
    expect(panel.locator(".ai-chat-query")).to_have_count(0)
    assert page.evaluate("history.state?.aiOverviewChat") in (None, False)
    # Chat clicked mid-way back turns it around again and lands in chat.
    tab.click()
    page.wait_for_timeout(600)
    box = tab.bounding_box()
    assert box
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.wait_for_timeout(300)
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    assert len(finished(4)) == 4
    expect(page.locator("html[data-ai-chat]")).to_have_count(1)
    expect(tab).to_have_attribute("aria-pressed", "true")
    expect(general).not_to_have_class("selected")
    # Leaving a thread scrolled down, a click on Chat where it is drawn (on the old
    # page, until that fades) turns the switch back, and the thread returns to where
    # it was, the frame the motion ended on, rather than to its top.
    page.set_viewport_size({"width": 1280, "height": 420})
    page.evaluate("scrollTo({top: 50, behavior: 'instant'})")
    page.wait_for_function("scrollY === 50")
    drawn = tab.bounding_box()
    assert drawn
    general.click()
    page.wait_for_timeout(300)
    page.mouse.click(drawn["x"] + drawn["width"] / 2, drawn["y"] + drawn["height"] / 2)
    assert len(finished(5)) == 5
    expect(page.locator("html[data-ai-chat]")).to_have_count(1)
    assert page.evaluate("scrollY") == 50
    cdp.send("Animation.setPlaybackRate", {"playbackRate": 1})
    cdp.detach()
    page.set_viewport_size({"width": 1280, "height": 900})
    # Escape answers at once, without a transition.
    page.keyboard.press("Escape")
    expect_results()
    assert len(page.evaluate("switches")) == 5

    # Clicks in quick succession, the second landing before the transition is ready,
    # leave the page in the mode their count says, with its history entry to match,
    # and never search again from General.
    crashed: list[bool] = []
    page.on("crash", lambda _: crashed.append(True))
    settled = "!document.documentElement.classList.contains('ai-chat-switch')"

    def clicks(target: Locator, count: int) -> None:
        box = target.bounding_box()
        assert box
        page.mouse.click(
            box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, click_count=count
        )
        page.wait_for_function(settled)

    def expect_chat() -> None:
        expect(page.locator("html[data-ai-chat]")).to_have_count(1)
        expect(tab).to_have_attribute("aria-pressed", "true")
        assert page.evaluate("history.state?.aiOverviewChat") is True

    url = page.url
    clicks(tab, 2)
    expect_results()
    clicks(tab, 3)
    expect_chat()
    clicks(tab, 2)
    expect_chat()
    clicks(general, 2)
    expect_results()
    assert page.url == url and page.evaluate("history.state?.aiOverviewChat") in (None, False)
    assert not crashed

    # SearXNG binds its category handler (the clicked button takes the selection) to
    # the buttons present when its script loads, which can include the Chat tab.
    # A switch turned back before the page changed makes no change of its own, so
    # that handler must not see the tab's clicks: here it is bound on purpose, and
    # two clicks in one task, the second before the page changes, leave the page
    # and its selection as they were.
    page.evaluate("""() => {
      const buttons = [...document.querySelectorAll('#categories_container button.category_button')];
      for (const button of buttons) {
        button.addEventListener('click', () => {
          for (const other of buttons) other.classList.toggle('selected', other === button);
        });
      }
    }""")
    twice = (
        "() => { const tab = document.getElementById('ai-chat-tab'); tab.click(); tab.click(); }"
    )
    page.evaluate(twice)
    page.wait_for_function(settled)
    expect_results()
    expect(tab).not_to_have_class(re.compile(r"\bselected\b"))
    tab.click()
    page.wait_for_function(settled)
    page.evaluate(twice)
    page.wait_for_function(settled)
    expect_chat()
    expect(tab).to_have_class(re.compile(r"\bselected\b"))
    expect(general).not_to_have_class(re.compile(r"\bselected\b"))
    tab.click()
    page.wait_for_function(settled)
    expect_results()

    # A click that arrives the moment a turned-back switch lands (here, as the page
    # returns to the results) is a fresh click: it enters chat, and the next leaves.
    chat_box = tab.bounding_box()
    assert chat_box
    at = [chat_box["x"] + chat_box["width"] / 2, chat_box["y"] + chat_box["height"] / 2]
    landing_click = """([x, y]) => {
      const observer = new MutationObserver(() => {
        if (document.documentElement.dataset.aiChat) return;
        observer.disconnect();
        const init = {bubbles: true, cancelable: true, clientX: x, clientY: y, view: window};
        document.elementFromPoint(x, y).dispatchEvent(new MouseEvent('click', init));
      });
      observer.observe(document.documentElement, {attributeFilter: ['data-ai-chat']});
    }"""
    slow = page.context.new_cdp_session(page)
    slow.send("Animation.enable")
    for turn_back in ("general", "escape"):
        slow.send("Animation.setPlaybackRate", {"playbackRate": 0.1})
        tab.click()
        page.wait_for_timeout(300)
        page.evaluate(landing_click, at)
        if turn_back == "escape":
            page.keyboard.press("Escape")
        else:
            box = general.bounding_box()
            assert box
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.wait_for_function("document.documentElement.dataset.aiChat === 'true'")
        page.wait_for_function(settled)
        slow.send("Animation.setPlaybackRate", {"playbackRate": 1})
        expect_chat()
        tab.click()
        page.wait_for_function(settled)
        expect_results()

    # Another category clicked during a switch isn't lost: the switch lands where it
    # is and the category searches, as it does at rest. The fixture has only
    # General, so an Images button is added with SearXNG's markup; with no engines
    # behind it, SearXNG's script sends the search without naming it, so the check
    # is that the search is sent: right after the Chat click and 30 ms into a
    # slowed switch, several times over in one tab.
    slow.detach()
    for round_ in range(6):
        if round_:
            page.goto("http://127.0.0.1:8899/search?q=why+is+the+sky+blue%3F")
            expect(panel.locator(".ai-follow-up")).to_be_visible(timeout=20000)
        page.evaluate("""() => document.getElementById('categories_container').insertAdjacentHTML('beforeend',
          '<button type="submit" name="category_images" class="category category_button">images</button>')""")
        box = page.locator('#categories_container button[name="category_images"]').bounding_box()
        assert box
        slowed = round_ % 2 == 1
        if slowed:
            slow = page.context.new_cdp_session(page)
            slow.send("Animation.enable")
            slow.send("Animation.setPlaybackRate", {"playbackRate": 0.1})
        with page.expect_navigation(url=re.compile(r"/search\?.*categories=")):
            tab.click(no_wait_after=True)
            if slowed:
                page.wait_for_timeout(300)
                assert page.evaluate(
                    "document.documentElement.classList.contains('ai-chat-switch')"
                )
            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        if slowed:
            slow.detach()
    page.goto("http://127.0.0.1:8899/search?q=why+is+the+sky+blue%3F")
    expect(panel.locator(".ai-follow-up")).to_be_visible(timeout=20000)
    # A click on Chat or General is stopped at the category row, yet it still closes
    # the settings. Focus is kept off the clicked button, as Safari and Firefox on
    # macOS do, so focus moving can't close them instead.
    page.evaluate("""() => {
      for (const button of document.querySelectorAll('#categories_container button')) {
        button.addEventListener('mousedown', event => event.preventDefault());
      }
    }""")
    settings = panel.get_by_role("button", name="Summary settings", exact=True)
    for leave in (tab, general):
        tab.click()
        page.wait_for_function(settled)
        expect_chat()
        settings.click()
        expect(panel.locator(".ai-options")).to_be_visible()
        leave.click()
        page.wait_for_function(settled)
        expect_results()
        expect(panel.locator(".ai-options")).to_be_hidden()

    page.evaluate(RECORD_SWITCHES)

    # Reduced motion keeps only the page's fade: nothing is named.
    page.emulate_media(reduced_motion="reduce")
    tab.click()
    faded = finished(1)[0]
    assert faded["mode"] == "fade" and faded["names"] == [], faded
    expect(page.locator("html[data-ai-chat]")).to_have_count(1)
    page.keyboard.press("Escape")
    expect_results()


# The text node's first and last visible characters, as [left, right] pairs.
ENDS = """element => {
  const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walker.nextNode()) && !/\\p{L}/u.test(node.data));
  const first = node.data.search(/\\S/), last = node.data.trimEnd().length - 1;
  const box = index => {
    const range = document.createRange();
    range.setStart(node, index);
    range.setEnd(node, index + 1);
    const rect = range.getBoundingClientRect();
    return [rect.left, rect.right];
  };
  return {text: node.data.trim(), first: box(first), last: box(last)};
}"""


def reads_left_to_right(element: Locator) -> None:
    """The text's final punctuation is drawn after its first letter, not before it."""
    ends = element.evaluate(ENDS)
    assert ends["text"][-1] in ".?", ends
    assert ends["last"][0] > ends["first"][1], ends


def check_simple_options(page: Page, output: Path) -> None:
    """Simple's Center alignment and right-to-left locales keep the panel's layout."""
    panel = page.locator(".ai-overview")
    tab = page.locator("#ai-chat-tab")
    # From 79.75em, Center alignment sets its own results grid; chat takes the same
    # centred column, with its source notes in the margin, as without it.
    page.set_viewport_size({"width": 1600, "height": 900})
    boxes = {}
    for center in ["off", "on"]:
        page.goto(
            f"http://127.0.0.1:8899/search?q=why+is+the+sky+blue%3F%3F&center_alignment={center}"
        )
        expect(
            page.locator(f"html.center-alignment-{'yes' if center == 'on' else 'no'}")
        ).to_have_count(1)
        expect(tab).to_have_attribute("aria-pressed", "true", timeout=20000)
        expect(panel.locator(".ai-follow-up")).to_be_visible(timeout=20000)
        span = "el => { const r = el.getBoundingClientRect(); return [r.x, r.width]; }"
        boxes[center] = [
            panel.evaluate(span),
            panel.locator(".ai-sources li p").first.evaluate(span),
        ]
    page.screenshot(path=str(output / "overview-chat-center.png"), full_page=True)
    assert boxes["on"] == boxes["off"], boxes
    x, width = boxes["on"][0]
    assert width > 900 and abs(x - (1600 - x - width)) <= 1, boxes

    # A right-to-left locale mirrors the panel, but English text keeps its
    # punctuation at the end it was written at.
    page.set_viewport_size({"width": 1280, "height": 1000})
    page.goto("http://127.0.0.1:8899/search?q=why+is+the+sky+blue%3F&locale=ar")
    expect(page.locator("html")).to_have_attribute("dir", "rtl")
    expect(panel.locator(".ai-status")).to_have_text("", timeout=20000)
    heading = panel.locator("h2").bounding_box()
    actions = panel.locator(".ai-header-actions").bounding_box()
    assert heading and actions and heading["x"] > actions["x"], (heading, actions)
    reads_left_to_right(panel.locator(".ai-answer p").first)
    panel.locator(".ai-answer a").first.click()
    reads_left_to_right(panel.locator(".ai-sources li p").first)
    # English sources number from the left, so each number sits beside its title.
    sources = panel.locator(".ai-sources ol").first
    expect(sources).to_have_css("direction", "ltr")
    assert sources.evaluate("el => parseFloat(getComputedStyle(el).paddingLeft)") > 0
    composer = panel.get_by_role("textbox", name="Ask a follow-up")
    expect(composer).to_have_css("unicode-bidi", "plaintext")
    composer.fill("Why is sunset different?")
    composer.press("Enter")
    expect(panel.locator(".ai-status")).to_have_text("", timeout=20000)
    reads_left_to_right(panel.locator(".ai-question"))
    page.screenshot(path=str(output / "overview-rtl.png"), full_page=True)


if __name__ == "__main__":
    main()
