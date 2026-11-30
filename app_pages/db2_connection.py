"""
Shared Db2 connection panel used by the DB2 explorer and DB2 assessment pages (not a page itself).

The page header carries a status button (top right). It opens a popup: pick Docker or TCP, Test, then Connect.
Once connected, the database and schema pickers sit in a bar under the header and a background assessment starts
on its own. Its result is kept, so moving between pages or coming back later does not repeat any work.
"""

import re
import time
from typing import Optional

import streamlit as st

from core.db2_jobs import DEFAULT_INTERVAL_S, DEFAULT_WINDOW_S, Job, conn_key, get_job, start_assessment
from core.db2_metrics import Db2Error, Db2Source, list_containers, list_databases, list_schemas, run_sql

_KEEP = dict(persist_state="session")  # widget values survive page changes


@st.cache_data(ttl=15, show_spinner=False)
def _containers() -> list:
    return list_containers()


@st.cache_data(ttl=300, show_spinner=False)
def _schemas(key: str, _src: Db2Source) -> list:
    return list_schemas(_src)


def _sample_settings() -> dict:
    s = st.session_state
    return dict(sample_on=s.get("db2_sample_on", True), interval_s=int(s.get("db2_interval", DEFAULT_INTERVAL_S)),
                window_s=int(s.get("db2_window", DEFAULT_WINDOW_S)))


def _instance_databases(src: Db2Source) -> Optional[list]:
    """Docker mode: every database listed for the container (the job reads all of them). TCP mode: None (typed database only)."""
    conn = st.session_state.get("db2_conn")
    if src.container and conn:
        return list(conn["databases"])
    return None


def _probe(src: Db2Source) -> str:
    """Db2 service level (for example 11.5.9) read from the instance, or "" when the catalog cannot be read.
    Optional extra for the test result, so any failure here only leaves the version out."""
    try:
        rows = run_sql(src, ["service_level"], "from sysibmadm.env_inst_info fetch first 1 rows only")
    except Exception:  # noqa: BLE001 - optional detail, the connection itself already tested fine
        return ""
    found = re.search(r"\d+\.\d+\.\d+", rows[0][0]) if rows and rows[0] else None
    return found.group(0) if found else ""


def _last_assessed(cfg: dict, database: str) -> str:
    job = get_job(Db2Source(database=database, **cfg))
    if not job or not job.finished:
        return "Not assessed yet"
    day = time.strftime("%Y-%m-%d", time.localtime(job.finished))
    when = "Today" if day == time.strftime("%Y-%m-%d") else day
    return f"{when}, {time.strftime('%H:%M', time.localtime(job.finished))}"


@st.dialog("Re-run assessment?")
def _confirm_rerun(src: Db2Source, window_s: int) -> None:
    st.write(f"This measures the workload again and takes about {window_s} seconds. Tables, views and routines are not "
             "re-read; use **Refresh objects** for that.")
    confirm, cancel = st.columns(2)
    if confirm.button("Re-run", type="primary", width="stretch", key="db2_rerun_confirm"):
        start_assessment(src, databases=_instance_databases(src), force=True, mode="workload", **_sample_settings())
        st.rerun()
    if cancel.button("Cancel", width="stretch", key="db2_rerun_cancel"):
        st.rerun()


@st.fragment(run_every=2)
def _live_progress(src: Db2Source, needs: str, had_objects: bool) -> None:
    """Polls the background job. Reruns the whole page once when what the page needs becomes available."""
    job = get_job(src)
    if job is None:
        return
    if not job.active or (needs == "objects" and src.database in job.objects and not had_objects):
        st.rerun()
    st.progress(job.progress, text=f"Assessing in the background: {job.stage}. You can keep working and browsing other pages.")


def _status(src: Db2Source, job: Job, needs: str) -> None:
    """Right end of the scope bar: saved time and the re-run / refresh actions, or a live progress bar while running."""
    if job.active:
        _live_progress(src, needs, src.database in job.objects)
        return
    if job.status == "error":
        st.error(f"Assessment failed: {job.error}", icon=":material/error:")
    else:
        st.caption(f":material/check_circle: Assessment saved {time.strftime('%H:%M', time.localtime(job.finished))}"
                   f" · {'workload sampled for ' + str(job.window_s) + ' s' if job.sample_on else 'no workload sampling'}")
    if job.status == "done":
        if needs == "objects":
            if st.button(":blue[Refresh objects]", icon=":material/database_search:", key="db2_refresh_objects",
                         help="Re-reads tables, views, routines and sizes. Keeps the workload measured earlier."):
                start_assessment(src, databases=_instance_databases(src), force=True, mode="objects", **_sample_settings())
                st.rerun()
        elif st.button(":blue[Re-run assessment]", icon=":material/refresh:", key="db2_rerun"):
            _confirm_rerun(src, job.window_s)
    elif st.button(":orange[Retry]", icon=":material/refresh:", key="db2_rerun"):
        start_assessment(src, databases=_instance_databases(src), force=True, **_sample_settings())
        st.rerun()


