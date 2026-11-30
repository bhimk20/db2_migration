"""Custom (CCv2) UI pieces for the Home page flow: a breadcrumb trail and the environment / domain selector.

Both are small inline components styled with Streamlit theme variables, so they follow light / dark mode.
Declared once at import time.
"""

from typing import Callable, List, Optional, Sequence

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

_SELECTS_HTML = """
<section class="card">
  <div class="field"><label for="env">Environment</label><div class="sel"><select id="env"></select></div>
    <p class="hint" id="env-hint"></p></div>
  <div class="field"><label for="dom">Domain</label><div class="sel"><select id="dom"></select></div>
    <p class="hint" id="dom-hint"></p></div>
</section>
"""

_SELECTS_CSS = """
.card { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 20px; padding: 18px 20px;
        border: 1px solid var(--st-border-color); border-radius: 12px; background: var(--st-background-color);
        font-family: var(--st-font); }
.field label { display: block; font-size: .78rem; font-weight: 600; letter-spacing: .04em; text-transform: uppercase;
               color: var(--st-gray-text-color); margin-bottom: 6px; }
.sel { position: relative; }
.sel::after { content: ""; position: absolute; right: 14px; top: 50%; width: 7px; height: 7px; pointer-events: none;
              border-right: 2px solid var(--st-gray-color); border-bottom: 2px solid var(--st-gray-color);
              transform: translateY(-70%) rotate(45deg); }
select { width: 100%; appearance: none; font: inherit; font-size: .95rem; color: var(--st-text-color);
         background: var(--st-secondary-background-color); border: 1px solid transparent; border-radius: 8px;
         padding: 10px 36px 10px 12px; cursor: pointer; outline: none; }
select:hover { border-color: var(--st-border-color); }
select:focus-visible { border-color: var(--st-primary-color); box-shadow: 0 0 0 3px color-mix(in srgb, var(--st-primary-color) 25%, transparent); }
.hint { margin: 6px 0 0; font-size: .8rem; color: var(--st-gray-text-color); min-height: 1.1em; }
"""

_SELECTS_JS = """
export default function (component) {
  const { data, parentElement, setStateValue } = component
  const fill = (sel, options, value) => {
    sel.replaceChildren(...options.map((o) => {
      const el = document.createElement("option")
      el.value = o; el.textContent = o; el.selected = o === value
      return el
    }))
  }
  const env = parentElement.querySelector("#env")
  const dom = parentElement.querySelector("#dom")
  if (!env || !dom) return
  fill(env, data.environments, data.environment)
  fill(dom, data.domains, data.domain)
  parentElement.querySelector("#env-hint").textContent = data.environment_hint || ""
  parentElement.querySelector("#dom-hint").textContent = data.domain_hint || ""
  env.onchange = () => setStateValue("environment", env.value)
  dom.onchange = () => setStateValue("domain", dom.value)
}
"""

_BREADCRUMB = st.components.v2.component(
    "db2_breadcrumb", html=_BREADCRUMB_HTML, css=_BREADCRUMB_CSS, js=_BREADCRUMB_JS)
_SELECTS = st.components.v2.component(
    "db2_env_domain_select", html=_SELECTS_HTML, css=_SELECTS_CSS, js=_SELECTS_JS)


def breadcrumb(steps: Sequence[str], current: int, reachable: int, *, key: str) -> Optional[int]:
    """Breadcrumb trail. Returns the 1-based step the user clicked this run, else None."""
    result = _BREADCRUMB(data={"steps": list(steps), "current": current, "reachable": reachable},
                         key=key, on_go_change=lambda: None)
    return result.go


def env_domain_select(*, key: str, environments: List[str], environment: str, domains: List[str], domain: str,
                      environment_hint: str = "", domain_hint: str = "",
                      on_change: Optional[Callable[[], None]] = None) -> None:
    """Two dropdowns (environment, domain). Picks arrive in `st.session_state[key]` (`.environment`, `.domain`);
    `on_change` runs before the script on every pick."""
    cb = on_change or (lambda: None)
    _SELECTS(data={"environments": environments, "environment": environment, "domains": domains, "domain": domain,
                   "environment_hint": environment_hint, "domain_hint": domain_hint},
             key=key, on_environment_change=cb, on_domain_change=cb)
