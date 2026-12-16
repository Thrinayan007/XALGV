"""Reference-aware actions with deterministic mechanical evidence."""

import asyncio
from contextlib import asynccontextmanager, suppress

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator

from .approvals import guard_key, guard_target
from .errors import BrowserError
from .marks import INSPECT, resolve_semantic
from .state import capture_state


async def target_for(session, page, request):
    if request.ref is not None:
        return await session.references.resolve(session, request.snapshot_id, request.ref)
    if request.selector:
        return page.locator(request.selector)
    if request.role:
        return page.get_by_role(request.role, name=request.text)
    return page.get_by_text(request.text, exact=False).first


@asynccontextmanager
async def action_target(session, page, request):
    semantic = request.semantic_target
    if semantic is None:
        target = await target_for(session, page, request)
        if isinstance(target, Locator):
            if session._approval is not None and not request.selector:
                raise BrowserError("TARGET_MISMATCH", "Reviewed actions require an exact reference, semantic target, or unique selector")
            target = await target.element_handle(timeout=5000)
            try:
                yield target, "legacy"
            finally:
                with suppress(PlaywrightError):
                    await target.dispose()
        else:
            yield target, "reference"
        return
    reference = None
    if request.ref is not None:
        reference = session.references.lookup(session, request.snapshot_id, request.ref)
        info = reference.info
        if (info["name_truncated"] or info["nearby_truncated"] or semantic.role != info["role"] or
                semantic.name != info["name"] or semantic.frame_id not in (None, reference.frame_id) or
                semantic.nearby_label not in (None, info["nearby_label"])):
            raise BrowserError("TARGET_MISMATCH", "Semantic target does not match the observed reference")
        try:
            target = await session.references.resolve(session, request.snapshot_id, request.ref)
        except BrowserError as exc:
            if exc.code != "STALE_REF" or session._approval is not None:
                raise
            session.references.lookup(session, request.snapshot_id, request.ref)
            try:
                current = await reference.handle.evaluate(INSPECT)
            except PlaywrightError:
                raise exc from None
            if current["connected"]:
                raise
            unique = info["unique_group"] if semantic.nearby_label else info["unique_name"]
            if not unique:
                raise BrowserError("AMBIGUOUS_TARGET", "The original observation did not establish a unique target") from exc
        else:
            yield target, "reference"
            return
    frame = reference.frame if reference else page.main_frame
    target = await resolve_semantic(frame, semantic, reference.info if reference else None)
    try:
        if reference:
            session.references.lookup(session, request.snapshot_id, request.ref)
        yield target, "semantic_recovery" if reference else "semantic"
    finally:
        with suppress(PlaywrightError):
            await target.dispose()


async def finish(session, page, action, before, evidence):
    result = await session.describe(action, evidence=evidence)
    result.state_before = before["fingerprint"]
    try:
        after = await capture_state(page)
        result.state_after = after["fingerprint"]
        result.state_changed = result.state_before != result.state_after
        result.action_verification["url_changed"] = before["url"] != after["url"]
        result.action_verification["viewport_moved"] = (before["x"], before["y"]) != (after["x"], after["y"])
    except PlaywrightError:
        result.data["warning"] = "Action dispatched, but page closed or navigated before state capture; observe before proceeding"
    if action == "click" and not result.state_changed:
        result.data.setdefault("warning", "Click dispatched; no immediate page-state change detected")
    if "warning" in result.data:
        result.output += "\n" + result.data["warning"]
    return result


PRE_DISPATCH = ("intercepts pointer events", "not visible", "outside of the viewport", "not stable",
                "waiting for element to be visible", "element is not enabled", "scrolling into view")


def _failed_before_dispatch(exc) -> bool:
    """Playwright reports actionability failures before any input is sent, so a retry is safe."""
    text = str(exc).lower()
    return ("waiting for" in text and any(marker in text for marker in PRE_DISPATCH)) or "intercepts pointer events" in text