def _cfg_from_form(docker_mode: bool) -> dict:
    """Read the popup widgets into a plain dict (the connection settings)."""
    s = st.session_state
    if docker_mode:
        container = s.get("db2_container_pick") or s.get("db2_container_text") or ""
        return dict(container=container, host="", port=50000, user="", password="")
    return dict(container="", host=s.get("db2_host", ""), port=int(s.get("db2_port", 50000)),
                user=s.get("db2_user", ""), password=s.get("db2_pw", ""))


def _cfg_key(cfg: dict) -> tuple:
    return (cfg["container"], cfg["host"], cfg["port"], cfg["user"], cfg["password"])


def _label(conn: Optional[dict]) -> tuple:
    """(button label, state) for the header status button."""
    if not conn:
        return ":red[●] Not connected", "off"
    db = st.session_state.get("db2_database_pick") or ""
    return f":green[●] {db + ' · ' if db else ''}Connected", "on"


@st.dialog("Database connection", width="medium")
def _connection_dialog() -> None:
    conn = st.session_state.get("db2_conn")
    editing = st.session_state.get("db2_editing", False)
    if conn and not editing:
        cfg = conn["cfg"]
        database = st.session_state.get("db2_database_pick") or ""
        st.markdown(":green[●] **Connected**")
        rows = {"Server": cfg["container"] or f"{cfg['host']}:{cfg['port']}",
                "Database": database or "-",
                "User": cfg["user"] or ("instance user" if cfg["container"] else "-"),
                "Db2 version": conn.get("version") or "-",
                "Last assessed": _last_assessed(cfg, database) if database else "-"}
        for k, v in rows.items():
            a, b = st.columns([1, 2])
            a.caption(k)
            b.markdown(f"**{v}**")
        edit, disc = st.columns(2)
        if edit.button(":blue[Edit connection]", icon=":material/edit:", width="stretch", key="db2_edit"):
            st.session_state["db2_editing"] = True
            st.rerun(scope="fragment")
        if disc.button(":red[Disconnect]", icon=":material/link_off:", width="stretch", key="db2_disconnect"):
            for k in ("db2_conn", "db2_test", "db2_editing"):
                st.session_state.pop(k, None)
            st.rerun()
        return

    # only a test made with the current settings counts; editing a field makes an older result stale
    cfg = _cfg_from_form(st.session_state.get("db2_mode", "Docker") == "Docker")
    test = st.session_state.get("db2_test")
    test = test if test and test["key"] == _cfg_key(cfg) else None
    passed = bool(test and test["ok"])

    st.markdown(":green[●] **Test passed**" if passed else ":red[●] **Test failed**" if test else ":red[●] **Not connected**")
    mode = st.segmented_control("Connection type", ["Docker", "TCP (ibm_db)"], default="Docker", required=True,
                                key="db2_mode", width="stretch", **_KEEP)
    docker_mode = mode == "Docker"
    if docker_mode:
        found = _containers()
        c1, c2 = st.columns(2)
        with c1:
            if found:
                st.selectbox("Container", found, accept_new_options=True, key="db2_container_pick", **_KEEP,
                             help="Running Db2 containers found via docker. Type a name to use another.")
            else:
                st.text_input("Container", key="db2_container_text", placeholder="db2", **_KEEP,
                              help="No running Db2 container detected. Start it, or type its name.")
        c2.text_input("Instance user", value="db2inst1", key="db2_instance_user", disabled=True)
        st.text_input("Database", key="db2_docker_db", placeholder="Listed after Connect", disabled=True)
        st.caption("Running Db2 containers are detected through docker. Type a name to use another.")
    else:
        c1, c2 = st.columns([3, 1])
        c1.text_input("Host", key="db2_host", **_KEEP)
        c2.number_input("Port", value=50000, step=1, key="db2_port", **_KEEP)
        c3, c4 = st.columns(2)
        c3.text_input("Database", key="db2_tcp_db", **_KEEP, help="Db2 cannot list databases over TCP. Type the database name.")
        c4.text_input("User", key="db2_user", **_KEEP)
        st.text_input("Password", type="password", key="db2_pw", **_KEEP)
    st.caption("Test first. Connect unlocks when the test passes. The password stays in this browser session only.")

    cfg = _cfg_from_form(docker_mode)
    if test and not test["ok"]:
        st.error(test["msg"], title="Test failed.", icon=":material/error:")
    elif passed:
        st.success(test["msg"], title="Test passed.", icon=":material/check_circle:")

    st.divider()
    run_test, _, cancel, connect = st.columns([3, 1, 2, 2])
    can_test = bool(cfg["container"] or (cfg["host"] and st.session_state.get("db2_tcp_db", "").strip()))
    if run_test.button(":blue[Test connection]", icon=":material/network_check:", width="stretch", key="db2_test_btn", disabled=not can_test):
        t0 = time.time()
        typed = st.session_state.get("db2_tcp_db", "").strip()
        try:
            with st.spinner("Testing"):
                dbs = list_databases(Db2Source(**cfg))
                if not dbs and not docker_mode and typed:
                    dbs = [typed]
                if not docker_mode:  # TCP: list_databases does not connect, so prove the login and catalog access here
                    run_sql(Db2Source(database=typed, **cfg), ["current server"], "from sysibm.sysdummy1")
                    run_sql(Db2Source(database=typed, **cfg), ["schemaname"], "from syscat.schemata fetch first 1 rows only")
                version = _probe(Db2Source(database=dbs[0] if dbs else typed, **cfg))
            ms = int((time.time() - t0) * 1000)
            parts = [f"Db2 {version}" if version else "", f"reachable in {ms} ms",
                     f"{len(dbs)} database(s) listed" if dbs else "", "catalog readable" if version else ""]
            st.session_state["db2_test"] = dict(ok=True, key=_cfg_key(cfg), dbs=dbs, version=version,
                                                msg=" · ".join(p for p in parts if p) + ". Press Connect to start the assessment.")
        except (Db2Error, ValueError, OSError) as exc:
            st.session_state["db2_test"] = dict(ok=False, key=_cfg_key(cfg), dbs=[], version="", msg=f"{exc}")
        st.rerun(scope="fragment")
    if cancel.button("Cancel", width="stretch", key="db2_cancel"):
        if conn:  # editing a connected database: back to its summary
            st.session_state.pop("db2_editing", None)
            st.rerun(scope="fragment")
        st.rerun()
    if connect.button("Connect", type="primary", width="stretch", key="db2_connect_btn", disabled=not passed):
        st.session_state["db2_conn"] = {"cfg": cfg, "databases": list(test["dbs"]), "version": test.get("version", "")}
        st.session_state.pop("db2_editing", None)
        _containers.clear()
        st.rerun()


