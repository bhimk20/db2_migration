from subprocess import CompletedProcess

from core import db2_metrics as dm


SAMPLE_DIR_OUTPUT = """
 System Database Directory

 Number of entries in the directory = 3

 Database 1 entry:

 Database alias                       = SAMPLE
 Database name                        = SAMPLE
 Local database directory             = /database/data
 Database release level               = 15.00
 Comment                              =
 Directory entry type                 = Indirect
 Catalog database partition number    = 0
 Alternate server hostname            =
 Alternate server port number         =

 Database 2 entry:

 Database alias                       = GS_DB
 Database name                        = GS_DB
 Local database directory             = /database/data
 Database release level               = 15.00
 Comment                              =
 Directory entry type                 = Home
 Catalog database partition number    = 0

 Database 3 entry:

 Database alias                       = REMOTEDB
 Database name                        = REMOTEDB
 Node name                            = NODE1
 Directory entry type                 = Remote
"""


def test_list_databases_parses_indented_entries(monkeypatch):
    monkeypatch.setattr(dm, "container_cli", lambda: "docker")
    monkeypatch.setattr(
        dm.subprocess,
        "run",
        lambda *a, **kw: CompletedProcess(args=a[0], returncode=0, stdout=SAMPLE_DIR_OUTPUT, stderr=""),
    )
    src = dm.Db2Source(container="db2", instance_user="db2inst1")
    assert dm.list_databases(src) == ["GS_DB", "SAMPLE"]


def test_list_databases_returns_empty_for_tcp():
    src = dm.Db2Source(host="db.example.com", port=50000, database="SAMPLE", user="u", password="p")
    assert dm.list_databases(src) == []


def test_list_databases_raises_when_docker_fails_with_exit_1(monkeypatch):
    monkeypatch.setattr(dm, "container_cli", lambda: "docker")
    monkeypatch.setattr(
        dm.subprocess,
        "run",
        lambda *a, **kw: CompletedProcess(
            args=a[0], returncode=1, stdout="", stderr="Cannot connect to the Docker daemon"
        ),
    )
    src = dm.Db2Source(container="db2", instance_user="db2inst1")
    try:
        dm.list_databases(src)
    except dm.Db2Error as exc:
        assert "Docker daemon" in str(exc)
    else:
        raise AssertionError("Expected Db2Error when docker exec exits with 1")


def test_run_sql_raises_when_docker_fails_with_exit_1(monkeypatch):
    monkeypatch.setattr(dm, "container_cli", lambda: "docker")
    monkeypatch.setattr(
        dm.subprocess,
        "run",
        lambda *a, **kw: CompletedProcess(
            args=a[0], returncode=1, stdout="", stderr="Cannot connect to the Docker daemon"
        ),
    )
    src = dm.Db2Source(container="db2", instance_user="db2inst1", database="SAMPLE")
    try:
        dm.run_sql(src, ["current server"], "from sysibm.sysdummy1")
    except dm.Db2Error as exc:
        assert "Docker daemon" in str(exc)
    else:
        raise AssertionError("Expected Db2Error when docker exec exits with 1")
