"""
IBM Db2 metrics collector and analyzer.

Collects sizing inputs from a Db2 database (read-only queries) and turns them into the keyword
arguments of `azure_recommender.recommend_azure_postgresql`, plus a list of migration findings.

Two ways to reach Db2:
  - container mode: `docker exec <container> su - <instance> -c "db2 ..."` (no driver needed). Uses docker,
    or `wslc` (WSL container CLI) when docker is unavailable; override with env DB2_CONTAINER_CLI
  - driver mode: `ibm_db_dbi` over TCP (optional dependency; imported lazily)

Counters from MON_GET_* are cumulative since database activation, so `collect_sampled` takes
snapshots and works on deltas.

Catalog collectors (`collect_static`, `collect_objects`) cover every user schema of the database. Results are
grouped by schema (`*_by_schema` dicts and a leading `schema` column); system schemas are skipped (`USER_SCHEMA_SQL`).
"""

import importlib.util
import os
import re
import shlex
import shutil
import site
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

SEP = "|"
_IDENT = re.compile(r"^[A-Za-z0-9_$#@.\-]+$")

# Where-fragment on a `schemaname` column: user schemas only (skips SYS*, IBM* and Db2 internal schemas)
USER_SCHEMA_SQL = ("schemaname not like 'SYS%' and schemaname not in ('NULLID','SQLJ','DB2GSE','IBM_RTMON','ADMIN') "
                   "and schemaname not like 'IBM%'")
# `<schema column> in (...)` subquery over the user schemas
_USER_SCHEMAS = f"in (select schemaname from syscat.schemata where {USER_SCHEMA_SQL})"


@dataclass
class Db2Source:
    database: str = "SAMPLE"
    schema: str = "DB2INST1"           # user schema scanned for tables
    container: str = ""                # docker mode when set
    instance_user: str = "db2inst1"
    host: str = ""                     # driver mode when container is empty
    port: int = 50000
    user: str = ""
    password: str = ""

    def validate(self) -> None:
        for label, value in (("database", self.database), ("schema", self.schema),
                             ("container", self.container), ("instance_user", self.instance_user)):
            if value and not _IDENT.match(value):
                raise ValueError(f"Invalid {label}: {value!r}")


class Db2Error(RuntimeError):
    pass


# ---------------------------------------------------------------- execution
_CLI_CANDIDATES = ("docker", "wslc")
_cli_cache: Optional[str] = None


def container_cli() -> str:
    """Container CLI to use: env DB2_CONTAINER_CLI, else the first of docker / wslc that is on PATH and answers
    `ps`. Falls back to the first one on PATH (or docker) so errors name a real command."""
    global _cli_cache
    override = os.environ.get("DB2_CONTAINER_CLI", "").strip()
    if override:
        return override
    if _cli_cache:
        return _cli_cache
    on_path = [c for c in _CLI_CANDIDATES if shutil.which(c)]
    for cli in on_path:
        try:
            if subprocess.run([cli, "ps"], capture_output=True, timeout=15).returncode == 0:
                _cli_cache = cli
                return cli
        except (OSError, subprocess.SubprocessError):
            continue
    return on_path[0] if on_path else _CLI_CANDIDATES[0]


def _run_docker(src: Db2Source, sql: str) -> List[List[str]]:
    script = f"db2 connect to {src.database} >/dev/null && db2 -x {shlex.quote(sql)}"
    cmd = [container_cli(), "exec", src.container, "su", "-", src.instance_user, "-c", script]
    proc = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=120)
    out = proc.stdout.strip()
    # db2 -x exit code 1 = "no rows"; >=2 = error; nonzero with stderr and empty stdout = docker/exec failure
    if proc.returncode >= 2 or (proc.returncode != 0 and not out and proc.stderr.strip()) or "SQL0" in out[:20] or "SQL1" in out[:20]:
        raise Db2Error((out or proc.stderr).strip()[:500])
    return [line.rstrip().split(SEP) for line in out.splitlines() if line.strip()]


_WINDOWS_CLIDRIVER_READY = False
_WINDOWS_DLL_HANDLES: List[Any] = []


def _prepare_windows_clidriver() -> None:
    """Ensure bundled IBM clidriver, CRT, and GSKit DLL dirs are discoverable on Windows."""
    global _WINDOWS_CLIDRIVER_READY
    if sys.platform != "win32" or _WINDOWS_CLIDRIVER_READY:
        return
    _WINDOWS_CLIDRIVER_READY = True

    candidates: List[Path] = []
    for env_var in ("IBM_DB_HOME", "DB2_CLI_DRIVER_INSTALL_PATH"):
        val = os.environ.get(env_var, "").strip()
        if val:
            candidates.append(Path(val))
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "clidriver")
    try:
        spec = importlib.util.find_spec("ibm_db")
    except ValueError:
        spec = None
    if spec and spec.origin:
        origin_dir = Path(spec.origin).resolve().parent
        candidates.extend([origin_dir / "clidriver", origin_dir.parent / "clidriver"])
    site_dirs: List[str] = []
    if hasattr(site, "getsitepackages"):
        site_dirs.extend(site.getsitepackages())
    if hasattr(site, "getusersitepackages"):
        site_dirs.append(site.getusersitepackages())
    for base in site_dirs:
        candidates.append(Path(base) / "clidriver")

    dll_dirs: List[Path] = []
    seen_roots = set()
    for root in candidates:
        try:
            resolved = root.resolve()
        except OSError:
            continue
        if resolved in seen_roots or not resolved.is_dir():
            continue
        seen_roots.add(resolved)
        bin_dir = resolved / "bin"
        if not bin_dir.is_dir():
            continue
        dll_dirs.append(bin_dir)
        icc_dir = bin_dir / "icc64"
        if icc_dir.is_dir():
            dll_dirs.append(icc_dir)
        for crt_dir in sorted(bin_dir.glob("*.CRT")):
            if crt_dir.is_dir():
                dll_dirs.append(crt_dir)

    current_path = os.environ.get("PATH", "")
    path_parts = [p for p in current_path.split(os.pathsep) if p]
    path_norm = {os.path.normcase(os.path.normpath(p)) for p in path_parts}
    append: List[str] = []
    for d in dll_dirs:
        d_str = str(d)
        if hasattr(os, "add_dll_directory"):
            try:
                _WINDOWS_DLL_HANDLES.append(os.add_dll_directory(d_str))
            except OSError:
                pass
        d_norm = os.path.normcase(os.path.normpath(d_str))
        if d_norm not in path_norm:
            path_norm.add(d_norm)
            append.append(d_str)
    if append:
        os.environ["PATH"] = os.pathsep.join(path_parts + append)


