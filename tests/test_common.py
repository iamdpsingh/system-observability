import pytest

from platform_observability.common import ComponentError, Database, canonical, read_json


def test_private_database_restart_rollback_and_schema(tmp_path):
    path = tmp_path / "test.db"
    store = Database(path, 99, "CREATE TABLE facts(value TEXT);")
    with store.transaction() as db:
        db.execute("INSERT INTO facts VALUES ('first')")
    with pytest.raises(RuntimeError):
        with store.transaction() as db:
            db.execute("INSERT INTO facts VALUES ('rolled-back')")
            raise RuntimeError("synthetic failure")
    with Database(path, 99, "").transaction() as db:
        assert [r[0] for r in db.execute("SELECT value FROM facts")] == ["first"]
    with pytest.raises(ComponentError):
        Database(path, 98, "")
    path.chmod(0o644)
    with pytest.raises(ComponentError):
        with store.transaction():
            pass
    with pytest.raises(ComponentError):
        Database(path, 99, "")


def test_storage_shared_directory_symlink_and_json_limits(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir(mode=0o755)
    with pytest.raises(ComponentError):
        Database(shared / "x.db", 99, "")
    target = tmp_path / "target"
    target.write_text("")
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(ComponentError):
        Database(link, 99, "")
    p = tmp_path / "input.json"
    p.write_text('{"a":1}')
    assert read_json(p) == {"a": 1}
    with pytest.raises(ComponentError):
        read_json(p, 2)
    with pytest.raises(ValueError):
        canonical(float("nan"))
