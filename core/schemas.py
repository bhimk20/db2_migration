"""
Dataset schemas and signature definitions based on schema.md.
Used for automatic dataset recognition based on filename keyword matching.
"""

import re

KNOWN_SCHEMAS = {
    "ARM SERVICE NOW FILE": {
        "description": "Application inventory, ownership, criticality, and metadata",
        "key_columns": [
            "Number", "Name", "Business criticality", "Install Status", 
            "Environment", "Application family", "IT Application owner"
        ],
        "primary_id": "Number",
        "keyword": "ARM Service now"
    },
    "BA-AS-A-SERVER": {
        "description": "Business application to service to server mapping",
        "key_columns": [
            "u_business_application_1.number", "u_server_1.fqdn", 
            "u_server_1.ip_address", "u_business_application_1", "u_server_1"
        ],
        "primary_id": "u_business_application_1.number",
        "keyword": "ba_as_server"
    },
    "CMDB-CI-SERVER": {
        "description": "Enterprise configuration database (physical & cloud servers)",
        "key_columns": [
            "fqdn", "cpu_core_count", "ram", "disk_space", "operational_status", "name"
        ],
        "primary_id": "fqdn",
        "keyword": "cmdb_ci_server"
    }
}


def normalize_name(text: str) -> str:
    """Converts string to lowercase and removes all non-alphanumeric special characters."""
    return re.sub(r'[^a-z0-9]', '', str(text).lower())


def check_filename_includes(filename: str, keyword: str) -> bool:
    """
    Checks whether a filename includes a keyword using a lowercase match
    with special characters removed.
    """
    clean_filename = normalize_name(filename)
    clean_keyword = normalize_name(keyword)
    return clean_keyword in clean_filename


# Columns the app actually reads from each dataset (see core/app_lookup.py).
# Content detection scores a file against these only, so extra or missing
# columns outside this list never matter. "anchors": each group needs at least
# one hit, which keeps a file from matching on generic columns alone.
USED_COLUMNS = {
    "ARM SERVICE NOW FILE": {
        "columns": ["Number", "Name", "Environment", "Business criticality",
                    "Install Status", "IT Application owner", "Architecture type"],
        "anchors": [["Number"], ["Install Status", "Business criticality", "IT Application owner", "Architecture type", "Environment"]],
    },
    "BA-AS-A-SERVER": {
        "columns": ["u_business_application_1.number", "u_business_application_1", "u_server_1.fqdn",
                    "u_server_1.ip_address", "u_server_1.virtual", "u_server_1.environment", "u_server_1.os"],
        "anchors": [["u_business_application_1.number", "u_business_application_1"], ["u_server_1.fqdn", "u_server_1.ip_address"]],
    },
    "CMDB-CI-SERVER": {
        "columns": ["fqdn", "name", "cpu_core_count", "ram", "disk_space", "os"],
        "anchors": [["fqdn"], ["cpu_core_count", "ram", "disk_space"]],
    },
    "RV_TOOLS": {
        "columns": ["VM", "DNS Name", "CPUs", "Memory", "Total disk capacity MiB",
                    "In Use MiB", "OS according to the configuration file"],
        "anchors": [["VM", "DNS Name"], ["CPUs", "Memory", "Total disk capacity MiB"]],
    },
    "AXONIUS DEVICES": {
        "columns": ["Aggregated: Preferred Host Name (FQDN)", "Aggregated: Preferred Total CPU Cores",
                    "Aggregated: Preferred Total RAM (GB)", "Aggregated: Preferred Total Disk Space (GB)",
                    "Aggregated: Preferred OS: Full String"],
        "anchors": [["Aggregated: Preferred Host Name (FQDN)"]],
    },
}

MIN_MATCH = 0.5      # share of the used columns that must be present
MIN_MARGIN = 0.15    # winner must beat the runner-up by this much