def _run_driver(src: Db2Source, sql: str) -> List[List[str]]:
    _prepare_windows_clidriver()
    try:
        import ibm_db_dbi  # type: ignore
    except ImportError as exc:  # pragma: no cover
        raise Db2Error("ibm_db is not installed (pip install ibm_db) and no container was given") from exc
    dsn = (f"DATABASE={src.database};HOSTNAME={src.host};PORT={src.port};PROTOCOL=TCPIP;"
           f"UID={src.user};PWD={src.password};")
    try:
        conn = ibm_db_dbi.connect(dsn, "", "")
    except Exception as exc:  # noqa: BLE001 - driver errors (ibm_db_dbi.Error and friends) become Db2Error
        msg = f"Cannot connect to {src.host}:{src.port}/{src.database}: {str(exc).strip()[:400]}"
        if sys.platform == "win32" and "SQL1042C" in msg:
            msg += (" (Windows: ensure clidriver/bin and clidriver/bin/amd64.VC12.CRT are on PATH, "
                    "or install the Microsoft Visual C++ Redistributable x64.)")
        raise Db2Error(msg) from exc
    try:
        cur = conn.cursor()
        cur.execute(sql)
        # every query is one `a|b|c` string column (see run_sql); split like the docker path does
        return [("" if row[0] is None else str(row[0])).rstrip().split(SEP) for row in cur.fetchall()]
    except Exception as exc:  # noqa: BLE001
        raise Db2Error(str(exc).strip()[:400]) from exc
    finally:
        conn.close()


def run_sql(src: Db2Source, exprs: List[str], tail: str) -> List[List[str]]:
    """Run `select <exprs joined by '|'> <tail>` and return rows split into string fields."""
    src.validate()
    joined = f"||'{SEP}'||".join(f"coalesce(rtrim(cast({e} as varchar(200))),'')" for e in exprs)
    sql = f"select {joined} {tail}"
    return _run_docker(src, sql) if src.container else _run_driver(src, sql)


