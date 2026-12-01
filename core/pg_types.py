"""
Db2 -> PostgreSQL column type mapping. Pure functions, no Streamlit and no Db2 access.

`map_column` returns the target type plus a risk level:
  ok      direct equivalent
  review  works, but check the note (precision, size or behavior differs)
  manual  no clean equivalent, decide by hand
"""

from typing import Dict, List, Tuple

OK, REVIEW, MANUAL = "ok", "review", "manual"
RISKS = [OK, REVIEW, MANUAL]

_DIRECT = {
    "SMALLINT": "smallint", "INTEGER": "integer", "BIGINT": "bigint",
    "REAL": "real", "DOUBLE": "double precision", "FLOAT": "double precision",
    "DATE": "date", "TIME": "time", "BOOLEAN": "boolean",
    "CLOB": "text", "BLOB": "bytea", "LONG VARCHAR": "text",
}
_CHARS = {"CHARACTER": "char", "CHAR": "char", "VARCHAR": "varchar",
          "GRAPHIC": "char", "VARGRAPHIC": "varchar"}
_BINARY = {"BINARY", "VARBINARY"}


def map_column(typename: str, length: int = 0, scale: int = 0, codepage: int = 1208) -> Tuple[str, str, str]:
    """(postgres type, risk, note) for one Db2 column.

    length / scale / codepage come from SYSCAT.COLUMNS (LENGTH, SCALE, CODEPAGE). For DECIMAL they are
    precision and scale, for TIMESTAMP scale is the fractional-seconds precision. CHAR types with codepage 0
    are FOR BIT DATA (binary)."""
    t = (typename or "").strip().upper()
    if t in _CHARS and codepage == 0:
        return "bytea", REVIEW, "FOR BIT DATA column holds binary, not text"
    if t in _CHARS:
        pg = f"{_CHARS[t]}({length})" if length else _CHARS[t]
        if t.endswith("GRAPHIC"):
            return pg, REVIEW, "Double-byte type, check the data is valid UTF-8 text"
        return pg, OK, ""
    if t in _BINARY:
        return "bytea", OK, ""
    if t == "DECIMAL":
        return f"numeric({length},{scale})", OK, ""
    if t == "DECFLOAT":
        return "numeric", REVIEW, "No DECFLOAT in PostgreSQL: loses NaN / Infinity and the fixed precision"
    if t == "TIMESTAMP":
        if scale > 6:
            return "timestamp(6)", REVIEW, f"PostgreSQL keeps at most 6 fractional digits, Db2 column has {scale}"
        return f"timestamp({scale})", OK, ""
    if t == "DBCLOB":
        return "text", REVIEW, "Double-byte LOB, check the data is valid UTF-8 text"
    if t == "XML":
        return "xml", REVIEW, "XML queries (XQuery, XMLTABLE) need rewriting"
    if t in _DIRECT:
        return _DIRECT[t], OK, ""
    return "text", MANUAL, f"No standard mapping for '{typename}' (user-defined, array, row or Db2-only type)"


def pg_column_def(name: str, pg_type: str, nullable: bool, identity: str) -> str:
    """One column line of CREATE TABLE. identity: 'A' = always, 'D' = by default, '' = none."""
    line = f'  "{name}" {pg_type}'
    if not nullable:
        line += " NOT NULL"
    if identity:
        line += f" GENERATED {'ALWAYS' if identity == 'A' else 'BY DEFAULT'} AS IDENTITY"
    return line


def generate_pg_ddl(schema: str, table: str, columns: List[Dict]) -> str:
    """CREATE TABLE for PostgreSQL from mapped column rows (keys: column, pg_type, nullable, identity).
    Columns and identity only: no defaults, keys, foreign keys or indexes."""
    body = ",\n".join(pg_column_def(c["column"], c["pg_type"], c["nullable"], c["identity"]) for c in columns)
    return f'CREATE TABLE "{schema}"."{table}" (\n{body}\n);'
