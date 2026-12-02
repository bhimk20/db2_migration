"""Custom (CCv2) breadcrumb trail for the App sizing 2-step flow.

Styled with Streamlit theme variables so it follows light / dark mode.
Declared once at import time.
"""

from typing import Optional, Sequence

import streamlit as st

_BREADCRUMB_HTML = '<nav class="crumbs" aria-label="Progress"></nav>'

_BREADCRUMB_CSS = """
.crumbs { display: flex; align-items: center; gap: 4px; padding: 6px 0 14px; font-family: var(--st-font); }
.crumb { display: inline-flex; align-items: center; gap: 8px; border: 0; background: transparent; cursor: pointer;
         padding: 6px 12px; border-radius: 999px; font: inherit; font-size: 0.9rem; color: var(--st-gray-text-color);
         transition: background .15s, color .15s; }
.crumb:hover:not(:disabled):not(.current) { background: var(--st-secondary-background-color); color: var(--st-text-color); }
.crumb:disabled { cursor: not-allowed; opacity: .45; }
.crumb .n { display: inline-grid; place-items: center; width: 22px; height: 22px; border-radius: 50%; font-size: .75rem;
            font-weight: 600; border: 1.5px solid currentColor; }
.crumb.done .n { background: var(--st-primary-color); border-color: var(--st-primary-color); color: var(--st-background-color); }
.crumb.current { color: var(--st-text-color); font-weight: 600; background: var(--st-secondary-background-color); cursor: default; }
.crumb.current .n { background: var(--st-primary-color); border-color: var(--st-primary-color); color: var(--st-background-color); }
.sep { color: var(--st-gray-color); font-size: 1.1rem; user-select: none; }
"""

_BREADCRUMB_JS = """
export default function (component) {
  const { data, parentElement, setTriggerValue } = component
  const nav = parentElement.querySelector(".crumbs")
  if (!nav) return
  nav.replaceChildren()
  data.steps.forEach((label, i) => {
    const idx = i + 1
    if (i > 0) {
      const sep = document.createElement("span")
      sep.className = "sep"
      sep.textContent = "\\u203A"
      sep.setAttribute("aria-hidden", "true")
      nav.appendChild(sep)
    }
    const b = document.createElement("button")
    b.type = "button"
    b.className = "crumb" + (idx === data.current ? " current" : "") + (idx < data.current ? " done" : "")
    b.disabled = idx > data.reachable
    if (idx === data.current) b.setAttribute("aria-current", "step")
    const n = document.createElement("span")
    n.className = "n"
    n.textContent = idx < data.current ? "\\u2713" : String(idx)
    const t = document.createElement("span")
    t.textContent = label
    b.append(n, t)
    b.onclick = () => { if (idx !== data.current && idx <= data.reachable) setTriggerValue("go", idx) }
    nav.appendChild(b)
  })
}
"""

_BREADCRUMB = st.components.v2.component(
    "db2_breadcrumb", html=_BREADCRUMB_HTML, css=_BREADCRUMB_CSS, js=_BREADCRUMB_JS
)


def breadcrumb(steps: Sequence[str], current: int, reachable: int, *, key: str) -> Optional[int]:
    """Breadcrumb trail. Returns the 1-based step the user clicked this run, else None."""
    result = _BREADCRUMB(
        data={"steps": list(steps), "current": current, "reachable": reachable},
        key=key,
        on_go_change=lambda: None,
    )
    return result.go