def _f(value: str, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- static collection
def _grouped_counts(src: Db2Source, schemas: List[str],
                    specs: List[tuple]) -> Dict[str, Dict[str, int]]:
    """{schema: {key: count}} from one grouped query per spec (key, table, schema column, extra condition).
    Every schema in `schemas` gets every key, default 0."""
    keys = [spec[0] for spec in specs]
    out: Dict[str, Dict[str, int]] = {s: dict.fromkeys(keys, 0) for s in schemas}
    for key, table, col, extra in specs:
        rows = run_sql(src, [col, "count(*)"],
                       f"from {table} where {col} {_USER_SCHEMAS}{extra} group by {col}")
        for sch, n in rows:
            out.setdefault(sch, dict.fromkeys(keys, 0))[key] = int(_f(n))
    return out


def collect_static(src: Db2Source) -> Dict[str, Any]:
    """Point-in-time facts: host, sizes, config, inventory, migration risks. Covers all user schemas
    (src.schema is not used)."""
    out: Dict[str, Any] = {"database": src.database}

    r = run_sql(src, ["total_cpus", "total_memory", "os_name", "host_name"],
                "from table(sysproc.env_get_sys_info())")[0]
    out["host"] = {"cpus": _f(r[0]), "ram_gb": _f(r[1]) / 1024.0, "os": r[2], "hostname": r[3]}

    r = run_sql(src, ["service_level", "bld_level"], "from sysibmadm.env_inst_info")[0]
    out["version"] = r[0]

    # '' = all schemas (same convention as the tabname argument). If this call fails on a Db2 version,
    # fall back to one admin_get_tab_info(schema, '') call per user schema.
    tabs = run_sql(src, [
        "t.tabschema", "t.tabname", "coalesce(t.card,-1)", "coalesce(i.data_object_p_size,0)",
        "coalesce(i.index_object_p_size,0)",
        "coalesce(i.long_object_p_size,0)+coalesce(i.lob_object_p_size,0)+coalesce(i.xml_object_p_size,0)",
        "t.tableorg",
    ], f"from syscat.tables t left join table(sysproc.admin_get_tab_info('','')) i "
       f"on i.tabschema=t.tabschema and i.tabname=t.tabname "
       f"where t.type='T' and t.tabschema {_USER_SCHEMAS} order by coalesce(i.data_object_p_size,0) desc")
    tdf = pd.DataFrame(tabs, columns=["schema", "table", "rows", "data_kb", "index_kb", "lob_xml_kb",
                                      "organization"])
    for c in ("rows", "data_kb", "index_kb", "lob_xml_kb"):
        tdf[c] = pd.to_numeric(tdf[c], errors="coerce").fillna(0)
    tdf["total_kb"] = tdf["data_kb"] + tdf["index_kb"] + tdf["lob_xml_kb"]
    out["tables"] = tdf

    ts = run_sql(src, ["tbsp_name", "tbsp_page_size", "tbsp_total_pages", "tbsp_used_pages"],
                 "from table(mon_get_tablespace(null,-2))")
    sdf = pd.DataFrame(ts, columns=["tablespace", "page_size", "total_pages", "used_pages"])
    for c in ("page_size", "total_pages", "used_pages"):
        sdf[c] = pd.to_numeric(sdf[c], errors="coerce").fillna(0)
    sdf["allocated_mb"] = sdf["total_pages"] * sdf["page_size"] / 1048576
    sdf["used_mb"] = sdf["used_pages"] * sdf["page_size"] / 1048576
    out["tablespaces"] = sdf

    bp = run_sql(src, ["bpname", "npages", "pagesize"], "from syscat.bufferpools")
    out["bufferpool_gb"] = sum(_f(n) * _f(p) for _, n, p in bp if _f(n) > 0) / 1024 ** 3

    cfg = run_sql(src, ["name", "value"],
                  "from sysibmadm.dbcfg where name in ('logfilsiz','logprimary','logsecond','self_tuning_mem')")
    out["config"] = {k.strip(): v.strip() for k, v in cfg}

    schemas = list_schemas(src)
    cols = run_sql(src, ["tabschema", "typename", "count(*)"],
                   f"from syscat.columns where tabschema {_USER_SCHEMAS} group by tabschema, typename")
    col_types: Dict[str, Dict[str, int]] = {s: {} for s in schemas}
    for sch, typ, n in cols:
        col_types.setdefault(sch, {})[typ] = int(_f(n))
    out["column_types_by_schema"] = col_types

    out["counts_by_schema"] = _grouped_counts(src, schemas, [
        ("indexes", "syscat.indexes", "tabschema", ""),
        ("routines", "syscat.routines", "routineschema", ""),
        ("triggers", "syscat.triggers", "trigschema", ""),
        ("sequences", "syscat.sequences", "seqschema", ""),
    ])

    mdc = run_sql(src, ["tabschema", "tabname"], f"from syscat.indexes where tabschema {_USER_SCHEMAS} "
                                                 f"and indextype='BLOK' group by tabschema, tabname")
    mdc_by_schema: Dict[str, List[str]] = {s: [] for s in schemas}
    for sch, tab in mdc:
        mdc_by_schema.setdefault(sch, []).append(tab)
    out["mdc_by_schema"] = mdc_by_schema
    return out


# ---------------------------------------------------------------- object inventory
_ROUTINE_FLAGS = {  # Db2 SQL PL features that need manual rewrite for PL/pgSQL (columns hold occurrence counts)
    "cursor": r"\bDECLARE\s+[\w$#@\"]+\s+(?:(?:INSENSITIVE|ASENSITIVE|SENSITIVE|SCROLL|NO\s+SCROLL)\s+)*CURSOR\b",
    "handler": r"\bDECLARE\s+(?:CONTINUE|EXIT|UNDO)\s+HANDLER\b",
    "dynamic_sql": r"\bPREPARE\b|\bEXECUTE\s+IMMEDIATE\b",
    "signal": r"\b(?:RE)?SIGNAL\b",
    "diagnostics": r"\bGET\s+DIAGNOSTICS\b",
    "temp_table": r"\bDECLARE\s+GLOBAL\s+TEMPORARY\b",
}
# Control flow and size counted for the complexity score (not Db2-specific by themselves)
_ROUTINE_SHAPE = {
    "branches": r"\bEND\s+(?:IF|CASE)\b",
    "loops": r"\bEND\s+(?:WHILE|FOR|LOOP|REPEAT)\b",
    "calls": r"\bCALL\s+[\w.$#@\"]+",
}
ROUTINE_COUNT_COLS = [*_ROUTINE_FLAGS, *_ROUTINE_SHAPE, "lines"]
# Score weight per occurrence. Db2-only features cost the most because they have no direct PL/pgSQL twin.
COMPLEXITY_WEIGHTS = {"cursor": 3, "handler": 3, "dynamic_sql": 4, "signal": 1, "diagnostics": 2, "temp_table": 3,
                      "branches": 1, "loops": 2, "calls": 1, "lines": 0.05}
COMPLEXITY_MEDIUM, COMPLEXITY_HIGH = 15, 40   # score thresholds

_COMMENTS_STRINGS = re.compile(r"/\*.*?\*/|--[^\n]*|'(?:[^']|'')*'", re.S)
_FLAG_RES = {k: re.compile(v, re.I) for k, v in {**_ROUTINE_FLAGS, **_ROUTINE_SHAPE}.items()}


def routine_counts(text: str) -> Dict[str, int]:
    """Occurrences of SQL PL constructs in one routine body (comments and string literals ignored)."""
    code = _COMMENTS_STRINGS.sub(" ", text or "")
    out = {k: len(rx.findall(code)) for k, rx in _FLAG_RES.items()}
    out["lines"] = (text.count("\n") + 1) if text and text.strip() else 0
    return out


def complexity_score(counts: Dict[str, Any]) -> float:
    return round(sum(float(counts.get(k, 0) or 0) * w for k, w in COMPLEXITY_WEIGHTS.items()), 1)


def _routine_effort(language: str, score: float) -> str:
    """Rewrite effort for a routine: High / Medium / Low. Non-SQL (external) routines are always High."""
    if language.strip().upper() != "SQL" or score >= COMPLEXITY_HIGH:
        return "High"
    return "Medium" if score >= COMPLEXITY_MEDIUM else "Low"


# Source text is CLOB and multi-line, so it is read in chunks with newlines folded into a marker
_CHUNK = 2000
_NL, _EOC = "~n", "~e"


def _run_raw(src: Db2Source, sql: str) -> List[str]:
    rows = _run_docker(src, sql) if src.container else _run_driver(src, sql)
    return [SEP.join(r) for r in rows]


def _fetch_source(src: Db2Source, table: str, keys: List[str], text_col: str, where: str) -> Dict[tuple, str]:
    """{key tuple: full source text} for catalog rows matching `where` (alias `t`), read chunk by chunk."""
    src.validate()
    kexpr = f"||'{SEP}'||".join(f"rtrim(t.{k})" for k in keys)
    out: Dict[tuple, str] = {}
    off = 0
    while True:
        chunk = (f"replace(replace(cast(substr(t.{text_col},{off + 1},least({_CHUNK},length(t.{text_col})-{off})) as varchar({_CHUNK * 4})),"
                 f"chr(13),''),chr(10),'{_NL}')")
        sql = (f"select {kexpr}||'{SEP}'||{chunk}||'{_EOC}' from {table} t "
               f"where {where} and length(t.{text_col}) > {off}")
        rows = _run_raw(src, sql)
        if not rows:
            return {k: v.replace(_NL, "\n") for k, v in out.items()}
        for line in rows:
            *key, rest = line.split(SEP, len(keys))
            out[tuple(key)] = out.get(tuple(key), "") + rest.rpartition(_EOC)[0]
        off += _CHUNK


def _lit(value: str) -> str:
    if not _IDENT.match(value or ""):
        raise ValueError(f"Invalid name: {value!r}")
    return "'" + value + "'"


def get_routine_source(src: Db2Source, schema: str, specific: str) -> str:
    """SQL source of one procedure / function (by schema and specific name). Empty for external routines."""
    got = _fetch_source(src, "syscat.routines", ["routineschema", "specificname"], "text",
                        f"t.routineschema={_lit(schema)} and t.specificname={_lit(specific)}")
    return next(iter(got.values()), "")


def get_view_source(src: Db2Source, schema: str, view: str) -> str:
    got = _fetch_source(src, "syscat.views", ["viewschema", "viewname"], "text",
                        f"t.viewschema={_lit(schema)} and t.viewname={_lit(view)}")
    return next(iter(got.values()), "")


_COL_SIZED = {"CHARACTER", "CHAR", "VARCHAR", "GRAPHIC", "VARGRAPHIC", "BINARY", "VARBINARY", "CLOB", "BLOB", "DBCLOB"}
_RULES = {"A": "NO ACTION", "C": "CASCADE", "N": "SET NULL", "R": "RESTRICT"}


def format_table_ddl(schema: str, table: str, cols: List[List[str]], cons: Dict[str, tuple],
                     fks: Dict[str, tuple], indexes: List[tuple]) -> str:
    """CREATE TABLE text from catalog pieces.

    cols:    [name, type, length, scale, nulls(Y/N), identity(Y/N), generated(A/D/''), default, expr]
    cons:    {constraint: (kind P/U, [columns])}
    fks:     {constraint: ([columns], parent schema, parent table, [parent columns], delete rule, update rule)}
    indexes: [(name, unique(bool), [column specs])]
    """
    lines = []
    for name, typ, length, scale, nulls, ident, gen, default, expr in cols:
        t = typ.upper()
        if t == "DECIMAL":
            t += f"({length},{scale})"
        elif t in _COL_SIZED:
            t += f"({length})"
        parts = [f'  "{name}" {t}']
        if nulls == "N":
            parts.append("NOT NULL")
        if ident == "Y":
            parts.append(f"GENERATED {'ALWAYS' if gen == 'A' else 'BY DEFAULT'} AS IDENTITY")
        elif gen == "A" and expr:
            parts.append(f"GENERATED ALWAYS AS ({expr})")
        elif default:
            parts.append(f"DEFAULT {default}")
        lines.append(" ".join(parts))
    for cname, (kind, ccols) in cons.items():
        kw = "PRIMARY KEY" if kind == "P" else "UNIQUE"
        lines.append(f'  CONSTRAINT "{cname}" {kw} ({", ".join(chr(34) + c + chr(34) for c in ccols)})')
    for cname, (fcols, ps, pt, pcols, dr, ur) in fks.items():
        q = lambda xs: ", ".join(f'"{x}"' for x in xs)
        lines.append(f'  CONSTRAINT "{cname}" FOREIGN KEY ({q(fcols)}) REFERENCES "{ps}"."{pt}" ({q(pcols)})'
                     f" ON DELETE {_RULES.get(dr, 'NO ACTION')} ON UPDATE {_RULES.get(ur, 'NO ACTION')}")
    out = [f'CREATE TABLE "{schema}"."{table}" (\n' + ",\n".join(lines) + "\n);"]
    for iname, unique, icols in indexes:
        out.append(f'CREATE {"UNIQUE " if unique else ""}INDEX "{schema}"."{iname}" ON "{schema}"."{table}" '
                   f'({", ".join(icols)});')
    return "\n\n".join(out)


def get_table_ddl(src: Db2Source, schema: str, table: str) -> str:
    """CREATE TABLE + CREATE INDEX text rebuilt from SYSCAT (columns, keys, foreign keys, indexes).
    Not exact db2look output: no tablespace, storage or partitioning clauses."""
    s, t = _lit(schema), _lit(table)
    where = f"tabschema={s} and tabname={t}"

    def rows(exprs: List[str], tail: str, n: int) -> List[List[str]]:
        # last field may hold text containing the separator
        return [r[:n - 1] + [SEP.join(r[n - 1:])] for r in run_sql(src, exprs, tail)]

    cols = rows(["colname", "typename", "length", "scale", "nulls", "identity", "coalesce(generated,'')",
                 "coalesce(default,'')", "coalesce(text,'')"],
                f"from syscat.columns where {where} order by colno", 9)
    if not cols:
        raise Db2Error(f"Table {schema}.{table} not found")
    kc: Dict[str, List[str]] = {}
    for cn, col in run_sql(src, ["constname", "colname"],
                           f"from syscat.keycoluse where {where} order by constname, colseq"):
        kc.setdefault(cn, []).append(col)
    cons = {cn: (k, kc.get(cn, [])) for cn, k in
            run_sql(src, ["constname", "type"], f"from syscat.tabconst where {where} and type in ('P','U') "
                                                f"order by type desc, constname")}
    fks: Dict[str, tuple] = {}
    for cn, ps, pt, pk, dr, ur in run_sql(src, ["constname", "reftabschema", "reftabname", "refkeyname",
                                               "deleterule", "updaterule"],
                                          f"from syscat.references where {where} order by constname"):
        parent = [c for _, c in run_sql(src, ["constname", "colname"],
                                        f"from syscat.keycoluse where tabschema={_lit(ps)} and "
                                        f"tabname={_lit(pt)} and constname={_lit(pk)} order by colseq")]
        fks[cn] = (kc.get(cn, []), ps, pt, parent, dr, ur)
    uniq_sets = {tuple(c) for k, c in cons.values() if k == "U"}
    idx = []
    for iname, rule in run_sql(src, ["indname", "uniquerule"],
                               f"from syscat.indexes where {where} and uniquerule<>'P' order by indname"):
        icols = run_sql(src, ["colname", "colorder"],
                        f"from syscat.indexcoluse where indschema in (select indschema from syscat.indexes "
                        f"where {where} and indname={_lit(iname)}) and indname={_lit(iname)} order by colseq")
        if rule == "U" and tuple(c for c, _ in icols) in uniq_sets:
            continue   # index created by a UNIQUE constraint
        idx.append((iname, rule == "U", [f'"{c}"' + (" DESC" if o == "D" else "") for c, o in icols]))
    return format_table_ddl(schema, table, cols, cons, fks, idx)


def collect_columns(src: Db2Source, schema: Optional[str] = None) -> pd.DataFrame:
    """Every column of every table (views excluded) in one schema, or in all user schemas when `schema` is empty."""
    scope = f"c.tabschema={_lit(schema)}" if schema else f"c.tabschema {_USER_SCHEMAS}"
    rows = run_sql(src, ["c.tabschema", "c.tabname", "c.colname", "c.typename", "c.length", "c.scale", "c.codepage",
                         "c.nulls", "c.identity", "coalesce(c.generated,'')"],
                   f"from syscat.columns c join syscat.tables t on t.tabschema=c.tabschema and t.tabname=c.tabname "
                   f"where t.type='T' and {scope} order by c.tabschema, c.tabname, c.colno")
    cols = ["schema", "table", "column", "db2_type", "length", "scale", "codepage", "nulls", "identity", "generated"]
    return pd.DataFrame([r[:10] for r in rows if len(r) >= 10], columns=cols)


def list_containers() -> List[str]:
    """Running docker containers whose image looks like Db2 (empty when docker is missing or stopped)."""
    try:
        proc = subprocess.run([container_cli(), "ps", "--format", "{{.Names}}|{{.Image}}"],
                              capture_output=True, encoding="utf-8", errors="replace", timeout=10)
    except (OSError, subprocess.SubprocessError):
        return []
    rows = [line.split("|", 1) for line in proc.stdout.splitlines() if "|" in line]
    return [name for name, image in rows if "db2" in image.lower() or "db2" in name.lower()]


def list_databases(src: Db2Source) -> List[str]:
    """Local databases cataloged in the Db2 instance (docker mode). Over TCP Db2 cannot list them: returns []."""
    if not src.container:
        return []
    src.validate()
    cmd = [container_cli(), "exec", src.container, "su", "-", src.instance_user, "-c", "db2 list db directory"]
    try:
        proc = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        raise Db2Error(f"Cannot reach container '{src.container}': {exc}") from exc
    if proc.returncode != 0 and not proc.stdout.strip():
        raise Db2Error((proc.stderr or f"{container_cli()} exec failed").strip()[:300])
    names, alias, local = [], None, False
    for raw_line in proc.stdout.splitlines() + ["Database 0 entry:"]:
        line = raw_line.strip()
        if line.startswith("Database ") and line.endswith("entry:"):
            if alias and local and alias not in names:
                names.append(alias)
            alias, local = None, False
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip()
        if key == "Database alias":
            alias = val
        elif key == "Directory entry type":
            local = val.lower() in ("indirect", "home")
    return sorted(names)


def list_schemas(src: Db2Source) -> List[str]:
    """Non-system schemas that own at least one table, view or routine."""
    rows = run_sql(src, ["schemaname"],
                   f"from syscat.schemata where {USER_SCHEMA_SQL} order by schemaname")
    return [r[0].strip() for r in rows]


def collect_objects(src: Db2Source) -> Dict[str, Any]:
    """Inventory of all user schemas: tables (structure), views and routines (procedures / functions), and
    trigger / sequence counts per schema. Catalog queries only. Source text is not fetched, just its length
    and migration-relevant flags."""
    out: Dict[str, Any] = {}
    schemas = list_schemas(src)

    t = run_sql(src, [
        "t.tabschema", "t.tabname", "t.colcount", "coalesce(t.card,-1)", "t.tableorg",
        f"(select count(*) from syscat.keycoluse k join syscat.tabconst c on c.constname=k.constname and "
        f"c.tabschema=k.tabschema and c.tabname=k.tabname where c.tabschema=t.tabschema and c.tabname=t.tabname and c.type='P')",
        f"(select count(*) from syscat.tabconst c where c.tabschema=t.tabschema and c.tabname=t.tabname and c.type='F')",
        f"(select count(*) from syscat.indexes i where i.tabschema=t.tabschema and i.tabname=t.tabname)",
        f"(select count(*) from syscat.triggers g where g.tabschema=t.tabschema and g.tabname=t.tabname)",
    ], f"from syscat.tables t where t.type='T' and t.tabschema {_USER_SCHEMAS} "
       f"order by t.tabschema, t.tabname")
    tdf = pd.DataFrame(t, columns=["schema", "table", "columns", "rows", "organization", "pk_columns",
                                   "foreign_keys", "indexes", "triggers"])
    for c in ("columns", "rows", "pk_columns", "foreign_keys", "indexes", "triggers"):
        tdf[c] = pd.to_numeric(tdf[c], errors="coerce").fillna(0).astype(int)
    out["tables"] = tdf

    v = run_sql(src, [
        "v.viewschema", "v.viewname", "v.valid", "coalesce(length(v.text),0)",
        "(select count(*) from syscat.tabdep d where d.tabschema=v.viewschema and d.tabname=v.viewname)",
    ], f"from syscat.views v where v.viewschema {_USER_SCHEMAS} order by v.viewschema, v.viewname")
    vdf = pd.DataFrame(v, columns=["schema", "view", "valid", "text_length", "dependencies"])
    for c in ("text_length", "dependencies"):
        vdf[c] = pd.to_numeric(vdf[c], errors="coerce").fillna(0).astype(int)
    out["views"] = vdf

    r = run_sql(src, ["r.routineschema", "r.routinename", "r.specificname", "r.routinetype", "r.language",
                      "r.parm_count", "coalesce(length(r.text),0)"],
                f"from syscat.routines r where r.routineschema {_USER_SCHEMAS} and r.routinetype in ('P','F') "
                f"order by r.routineschema, r.routinename")
    rdf = pd.DataFrame(r, columns=["schema", "routine", "specific", "type", "language", "parameters", "text_length"])
    rdf["type"] = rdf["type"].map({"P": "Procedure", "F": "Function"}).fillna(rdf["type"])
    for c in ("parameters", "text_length"):
        rdf[c] = pd.to_numeric(rdf[c], errors="coerce").fillna(0).astype(int)
    # Source is read here only to count constructs; the text itself is not kept (viewer fetches it on demand)
    texts = _fetch_source(src, "syscat.routines", ["routineschema", "specificname"], "text",
                          f"t.routineschema {_USER_SCHEMAS} and t.routinetype in ('P','F')")
    counts = [routine_counts(texts.get((sch, spec), "")) for sch, spec in zip(rdf["schema"], rdf["specific"])]
    cdf = pd.DataFrame(counts, columns=ROUTINE_COUNT_COLS, index=rdf.index).fillna(0).astype(int)
    rdf = pd.concat([rdf, cdf], axis=1)
    rdf["db2_features"] = (rdf[list(_ROUTINE_FLAGS)] > 0).sum(axis=1)
    rdf["complexity_score"] = [complexity_score(row) for row in cdf.to_dict("records")]
    rdf["effort"] = [_routine_effort(l, sc) for l, sc in zip(rdf["language"], rdf["complexity_score"])]
    out["routines"] = rdf

    out["counts_by_schema"] = _grouped_counts(src, schemas, [
        ("triggers", "syscat.triggers", "trigschema", ""),
        ("sequences", "syscat.sequences", "seqschema", " and seqtype='S'"),
    ])
    return out


# ---------------------------------------------------------------- sampling
_DB_COLS = ["total_cpu_time", "total_app_commits", "total_app_rollbacks", "rows_read", "rows_returned",
            "direct_reads", "direct_writes", "log_disk_wait_time"]
_BP_KEYS = ["d_l", "d_p", "i_l", "i_p", "d_w", "i_w"]
_BP_COLS = ["pool_data_l_reads", "pool_data_p_reads", "pool_index_l_reads", "pool_index_p_reads",
            "pool_data_writes", "pool_index_writes"]


def _snapshot(src: Db2Source) -> Dict[str, float]:
    """One statement = one connection (one `docker exec`) per snapshot: database counters, summed
    bufferpool counters and the connection count are cross-joined (each side is a single row)."""
    exprs = [f"d.{c}" for c in _DB_COLS] + [f"b.{c}" for c in _BP_COLS] + ["c.n"]
    tail = ("from table(mon_get_database(-2)) d, "
            "(select " + ", ".join(f"sum({c}) as {c}" for c in _BP_COLS) +
            " from table(mon_get_bufferpool(null,-2))) b, "
            "(select count(*) as n from table(mon_get_connection(cast(null as bigint),-2))) c")
    r = run_sql(src, exprs, tail)[0]
    vals = [_f(v) for v in r]
    snap = dict(zip(_DB_COLS, vals[:len(_DB_COLS)]))
    snap.update(zip(_BP_KEYS, vals[len(_DB_COLS):len(_DB_COLS) + len(_BP_KEYS)]))
    snap["connections"] = vals[-1]
    snap["t"] = time.time()
    return snap


def parse_cpu_limit(cpu_max: str = "", cfs_quota: str = "", cfs_period: str = "") -> Optional[float]:
    """CPU limit in cores from cgroup v2 `cpu.max` ("<quota|max> <period>") or cgroup v1 quota/period."""
    try:
        if cpu_max.strip():
            quota, period = cpu_max.split()[:2]
            return None if quota == "max" else float(quota) / float(period)
        if cfs_quota.strip() and float(cfs_quota) > 0:
            return float(cfs_quota) / float(cfs_period)
    except (ValueError, ZeroDivisionError):
        pass
    return None


def detect_cpu_limit(src: Db2Source) -> Optional[float]:
    """Container CPU limit (cgroup) in cores, or None when unlimited / unknowable (driver mode)."""
    if not src.container:
        return None
    src.validate()
    script = ("cat /sys/fs/cgroup/cpu.max 2>/dev/null; echo '--'; "
              "cat /sys/fs/cgroup/cpu/cpu.cfs_quota_us 2>/dev/null; echo '--'; "
              "cat /sys/fs/cgroup/cpu/cpu.cfs_period_us 2>/dev/null")
    try:
        proc = subprocess.run([container_cli(), "exec", src.container, "sh", "-c", script],
                              capture_output=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    parts = (proc.stdout.split("--") + ["", "", ""])[:3]
    return parse_cpu_limit(*parts)


def collect_sampled(src: Db2Source, cpus: float, interval_s: int = 30, samples: int = 2,
                    progress=None, duration_s: Optional[int] = None) -> pd.DataFrame:
    """Snapshot every `interval_s` and return one row of rates per interval.

    The window is `duration_s` when given (samples = ceil(duration_s / interval_s)), else
    `samples * interval_s`. CPU % uses the container CPU limit (cgroup) as denominator when one is
    set, otherwise `cpus` (host core count). Hit ratios are computed from counter deltas over the
    window, not lifetime totals.
    """
    if duration_s:
        samples = max(1, -(-int(duration_s) // max(int(interval_s), 1)))
    limit = detect_cpu_limit(src)
    denom = max(min(limit, cpus) if limit else cpus, 0.01)

    snaps = [_snapshot(src)]
    for i in range(samples):
        time.sleep(interval_s)
        snaps.append(_snapshot(src))
        if progress:
            progress((i + 1) / samples)
    rows = []
    bp_delta = {k: 0.0 for k in ("d_l", "d_p", "i_l", "i_p")}
    for i, (a, b) in enumerate(zip(snaps, snaps[1:])):
        dt = max(b["t"] - a["t"], 1e-6)
        d = {k: b[k] - a[k] for k in b if k not in ("t", "connections")}
        if any(v < 0 for v in d.values()):
            continue  # counters reset (database deactivated between snapshots): interval unusable
        for k in bp_delta:
            bp_delta[k] += d[k]
        phys_io = d["d_p"] + d["i_p"] + d["d_w"] + d["i_w"] + d["direct_reads"] + d["direct_writes"]
        rows.append({
            "sample": i,  # interval index (kept rows and dropped intervals stay aligned across databases)
            "interval_s": round(dt, 1),
            # total_cpu_time is microseconds of CPU
            "cpu_pct": 100.0 * (d["total_cpu_time"] / 1e6) / (dt * denom),
            "iops": phys_io / dt,
            "commits_per_s": d["total_app_commits"] / dt,
            "rollbacks_per_s": d["total_app_rollbacks"] / dt,
            "rows_read_per_s": d["rows_read"] / dt,
            "rows_returned_per_s": d["rows_returned"] / dt,
            "connections": max(b["connections"] - 1, 0),  # exclude this collector's own connection
            "log_wait_ms_per_s": d["log_disk_wait_time"] / dt,
        })
    df = pd.DataFrame(rows, columns=["sample", "interval_s", "cpu_pct", "iops", "commits_per_s", "rollbacks_per_s",
                                      "rows_read_per_s", "rows_returned_per_s", "connections",
                                      "log_wait_ms_per_s"])
    df["sample"] = df["sample"].astype(int)
    df.attrs["dropped_intervals"] = samples - len(rows)
    df.attrs["cpu_denominator"] = denom
    df.attrs["cpu_limit"] = limit
    # hit ratios over the sampled window (sum of per-interval deltas)
    bp = bp_delta
    df.attrs["data_hit_pct"] = 100.0 * (1 - bp["d_p"] / bp["d_l"]) if bp["d_l"] else None
    df.attrs["index_hit_pct"] = 100.0 * (1 - bp["i_p"] / bp["i_l"]) if bp["i_l"] else None
    return df


# ---------------------------------------------------------------- analysis
def analyze(static: Dict[str, Any], sampled: Optional[pd.DataFrame] = None,
            window_hours: Optional[float] = None, objects: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Return {'recommender_kwargs': {...}, 'summary': {...}, 'findings': [...]} (pure, no I/O)."""
    findings: List[Dict[str, str]] = []

    def add(level: str, title: str, detail: str):
        findings.append({"level": level, "title": title, "detail": detail})

    host = static["host"]
    tdf: pd.DataFrame = static["tables"]
    sdf: pd.DataFrame = static["tablespaces"]
    data_gb = float(tdf["total_kb"].sum()) / 1024 ** 2
    alloc_gb = float(sdf["allocated_mb"].sum()) / 1024
    used_gb = float(sdf["used_mb"].sum()) / 1024
    disk_gb = max(alloc_gb, 0.001)

    kwargs: Dict[str, Any] = {
        "vcpus": host["cpus"], "ram_gb": host["ram_gb"], "disk_gb": disk_gb,
        "source_engine": "IBM Db2",
    }
    # working set proxy: bufferpool size (what Db2 chose to keep hot); never above user data + catalog in use
    if static.get("bufferpool_gb", 0) > 0:
        kwargs["working_set_gb"] = round(min(static["bufferpool_gb"], max(used_gb, 0.001)), 4)

    summary = {
        "db2_version": static.get("version"), "host_cpus": host["cpus"], "host_ram_gb": round(host["ram_gb"], 2),
        "user_data_gb": round(data_gb, 4), "allocated_gb": round(alloc_gb, 3), "used_gb": round(used_gb, 3),
        "tables": len(tdf), "indexes": static["counts"]["indexes"], "bufferpool_gb": round(static["bufferpool_gb"], 4),
    }

    if sampled is not None and sampled.attrs.get("dropped_intervals"):
        add("warning", f"{sampled.attrs['dropped_intervals']} sample interval(s) discarded",
            "Db2 restarted its counters between two readings (this happens when the database has no connected "
            "users and shuts down its in-memory state). Those intervals were ignored. Retry while applications "
            "are connected, or use a longer window so enough valid samples remain.")
    if sampled is not None and len(sampled):
        kwargs["peak_cpu_pct"] = round(float(sampled["cpu_pct"].max()), 2)
        kwargs["peak_iops"] = round(float(sampled["iops"].max()), 1)
        kwargs["client_connections"] = int(sampled["connections"].max())
        summary.update({"peak_cpu_pct": kwargs["peak_cpu_pct"], "peak_iops": kwargs["peak_iops"],
                        "p95_cpu_pct": round(float(sampled["cpu_pct"].quantile(0.95)), 2),
                        "p95_iops": round(float(sampled["iops"].quantile(0.95)), 1),
                        "samples": len(sampled),
                        "connections": kwargs["client_connections"],
                        "peak_commits_per_s": round(float(sampled["commits_per_s"].max()), 2)})
        span = float(sampled["interval_s"].sum())
        summary["window_s"] = round(span, 1)
        if sampled.attrs.get("cpu_limit"):
            add("info", f"CPU % uses container limit ({sampled.attrs['cpu_limit']:g} cores)",
                f"Host has {host['cpus']:g} cores but the container is capped; CPU % is relative to the cap.")
        if len(sampled) < 20:
            add("warning", "Few samples: P95 is close to max",
                f"Only {len(sampled)} interval(s); P95 is not meaningful below ~20 samples. Lengthen the window.")
        if span < 3600:
            add("warning", "Short sampling window",
                f"Metrics cover {span:.0f} s. Peak CPU/IOPS need a representative busy window (days, incl. month-end).")
        if sampled["log_wait_ms_per_s"].sum() > 0:
            add("info", "Log disk waits seen", "Size Azure WAL/storage IOPS with log write latency in mind.")
        for k, label in (("data_hit_pct", "data"), ("index_hit_pct", "index")):
            v = sampled.attrs.get(k)
            if v is not None:
                summary[k] = round(v, 1)
                if v < 90:
                    add("info", f"Low {label} bufferpool hit ratio ({v:.0f}%)",
                        "Likely cold cache after start-up; re-measure under steady load before sizing memory.")
    else:
        add("warning", "No sampled workload", "CPU, IOPS and connection peaks were not measured; recommender uses defaults.")

    stale = tdf[tdf["rows"] < 0]
    if len(stale):
        add("warning", f"{len(stale)} of {len(tdf)} tables have no statistics",
            "Db2 keeps row counts and column statistics only after someone runs RUNSTATS. These tables have never had it, "
            "so row counts show -1 and sizes are physical disk allocation, not row-based estimates. "
            "Ask the DBA to run RUNSTATS before relying on table sizes.")

    ct = static["column_types"]
    if ct.get("XML"):
        add("risk", f"{ct['XML']} XML column(s)", "Db2 stores XML in a special native format (pureXML). PostgreSQL has no equivalent, so these columns must be "
            "converted to the xml or jsonb type and any XQuery / SQL-XML code that reads them must be rewritten.")
    if ct.get("VECTOR"):
        add("risk", f"{ct['VECTOR']} VECTOR column(s)", "VECTOR columns store AI embeddings. PostgreSQL handles these with the pgvector extension, which you must enable "
            "on Azure Flexible Server. Similarity-search queries need to be re-checked.")
    lobs = ct.get("BLOB", 0) + ct.get("CLOB", 0) + ct.get("DBCLOB", 0)
    if lobs:
        add("info", f"{lobs} LOB column(s)", "LOBs are large binary or text values (files, documents). They map to bytea or text in PostgreSQL. Large LOBs "
            "increase storage and backup size, so confirm the real volume.")
    if ct.get("GRAPHIC") or ct.get("VARGRAPHIC"):
        add("info", "GRAPHIC/VARGRAPHIC columns", "These hold double-byte characters. PostgreSQL uses plain text in UTF-8, so check that the data converts "
            "correctly (character-set conversion).")
    mdc = static.get("mdc_tables", [])
    if mdc:
        add("risk", f"{len(mdc)} MDC table(s): {', '.join(mdc[:5])}",
            "MDC (multi-dimensional clustering) is a Db2-only way of physically grouping rows to speed up queries. "
            "PostgreSQL does not have it; replace it with table partitioning plus indexes and re-test query speed.")
    c = static["counts"]
    if c["routines"] or c["triggers"]:
        add("risk", f"{c['routines']} routines, {c['triggers']} triggers", "Stored procedures, functions and triggers are code that runs inside the database, written in Db2 SQL PL. "
            "They must be rewritten in PostgreSQL's PL/pgSQL. This is usually the biggest manual migration effort.")
    if c["sequences"]:
        add("info", f"{c['sequences']} sequences", "Sequences generate unique numbers (such as IDs). PostgreSQL has the same feature, so this is low risk. "
            "Just check that auto-numbered (identity) columns behave the same after migration.")
    if static["config"].get("self_tuning_mem", "").upper() == "OFF":
        add("info", "STMM off", "Self-tuning memory is off, so Db2 memory is set by hand. The buffer pool size (used here as a stand-in for "
            "the data kept in memory) may not match real usage, so treat the memory estimate with care.")

    if objects:
        rdf, vdf = objects["routines"], objects["views"]
        bad = vdf[vdf["valid"].str.upper() == "N"]
        if len(bad):
            add("warning", f"{len(bad)} invalid view(s)", f"Views Db2 marks as invalid: {', '.join(bad['view'][:5])}. "
                "They depend on dropped or changed objects and will fail on PostgreSQL too.")
        high = rdf[rdf["effort"] == "High"]
        if len(high):
            add("risk", f"{len(high)} high-effort routine(s)", "Routines that are external (Java/C), use several Db2-only "
                "SQL PL features, or are very long. Plan a manual rewrite: " + ", ".join(high["routine"][:5]))
        ext = rdf[rdf["language"].str.upper() != "SQL"]
        if len(ext):
            add("risk", f"{len(ext)} external routine(s)", "Routines written in a language other than SQL PL run outside "
                "the database engine. They need a new home (PL/pgSQL, or an application / Azure Function).")

    return {"recommender_kwargs": kwargs, "summary": summary, "findings": findings,
            "tables": tdf, "tablespaces": sdf, "sampled": sampled}
