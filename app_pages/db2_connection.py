"""
Shared Db2 connection panel used by the DB2 explorer and DB2 assessment pages (not a page itself).

The page header carries a status button (top right). It opens a popup: pick Docker or TCP, Test, then Connect.
Once connected, the database and schema pickers sit in a bar under the header and a background assessment starts
on its own. Its result is kept, so moving between pages or coming back later does not repeat any work.
"""

import copy
import json
import re
import time
from typing import Optional

import streamlit as st

from core.db2_jobs import DEFAULT_INTERVAL_S, DEFAULT_WINDOW_S, Job, conn_key, get_job, start_assessment
from core.db2_metrics import Db2Error, Db2Source, list_containers, list_databases, list_schemas, run_sql
from core.path_manager import APP_DIR

_KEEP = dict(persist_state="session")  # widget values survive page changes
CONN_FILE = APP_DIR / "db2_connection.json"
_MEMORY_CONN: Optional[dict] = None


@st.cache_data(ttl=15, show_spinner=False)
def _containers() -> list:
    return list_containers()


@st.cache_data(ttl=15, show_spinner=False)
def _container_databases(container: str, instance_user: str = "db2inst1") -> list:
    if not container:
        return []
    try:
        return list_databases(Db2Source(container=container, instance_user=instance_user))
    except (Db2Error, ValueError, OSError):
        return []


@st.cache_data(ttl=300, show_spinner=False)
def _schemas(key: str, _src: Db2Source) -> list:
    return list_schemas(_src)