async def _move_to(page, target, steps=6):
    """Hover first: dropdown menus and lazy widgets react to the pointer arriving, not only to the click."""
    box = await target.bounding_box()
    if not box or box["width"] <= 0 or box["height"] <= 0:
        return None
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    await page.mouse.move(x, y, steps=steps)
    return x, y


async def robust_click(page, target, *, timeout=4000):
    """Scroll into view, move the visible pointer, click; recover from pre-dispatch failures only.

    Returns the click method used. A click that may already have been delivered is never repeated.
    """
    with suppress(PlaywrightError):
        await target.scroll_into_view_if_needed(timeout=3000)
    with suppress(PlaywrightError):
        await _move_to(page, target)
    try:
        await target.click(timeout=timeout)
        return "pointer"
    except (PlaywrightError, TimeoutError) as exc:
        if not _failed_before_dispatch(exc):
            raise
        first_error = exc
    # 1) Sticky headers and banners: centre the element and try once more.
    with suppress(PlaywrightError):
        await target.evaluate("el => el.scrollIntoView({block:'center', inline:'center', behavior:'instant'})")
    with suppress(PlaywrightError):
        await _move_to(page, target)
    try:
        await target.click(timeout=timeout)
        return "pointer_recentred"
    except (PlaywrightError, TimeoutError) as exc:
        if not _failed_before_dispatch(exc):
            raise
    # 2) Still covered (animation, transparent overlay): activate the element itself, if it is really there.
    usable = await target.evaluate(
        "el => { const r = el.getBoundingClientRect(); return el.isConnected && r.width > 0 && r.height > 0 && !el.disabled && "
        "el.getAttribute('aria-disabled') !== 'true'; }")
    if not usable:
        raise first_error
    await target.evaluate("el => el.click()")
    return "dom"


async def click(session, page, request):
    before = await capture_state(page)
    async with action_target(session, page, request) as (target, strategy):
        await guard_target(session, target, click=True)
        if session._approval:
            session._approval.armed = True
        method = await robust_click(page, target)
    return await finish(session, page, "click", before, {
        "dispatched": True, "target_strategy": strategy, "click_method": method})


async def type_text(session, page, request):
    before = await capture_state(page)
    async with action_target(session, page, request) as (target, strategy):
        await guard_target(session, target, submits=request.press_enter)
        old_value = await target.evaluate("el => el.isContentEditable ? el.textContent : el.value")
        if session._approval:
            session._approval.armed = True
        if request.clear_first:
            await target.fill(request.text, timeout=5000)
        else:
            await target.type(request.text, timeout=5000)
        expected = request.text if request.clear_first else (old_value or "") + request.text
        matches = await target.evaluate("(el, expected) => (el.isContentEditable ? el.textContent : el.value) === expected", expected)
        if request.press_enter and matches:
            await target.press("Enter", timeout=5000)
    result = await finish(session, page, "type", before, {
        "value_matches": matches, "value_changed": matches and expected != old_value,
        "submitted": request.press_enter and matches, "target_strategy": strategy,
    })
    if not matches:
        result.success = False
        result.error_code = "VALUE_MISMATCH"
        result.error = "Field value did not match the requested text; submission was skipped"
    return result


async def press(session, page, request):
    await guard_key(session, page, request.key)
    before = await capture_state(page)
    if session._approval:
        session._approval.armed = True
    await page.keyboard.press(request.key)
    return await finish(session, page, "press", before, {"dispatched": True, "key": request.key})


async def wait(session, page, request):
    if request.condition == "text":
        await page.get_by_text(request.value, exact=False).first.wait_for(state="visible", timeout=request.timeout_ms)
    elif request.condition == "selector":
        await page.locator(request.value).wait_for(state="visible", timeout=request.timeout_ms)
    elif request.condition == "idle":
        await page.wait_for_load_state("networkidle", timeout=request.timeout_ms)
    else:
        await asyncio.sleep(request.milliseconds / 1000)
    return await session.describe("wait", evidence={"condition_met": True, "condition": request.condition})


