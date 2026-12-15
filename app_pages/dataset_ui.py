"""Shared dataset loading and status panel used by App sizing and Dataset explorer."""

import streamlit as st

from core.dataset_loader import load_dataset_from_source, load_sample_data
from core.path_manager import clear_persistent_paths, expand_user_paths, scan_default_local_files

REQUIRED_DATASETS = [
    ("ARM Service Now", "ARM SERVICE NOW FILE", "ARM Service now"),
    ("BA_AS_SERVER", "BA-AS-A-SERVER", "ba_as_server"),
    ("CMDB_CI_SERVER", "CMDB-CI-SERVER", "cmdb_ci_server"),
]


def dataset_manager_panel() -> None:
    """Render the collapsible dataset loader and 3-column required dataset status cards."""
    if "uploader_version" not in st.session_state:
        st.session_state.uploader_version = 0

    loaded_schemas = {v.get("detected_schema") for v in st.session_state.datasets.values()}
    loaded_count = sum(1 for _, schema_key, _ in REQUIRED_DATASETS if schema_key in loaded_schemas)
    all_ready = loaded_count == len(REQUIRED_DATASETS)
    label = (
        f"Datasets ready · {loaded_count}/3 required loaded"
        if all_ready
        else "Load datasets (required files missing)"
    )

    with st.expander(label, expanded=not all_ready, icon=":material/dataset:"):
        with st.container(horizontal=True, vertical_alignment="center"):
            with st.container(width="stretch"):
                st.caption("Point to your Excel or CSV files on this computer or drop them below. Each file is detected by schema.")
            with st.container(horizontal=True, width="content"):
                if st.button(
                    "Load local",
                    icon=":material/bolt:",
                    key="ds_load_local",
                    help="Load detected files from local system and save paths",
                ):
                    scanned = scan_default_local_files()
                    slot_schemas = {"arm": "ARM SERVICE NOW FILE", "ba": "BA-AS-A-SERVER", "cmdb": "CMDB-CI-SERVER"}
                    for s_key, s_path in scanned.items():
                        if s_path and s_path.exists():
                            load_dataset_from_source(s_path, expected_schema=slot_schemas.get(s_key), slot_key=s_key)
                    st.session_state.active_app_num = ""
                    st.session_state["wiz_app"] = ""
                    st.session_state["wiz_step"] = 1
                    st.rerun()
                if st.button(
                    "Sample data",
                    icon=":material/science:",
                    key="ds_sample_data",
                    help="Load built-in mock datasets",
                ):
                    load_sample_data()
                    st.session_state.active_app_num = ""
                    st.session_state["wiz_app"] = ""
                    st.session_state["wiz_step"] = 1
                    st.rerun()
                if st.button(
                    "Clear all",
                    icon=":material/delete:",
                    key="ds_clear_all",
                    help="Clear all loaded datasets and saved path configuration",
                ):
                    st.session_state.datasets.clear()
                    clear_persistent_paths()
                    st.session_state.active_app_num = ""
                    st.session_state["wiz_app"] = ""
                    st.session_state["wiz_step"] = 1
                    st.session_state.pop("last_upload_names", None)
                    st.session_state.uploader_version += 1
                    st.rerun()

        col_paths, col_upload = st.columns(2, gap="medium")
        with col_paths:
            path_text = st.text_area(
                "Local file or folder paths",
                key="local_paths_text",
                persist_state="session",
                height=100,
                placeholder="C:\\data\\cmdb_ci_server.xlsx or /Users/me/exports",
                help="One path per line. A file loads directly. A folder is scanned (not its sub-folders) for .xlsx, .xls and .csv files. Quotes around the path are fine.",
            )
            if st.button(
                "Load files",
                type="primary",
                icon=":material/folder_open:",
                key="ds_load_files",
                help="Load the files and folders listed above",
            ):
                if not path_text.strip():
                    st.warning("Enter at least one file or folder path first.")
                else:
                    found_files, path_errors = expand_user_paths(path_text)
                    loaded_files_count = 0
                    skipped_count = 0
                    for path, from_folder in found_files:
                        prev_datasets = dict(st.session_state.datasets)
                        if load_dataset_from_source(path):
                            new_schema = st.session_state.datasets[path.name]["detected_schema"]
                            if from_folder and new_schema == "Custom / Unknown":
                                if path.name in prev_datasets:
                                    st.session_state.datasets[path.name] = prev_datasets[path.name]
                                else:
                                    del st.session_state.datasets[path.name]
                                skipped_count += 1
                                continue
                            loaded_files_count += 1
                            if new_schema != "Custom / Unknown":
                                for k in [k for k, v in st.session_state.datasets.items()
                                          if v.get("detected_schema") == new_schema and k != path.name]:
                                    del st.session_state.datasets[k]
                        else:
                            path_errors.append(f"Could not load: {path}")
                    st.session_state["path_load_report"] = {
                        "loaded": loaded_files_count,
                        "skipped": skipped_count,
                        "errors": path_errors,
                    }
                    st.session_state.active_app_num = ""
                    st.session_state["wiz_app"] = ""
                    st.session_state["wiz_step"] = 1
                    st.rerun()

            path_report = st.session_state.pop("path_load_report", None)
            if path_report:
                if path_report["loaded"]:
                    st.success(f"Loaded {path_report['loaded']} file(s) from paths.", icon=":material/check_circle:")
                if path_report["skipped"]:
                    st.caption(f"Skipped {path_report['skipped']} file(s) in folders whose names match no known schema.")
                if path_report["errors"]:
                    st.warning("\n".join(f"- {line}" for line in path_report["errors"]), icon=":material/warning:")

        with col_upload:
            uploaded_files = st.file_uploader(
                "Drag-and-drop upload",
                type=["xlsx", "xls", "csv"],
                accept_multiple_files=True,
                key=f"uploader_all_{st.session_state.uploader_version}",
                help="One upload for every dataset. Files are matched to datasets by their column headers, falling back to file name. Files missing required columns are rejected.",
            )
            cur_names = [f.name for f in uploaded_files]
            prev_names = st.session_state.get("last_upload_names", [])
            if cur_names != prev_names:
                for name in prev_names:
                    if name not in cur_names:
                        st.session_state.datasets.pop(name, None)
                for f in uploaded_files:
                    if f.name not in prev_names:
                        if load_dataset_from_source(f):
                            schema = st.session_state.datasets[f.name]["detected_schema"]
                            if schema != "Custom / Unknown":
                                for k in [k for k, v in st.session_state.datasets.items()
                                          if v.get("detected_schema") == schema and k != f.name]:
                                    del st.session_state.datasets[k]
                st.session_state["last_upload_names"] = cur_names
                st.session_state.active_app_num = ""
                st.session_state["wiz_app"] = ""
                st.rerun()

        for msg in st.session_state.pop("load_rejections", []):
            st.error(msg, icon=":material/block:")

        status_cols = st.columns(3)
        for col, (ds_label, schema_key, keyword) in zip(status_cols, REQUIRED_DATASETS):
            with col:
                with st.container(border=True, height="stretch"):
                    st.markdown(f"**{ds_label}**")
                    meta_entry = next(
                        ((k, v) for k, v in st.session_state.datasets.items() if v.get("detected_schema") == schema_key),
                        None,
                    )
                    if meta_entry:
                        fname, meta = meta_entry
                        st.badge("Loaded", icon=":material/check_circle:", color="green")
                        st.caption(f"`{fname}` | Rows: **{len(meta['df']):,}**")
                    else:
                        st.badge("Missing", icon=":material/warning:", color="orange")
                        st.caption(f"Upload a file with the {ds_label} columns (or `{keyword}` in its name).")