def _sample_settings() -> dict:
    s = st.session_state
    return dict(sample_on=s.get("db2_sample_on", False), interval_s=int(s.get("db2_interval", DEFAULT_INTERVAL_S)),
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


def _save_connection(conn: dict, database: str = "", schema: str = "") -> None:
    """Keep the active connection in process memory (survives page refresh) and save non-secret fields to disk."""
    global _MEMORY_CONN
    _MEMORY_CONN = {"conn": copy.deepcopy(conn), "database": database, "schema": schema}
    try:
        CONN_FILE.parent.mkdir(parents=True, exist_ok=True)
        safe_cfg = {k: v for k, v in conn["cfg"].items() if k != "password"}
        payload = {
            "cfg": safe_cfg,
            "databases": list(conn.get("databases") or []),
            "version": conn.get("version", ""),
            "database": database,
            "schema": schema,
        }
        CONN_FILE.write_text(json.dumps(payload), encoding="utf-8")
    except OSError:
        pass


def _clear_saved_connection() -> None:
    """Clear both in-memory and on-disk saved connection state on explicit Disconnect."""
    global _MEMORY_CONN
    _MEMORY_CONN = None
    try:
        CONN_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def _apply_restored(conn: dict, database: str, schema: str) -> None:
    s = st.session_state
    s["db2_conn"] = conn
    cfg = conn["cfg"]
    if cfg.get("container"):
        s["db2_mode"] = "Docker"
        s["db2_container_pick"] = cfg["container"]
        s["db2_container_text"] = cfg["container"]
    else:
        s["db2_mode"] = "TCP (ibm_db)"
        s["db2_host"] = cfg.get("host", "")
        s["db2_port"] = int(cfg.get("port", 50000))
        s["db2_user"] = cfg.get("user", "")
        if database:
            s["db2_tcp_db"] = database
    if database:
        s["db2_database_pick"] = database
    if schema:
        s["db2_schema_pick"] = schema


def _restore_connection() -> None:
    """Keep active connection across browser page refreshes; on app restart, stay disconnected and pre-fill credentials."""
    s = st.session_state
    if "db2_conn" in s or s.get("_db2_restored"):
        return
    s["_db2_restored"] = True

    if _MEMORY_CONN is not None:
        _apply_restored(
            copy.deepcopy(_MEMORY_CONN["conn"]),
            _MEMORY_CONN.get("database", ""),
            _MEMORY_CONN.get("schema", ""),
        )
        return

    if not CONN_FILE.exists():
        return
    try:
        payload = json.loads(CONN_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    cfg = payload.get("cfg") or {}
    if cfg.get("container"):
        s["db2_mode"] = "Docker"
        s["db2_container_pick"] = cfg["container"]
        s["db2_container_text"] = cfg["container"]
        if payload.get("database"):
            s["db2_dialog_db"] = payload["database"]
    elif cfg.get("host"):
        s["db2_mode"] = "TCP (ibm_db)"
        s["db2_host"] = cfg.get("host", "")
        s["db2_port"] = int(cfg.get("port", 50000))
        s["db2_user"] = cfg.get("user", "")
        if payload.get("database"):
            s["db2_tcp_db"] = payload["database"]


def _last_assessed(cfg: dict, database: str) -> str:
    job = get_job(Db2Source(database=database, **cfg))
    if not job or not job.finished:
        return "Not assessed yet"
    day = time.strftime("%Y-%m-%d", time.localtime(job.finished))
    when = "Today" if day == time.strftime("%Y-%m-%d") else day
    return f"{when}, {time.strftime('%H:%M', time.localtime(job.finished))}"


@st.dialog("Re-run assessment?")
def _confirm_rerun(src: Db2Source, window_s: int) -> None:
    s = st.session_state
    cfg = _sample_settings()
    sample_on = st.toggle(
        "Sample workload",
        value=bool(cfg["sample_on"]),
        key="db2_rerun_sample_on",
        help="Measures CPU, IOPS, and connections over the sampling window.",
    )
    c1, c2 = st.columns(2)
    interval = c1.number_input(
        "Seconds per sample",
        min_value=5,
        max_value=3600,
        value=cfg["interval_s"],
        step=5,
        key="db2_dlg_interval",
        disabled=not sample_on,
        help="Gap between two readings. Short gaps catch brief spikes; long gaps average them out.",
    )
    window = c2.number_input(
        "Sampling window (seconds)",
        min_value=10,
        max_value=86400,
        value=cfg["window_s"],
        step=10,
        key="db2_dlg_window",
        disabled=not sample_on,
        help="Total time to sample. Number of samples = window / seconds per sample.",
    )
    n_samples = -(-int(window) // int(interval))
    if sample_on and n_samples < 10:
        st.caption(f":material/info: {n_samples} sample(s). Use 20 or more for a meaningful P95.")
    refresh_objects = st.toggle(
        "Refresh objects",
        value=False,
        key="db2_rerun_refresh_objects",
        help="Re-reads tables, views, routines, and tablespace sizes from Db2.",
    )
    if sample_on and refresh_objects:
        st.caption(f"Re-reads all objects and measures workload for about {int(window)} seconds.")
    elif sample_on:
        st.caption(f"Keeps existing objects and measures workload for about {int(window)} seconds.")
    elif refresh_objects:
        st.caption("Re-reads all objects without sampling workload (clears previous workload samples).")
    else:
        st.caption("Keeps existing objects and clears workload samples.")
    confirm, cancel = st.columns(2)
    if confirm.button("Re-run", type="primary", width="stretch", key="db2_rerun_confirm"):
        s["db2_sample_on"] = sample_on
        s["db2_interval"] = int(interval)
        s["db2_window"] = int(window)
        mode = "full" if refresh_objects else "workload"
        start_assessment(
            src,
            databases=_instance_databases(src),
            force=True,
            mode=mode,
            sample_on=sample_on,
            interval_s=int(interval),
            window_s=int(window),
        )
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
        else:
            if st.button(":blue[Re-run assessment]", icon=":material/refresh:", key="db2_rerun"):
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
    if conn["cfg"].get("container"):
        db = st.session_state.get("db2_database_pick") or ""
    else:
        dbs = conn.get("databases") or []
        db = dbs[0] if dbs else ""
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
            _clear_saved_connection()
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
        docker_dbs = list(test["dbs"]) if passed else _container_databases(cfg["container"], cfg.get("instance_user") or "db2inst1")
        if docker_dbs:
            cur_db = st.session_state.get("db2_database_pick")
            if st.session_state.get("db2_dialog_db") not in docker_dbs:
                st.session_state["db2_dialog_db"] = cur_db if cur_db in docker_dbs else None
            st.selectbox(
                "Database (optional)",
                docker_dbs,
                index=None,
                placeholder="Optional — pick now or switch after connecting",
                key="db2_dialog_db",
                help="Optional. Databases found in this container; you can also switch databases from the top bar after connecting.",
            )
        else:
            st.text_input("Database (optional)", key="db2_docker_db",
                          placeholder="Optional — listed after Test / Connect", disabled=True)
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
                if docker_mode and not dbs:
                    raise Db2Error(f"No local databases found in container '{cfg['container']}'.")
                if not dbs and not docker_mode and typed:
                    dbs = [typed]
                chosen = st.session_state.get("db2_dialog_db") if docker_mode else None
                probe_db = chosen if (chosen and chosen in dbs) else (dbs[0] if dbs else typed)
                run_sql(Db2Source(database=probe_db, **cfg), ["current server"], "from sysibm.sysdummy1")
                run_sql(Db2Source(database=probe_db, **cfg), ["schemaname"], "from syscat.schemata fetch first 1 rows only")
                version = _probe(Db2Source(database=probe_db, **cfg))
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
        new_conn = {"cfg": cfg, "databases": list(test["dbs"]), "version": test.get("version", "")}
        st.session_state["db2_conn"] = new_conn
        picked = st.session_state.get("db2_dialog_db")
        if docker_mode and picked in test["dbs"]:
            st.session_state["db2_database_pick"] = picked
        init_db = (picked if docker_mode and picked in test["dbs"] else (test["dbs"][0] if test["dbs"] else ""))
        _save_connection(new_conn, database=init_db, schema=st.session_state.get("db2_schema_pick", ""))
        st.session_state.pop("db2_editing", None)
        _containers.clear()
        _container_databases.clear()
        st.rerun()


def page_header(title: str, caption: str) -> None:
    """Page title and caption for non-Db2 pages (no Db2 connection status button)."""
    st.title(title)
    st.caption(caption)


def connection_header(title: str, caption: str) -> None:
    """Page title, caption and the top-right connection status button (opens the connection popup). Usable on any page."""
    _restore_connection()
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
        with st.container(border=True):
            st.markdown("**Connect to a Db2 instance**")
            st.caption("Connect to a local Docker Db2 container or a remote Db2 server over TCP to inspect objects, sample workload metrics, and size your Azure PostgreSQL target.")
            if st.button("Connect to Db2", type="primary", icon=":material/database:", key="db2_onboard_connect"):
                _connection_dialog()
        return None

    cfg = conn["cfg"]
    is_docker = bool(cfg.get("container"))
    if is_docker:
        dbs = conn.get("databases") or []
        if not dbs:
            dbs = _container_databases(cfg["container"], cfg.get("instance_user") or "db2inst1")
            if dbs:
                conn["databases"] = dbs
    else:
        dbs = conn.get("databases") or []

    with st.container(border=True):
        with st.container(horizontal=True, vertical_alignment="bottom"):
            if is_docker:
                if dbs:
                    if st.session_state.get("db2_database_pick") not in dbs:
                        st.session_state.pop("db2_database_pick", None)
                    database = st.selectbox(
                        "Database",
                        dbs,
                        key="db2_database_pick",
                        width=220,
                        **_KEEP,
                        help=f"{len(dbs)} database(s) in container `{cfg['container']}`.",
                    )
                else:
                    database = st.text_input(
                        "Database",
                        key="db2_database_text",
                        width=220,
                        **_KEEP,
                        help="No databases listed in container. Type the database name.",
                    )
            else:
                tcp_db = (dbs[0] if dbs else "") or st.session_state.get("db2_tcp_db", "").strip()
                database = st.text_input(
                    "Database",
                    value=tcp_db,
                    disabled=True,
                    key="db2_database_tcp_ro",
                    width=220,
                    help="TCP/IP connects to one database at a time. Click Connected (top right) -> Edit connection to switch.",
                )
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
            if _MEMORY_CONN is None or _MEMORY_CONN.get("database") != database or _MEMORY_CONN.get("schema") != pick:
                _save_connection(conn, database=database, schema=pick)
            with st.container(width="stretch", horizontal=True, vertical_alignment="center", horizontal_alignment="right"):
                if not job.active:
                    _status(src, job, needs)
        if job.active:
            _status(src, job, needs)
    return src