def score_columns(columns):
    """Returns {schema: share of that schema's used columns present}, anchors enforced."""
    cols = {normalize_name(c) for c in columns}
    scores = {}
    for schema, spec in USED_COLUMNS.items():
        used = [normalize_name(c) for c in spec["columns"]]
        if not all(any(normalize_name(a) in cols for a in group) for group in spec["anchors"]):
            continue
        scores[schema] = sum(1 for c in used if c in cols) / len(used)
    return scores


def detect_schema_from_columns(columns):
    """
    Identifies the dataset from its column headers, ignoring the file name.
    Only the columns the app uses count, so a file missing unused columns still
    matches. Returns a schema key, or None when no clear winner exists.
    """
    ranked = sorted(score_columns(columns).items(), key=lambda kv: kv[1], reverse=True)
    if not ranked or ranked[0][1] < MIN_MATCH:
        return None
    if len(ranked) > 1 and ranked[0][1] - ranked[1][1] < MIN_MARGIN:
        return None
    return ranked[0][0]


# Columns the app cannot work without. A tuple means "any one of these".
REQUIRED_COLUMNS = {
    "ARM SERVICE NOW FILE": ["Number"],
    "BA-AS-A-SERVER": ["u_business_application_1.number", "u_server_1.fqdn"],
    "CMDB-CI-SERVER": ["fqdn", "cpu_core_count", "ram", "disk_space"],
    "RV_TOOLS": [("DNS Name", "VM"), "CPUs", "Memory", "Total disk capacity MiB"],
}


def missing_required_columns(schema, columns):
    """Returns the required columns absent from `columns` for this schema (empty = OK)."""
    have = {normalize_name(c) for c in columns}
    missing = []
    for req in REQUIRED_COLUMNS.get(schema, []):
        options = req if isinstance(req, tuple) else (req,)
        if not any(normalize_name(o) in have for o in options):
            missing.append(" or ".join(options))
    return missing


def resolve_schema(filename, columns=None, expected_schema=None):
    """
    Decides which dataset a file is. Column content wins over file name, since
    names are not reliable. Falls back to the file name, then expected_schema.
    """
    if columns is not None:
        by_cols = detect_schema_from_columns(columns)
        if by_cols:
            return by_cols
    by_name = detect_schema(filename)
    if by_name != "Custom / Unknown":
        return by_name
    return expected_schema or by_name


def detect_schema(filename_or_text):
    """
    Identifies the dataset schema based on lowercase match with special characters removed:
    - 'ba_as_server' -> BA-AS-A-SERVER
    - 'cmdb_ci_server' -> CMDB-CI-SERVER
    - 'ARM Service now' (or 'arm' and 'service') -> ARM SERVICE NOW FILE
    """
    if not isinstance(filename_or_text, str):
        # Fallback if an iterable of column names was passed
        col_str = " ".join([str(c) for c in filename_or_text]).lower()
        clean_cols = normalize_name(col_str)
        if "u_business_application_1" in col_str or "baasserver" in clean_cols:
            return "BA-AS-A-SERVER"
        elif "cmdbciserver" in clean_cols or ("cpu_core_count" in col_str and "fqdn" in col_str):
            return "CMDB-CI-SERVER"
        elif "armservicenow" in clean_cols or ("arm" in col_str and "service" in col_str):
            return "ARM SERVICE NOW FILE"
        return "Custom / Unknown"

    clean = normalize_name(filename_or_text)

    if check_filename_includes(clean, "ba_as_server") or check_filename_includes(clean, "ba_as_a_server"):
        return "BA-AS-A-SERVER"
    elif check_filename_includes(clean, "cmdb_ci_server"):
        return "CMDB-CI-SERVER"
    elif check_filename_includes(clean, "rvtools"):
        return "RV_TOOLS"
    elif check_filename_includes(clean, "axonius"):
        return "AXONIUS DEVICES"
    elif check_filename_includes(clean, "ARM Service now") or ("arm" in clean and "service" in clean):
        return "ARM SERVICE NOW FILE"

    return "Custom / Unknown"