def connection_header(title: str, caption: str) -> None:
    """Page title, caption and the top-right connection status button (opens the connection popup). Usable on any page."""
    with st.container(horizontal=True, vertical_alignment="top"):
        with st.container(width="stretch"):
            st.title(title)
            st.caption(caption)
        label, _state = _label(st.session_state.get("db2_conn"))
        if st.button(label, key="db2_status_btn", icon=":material/expand_more:", icon_position="right", width="content"):
            _connection_dialog()


def connection_form(title: str, caption: str, needs: str = "result") -> Optional[Db2Source]:
    """Render the page header (title, caption, status button) and, once connected, the scope bar.

    Returns the chosen source once connected and a schema is picked, else None.
    `needs` is "objects" for pages that only need the catalog (shown earlier) or "result" for the full analysis.
    """
    connection_header(title, caption)
    conn = st.session_state.get("db2_conn")
    if not conn:
        return None

    cfg = conn["cfg"]
    dbs = conn["databases"]
    with st.container(horizontal=True, vertical_alignment="bottom"):
        if dbs:
            if st.session_state.get("db2_database_pick") not in dbs:
                st.session_state.pop("db2_database_pick", None)
            database = st.selectbox("Database", dbs, key="db2_database_pick", width=220, **_KEEP)
        else:
            database = st.text_input("Database", key="db2_database_text", width=220, **_KEEP,
                                     help="Db2 did not list databases. Type the database name.")
        if not database:
            return None
        src = Db2Source(database=database, **cfg)
        # one job per instance: picking a schema or switching database later reuses it
        job = get_job(src) or start_assessment(src, databases=_instance_databases(src), **_sample_settings())
        try:
            schemas = _schemas(conn_key(src), src)
        except (Db2Error, ValueError, OSError) as exc:
            st.error(f"Could not list schemas of {database}: {exc}", icon=":material/error:")
            return None
        if not schemas:
            st.warning(f"{database} has no user schemas with objects.", icon=":material/folder_off:")
            return None
        options = ["All schemas"] + list(schemas)
        if st.session_state.get("db2_schema_pick") not in options:
            st.session_state.pop("db2_schema_pick", None)
        pick = st.selectbox("Schema", options, key="db2_schema_pick", width=220, **_KEEP,
                            help=f"{len(schemas)} schemas in {database}. All schemas, or one schema to filter the pages.")
        src.schema = "" if pick == "All schemas" else pick
        with st.container(width="stretch", horizontal=True, vertical_alignment="center", horizontal_alignment="right"):
            if not job.active:
                _status(src, job, needs)
    if job.active:
        _status(src, job, needs)
    return src
