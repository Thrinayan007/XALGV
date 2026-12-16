"""Visible agent cursor for the noVNC view and for screenshots.

Chromium never draws an OS pointer into a Playwright session, so the person watching over
noVNC, and the vision model reading a screenshot, could not see where the agent was
pointing. This init script draws a red pointer that follows real mouse events and pulses
on press. It is built with DOM APIs only (no innerHTML), so it also works on sites that
enforce Trusted Types such as YouTube, lives in a closed shadow root so page CSS cannot
touch it, and is pointer-events:none so it never intercepts a click or changes hit testing.
Disable with XBROWSER_CURSOR=0.
"""

CURSOR_SCRIPT = r"""
(() => {
  if (window.top !== window || window.__xalgvCursor) return;
  Object.defineProperty(window, '__xalgvCursor', {value: true});
  let pointer = null, ripple = null;
  const SVG = 'http://www.w3.org/2000/svg';
  const build = () => {
    const host = document.createElement('div');
    host.setAttribute('aria-hidden', 'true');
    host.setAttribute('data-xbrowser-ignore', '');
    host.style.cssText = 'all:initial;position:fixed;left:0;top:0;width:0;height:0;z-index:2147483647;pointer-events:none;';
    const root = host.attachShadow({mode: 'closed'});
    const style = document.createElement('style');
    style.textContent = '.p{position:fixed;left:0;top:0;width:22px;height:22px;pointer-events:none;' +
      'transform:translate(-100px,-100px);filter:drop-shadow(0 1px 2px rgba(0,0,0,.5))}' +
      '.r{position:fixed;left:0;top:0;width:34px;height:34px;margin:-17px 0 0 -17px;border-radius:50%;' +
      'border:3px solid #ff3b30;opacity:0;pointer-events:none}' +
      '.r.go{animation:x .45s ease-out}@keyframes x{0%{opacity:.95;transform:scale(.3)}100%{opacity:0;transform:scale(1.5)}}';
    const svg = document.createElementNS(SVG, 'svg');
    svg.setAttribute('class', 'p');
    svg.setAttribute('viewBox', '0 0 24 24');
    const path = document.createElementNS(SVG, 'path');
    path.setAttribute('d', 'M3 2l7 19 3-8 8-3z');
    path.setAttribute('fill', '#ff3b30');
    path.setAttribute('stroke', '#fff');
    path.setAttribute('stroke-width', '1.5');
    svg.appendChild(path);
    const ring = document.createElement('div');
    ring.className = 'r';
    root.append(style, svg, ring);
    pointer = svg; ripple = ring;
    return host;
  };
  const mount = () => {
    const parent = document.documentElement;
    if (!parent) return false;
    if (!pointer || !pointer.getRootNode().host.isConnected) parent.appendChild(build());
    return true;
  };
  const move = (event) => {
    if (!mount()) return;
    pointer.style.transform = 'translate(' + event.clientX + 'px,' + event.clientY + 'px)';
    ripple.style.left = event.clientX + 'px';
    ripple.style.top = event.clientY + 'px';
    window.__xalgvPointer = [event.clientX, event.clientY];
  };
  const press = (event) => {
    move(event);
    ripple.classList.remove('go');
    void ripple.getBoundingClientRect();
    ripple.classList.add('go');
  };
  addEventListener('mousemove', move, {capture: true, passive: true});
  addEventListener('mousedown', press, {capture: true, passive: true});
  addEventListener('wheel', move, {capture: true, passive: true});
  if (!mount()) document.addEventListener('readystatechange', mount, {once: true});
})();
"""