SCROLL = """(el, {direction, pixels}) => {
    const node=el || document.scrollingElement;
    const before=[node.scrollLeft,node.scrollTop];
    let x=node.scrollLeft, y=node.scrollTop;
    if(direction==='top') y=0;
    if(direction==='bottom') y=node.scrollHeight;
    if(direction==='up') y-=pixels;
    if(direction==='down') y+=pixels;
    if(direction==='left') x-=pixels;
    if(direction==='right') x+=pixels;
    node.scrollTo({left:x,top:y,behavior:'instant'});
    return {before, position:[node.scrollLeft,node.scrollTop],
        moved:before[0]!==node.scrollLeft || before[1]!==node.scrollTop,
        at_top:node.scrollTop<=1, at_bottom:node.scrollTop+node.clientHeight>=node.scrollHeight-1,
        at_left:node.scrollLeft<=1, at_right:node.scrollLeft+node.clientWidth>=node.scrollWidth-1};
}"""

# The scrolling surface under a viewport point: the nearest scrollable ancestor, else the document.
SURFACE_AT = """([px, py]) => {
    const root = document.scrollingElement || document.documentElement;
    let el = document.elementFromPoint(px, py);
    while (el?.shadowRoot) {
        const deeper = el.shadowRoot.elementFromPoint(px, py);
        if (!deeper || deeper === el) break;
        el = deeper;
    }
    for (let node = el; node && node !== document.body && node !== document.documentElement; node = node.assignedSlot || node.parentElement || node.getRootNode().host) {
        const css = getComputedStyle(node);
        if ((/(auto|scroll|overlay)/.test(css.overflowY) && node.scrollHeight > node.clientHeight + 1) ||
            (/(auto|scroll|overlay)/.test(css.overflowX) && node.scrollWidth > node.clientWidth + 1)) {
            return {kind: 'container', x: node.scrollLeft, y: node.scrollTop, h: node.scrollHeight, w: node.scrollWidth,
                    ch: node.clientHeight, cw: node.clientWidth};
        }
    }
    return {kind: 'document', x: root.scrollLeft, y: root.scrollTop, h: root.scrollHeight, w: root.scrollWidth,
            ch: innerHeight, cw: innerWidth};
}"""

# Wheel at a point scrolls exactly what a person's wheel would: inner panes, feeds, and the page.
SCROLL_FALLBACK = """([px, py, direction, pixels]) => {
    const root = document.scrollingElement || document.documentElement;
    const scrollable = node => node && node !== document.body && node !== document.documentElement && (
        (/(auto|scroll|overlay)/.test(getComputedStyle(node).overflowY) && node.scrollHeight > node.clientHeight + 1) ||
        (/(auto|scroll|overlay)/.test(getComputedStyle(node).overflowX) && node.scrollWidth > node.clientWidth + 1));
    let target = null;
    for (let node = document.elementFromPoint(px, py); node; node = node.parentElement) {
        if (scrollable(node)) { target = node; break; }
    }
    if (!target) {  // Sites that scroll a single large pane instead of the document.
        let best = 0;
        for (const node of document.querySelectorAll('*')) {
            if (scrollable(node) && node.clientHeight * node.clientWidth > best) {
                best = node.clientHeight * node.clientWidth; target = node;
            }
        }
    }
    target = target || root;
    const dy = direction === 'down' ? pixels : direction === 'up' ? -pixels : 0;
    const dx = direction === 'right' ? pixels : direction === 'left' ? -pixels : 0;
    if (direction === 'top') target.scrollTo({top: 0, behavior: 'instant'});
    else if (direction === 'bottom') target.scrollTo({top: target.scrollHeight, behavior: 'instant'});
    else target.scrollBy({left: dx, top: dy, behavior: 'instant'});
    return target === root ? 'document' : 'container';
}"""


def _surface_delta(before, after):
    return (before["x"], before["y"], before["h"]) != (after["x"], after["y"], after["h"])


