import pytest

from core.pg_types import MANUAL, OK, REVIEW, generate_pg_ddl, map_column


@pytest.mark.parametrize("args, expected", [
    (("SMALLINT",), ("smallint", OK)),
    (("INTEGER",), ("integer", OK)),
    (("BIGINT",), ("bigint", OK)),
    (("DECIMAL", 10, 2), ("numeric(10,2)", OK)),
    (("DECFLOAT", 16), ("numeric", REVIEW)),
    (("REAL",), ("real", OK)),
    (("DOUBLE",), ("double precision", OK)),
    (("CHARACTER", 8), ("char(8)", OK)),
    (("VARCHAR", 100), ("varchar(100)", OK)),
    (("CHARACTER", 4, 0, 0), ("bytea", REVIEW)),      # FOR BIT DATA
    (("VARGRAPHIC", 50), ("varchar(50)", REVIEW)),
    (("LONG VARCHAR", 32700), ("text", OK)),
    (("CLOB", 1048576), ("text", OK)),
    (("DBCLOB", 1000), ("text", REVIEW)),
    (("BLOB", 1048576), ("bytea", OK)),
    (("VARBINARY", 16), ("bytea", OK)),
    (("DATE",), ("date", OK)),
    (("TIME",), ("time", OK)),
    (("TIMESTAMP", 10, 6), ("timestamp(6)", OK)),
    (("TIMESTAMP", 10, 12), ("timestamp(6)", REVIEW)),
    (("XML",), ("xml", REVIEW)),
    (("BOOLEAN",), ("boolean", OK)),
    (("MY_DISTINCT_TYPE",), ("text", MANUAL)),
])
def test_map_column(args, expected):
    pg, risk, _ = map_column(*args)
    assert (pg, risk) == expected


def test_generate_pg_ddl_identity_and_not_null():
    cols = [{"column": "ID", "pg_type": "integer", "nullable": False, "identity": "A"},
            {"column": "NAME", "pg_type": "varchar(20)", "nullable": True, "identity": ""}]
    assert generate_pg_ddl("S", "T", cols) == (
        'CREATE TABLE "S"."T" (\n'
        '  "ID" integer NOT NULL GENERATED ALWAYS AS IDENTITY,\n'
        '  "NAME" varchar(20)\n);')