async def _settle(page, point, limit_ms=1200):
    """Wait for smooth-scroll animation and lazy loading to stop changing the surface."""
    last = await page.evaluate(SURFACE_AT, list(point))
    for _ in range(max(1, limit_ms // 60)):
        await asyncio.sleep(0.06)
        current = await page.evaluate(SURFACE_AT, list(point))
        if not _surface_delta(last, current):
            return current
        last = current
    return last


def _scroll_evidence(before, after, method, point):
    top = after["y"] <= 1
    bottom = after["y"] + after["ch"] >= after["h"] - 1
    return {
        "before": [before["x"], before["y"]], "position": [after["x"], after["y"]],
        "moved": (before["x"], before["y"]) != (after["x"], after["y"]),
        "at_top": top, "at_bottom": bottom,
        "at_left": after["x"] <= 1, "at_right": after["x"] + after["cw"] >= after["w"] - 1,
        "scroll_height": after["h"], "content_grew": after["h"] > before["h"],
        "surface": after["kind"], "method": method, "pointer": [round(point[0]), round(point[1])],
    }


async def _viewport_centre(page):
    size = page.viewport_size or await page.evaluate("() => ({width: innerWidth, height: innerHeight})")
    return size["width"] / 2, size["height"] / 2


async def scroll(session, page, request):
    """Scroll like a person: mouse wheel over the right pane, with JavaScript only as a fallback.

    Setting scrollTop on the document missed sites that scroll an inner pane, never fired wheel
    handlers (infinite feeds, lazy images) and reported success while nothing visible changed.
    """
    payload = {"direction": request.direction, "pixels": request.pixels}
    has_target = request.ref is not None or bool(request.selector)
    if has_target:
        target = await target_for(session, page, request)
        if request.into_view:
            await target.evaluate("el => el.scrollIntoView({block:'center', inline:'center', behavior:'instant'})")
            if request.wait_ms:
                await asyncio.sleep(request.wait_ms / 1000)
            return await session.describe("scroll", evidence={
                "moved": True, "into_view": True, "method": "scrollIntoView",
                **await page.evaluate("() => ({position:[scrollX,scrollY]})")})
        # Container scrolling keeps its precise, element-level semantics.
        evidence = await target.evaluate(SCROLL, payload)
        evidence["method"] = "element"
        if request.wait_ms:
            await asyncio.sleep(request.wait_ms / 1000)
        return await session.describe("scroll", evidence=evidence)

    point = await _viewport_centre(page)
    before = await page.evaluate(SURFACE_AT, list(point))
    method = "wheel"
    direction, pixels = request.direction, request.pixels
    if direction in {"top", "bottom"}:
        method = "script"
        await page.evaluate(f"args => ({SCROLL})(document.scrollingElement, args)", payload)
    elif pixels:
        await page.mouse.move(*point, steps=3)
        dx = pixels if direction == "right" else -pixels if direction == "left" else 0
        dy = pixels if direction == "down" else -pixels if direction == "up" else 0
        remaining_x, remaining_y = dx, dy
        while remaining_x or remaining_y:  # Chunked so lazy loaders see the page arrive in steps.
            step_x = max(-800, min(800, remaining_x))
            step_y = max(-800, min(800, remaining_y))
            await page.mouse.wheel(step_x, step_y)
            remaining_x -= step_x
            remaining_y -= step_y
            if remaining_x or remaining_y:
                await asyncio.sleep(0.03)
    after = await _settle(page, point, limit_ms=1200 if request.wait_ms else 400)
    if not _surface_delta(before, after) and (pixels or direction in {"top", "bottom"}):
        # The wheel was swallowed or the pointer sat on a non-scrollable overlay: scroll the pane
        # that can actually move, then verify again.
        method = "script_fallback"
        await page.evaluate(SCROLL_FALLBACK, [*point, direction, pixels])
        after = await _settle(page, point, limit_ms=400)
    if direction == "bottom" or (direction == "down" and after["y"] + after["ch"] >= after["h"] - 1):
        # Infinite feeds append content a moment after reaching the end.
        await asyncio.sleep(0.4)
        grown = await page.evaluate(SURFACE_AT, list(point))
        if grown["h"] > after["h"]:
            after = grown
    if request.wait_ms:
        await asyncio.sleep(request.wait_ms / 1000)
    return await session.describe("scroll", evidence=_scroll_evidence(before, after, method, point))
