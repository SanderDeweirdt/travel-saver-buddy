from typer.testing import CliRunner

from mmscan.cli import app


def test_help_lists_commands():
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    for name in ["check", "scan", "enrich", "score", "report", "run", "watch", "notify", "quota"]:
        assert name in result.output


def test_check_dry_run_sends_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["check", "--dry-run"])
    assert result.exit_code == 0
    assert "Would send 4 requests" in result.output
    assert not (tmp_path / "data").exists()


def test_check_without_key_fails_cleanly(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("SEATS_AERO_API_KEY", raising=False)
    result = CliRunner().invoke(app, ["check"])
    assert result.exit_code == 1
    assert "SEATS_AERO_API_KEY is not set" in result.output


def test_verify_add_records_a_check(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mmscan.cli import app
    from mmscan.store import Store

    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    result = CliRunner().invoke(
        app, ["verify-add", "--carrier", "lh", "--cached", "6000", "--live", "17000"]
    )
    assert result.exit_code == 0, result.output
    assert "2.83x" in result.output
    store = Store(tmp_path / "data" / "mmscan.db")
    assert len(store.price_checks()) == 1
    store.close()


def test_vacuum_command_runs_on_sqlite(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mmscan.cli import app

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    (tmp_path / "data").mkdir()
    result = CliRunner().invoke(app, ["vacuum"])
    assert result.exit_code == 0, result.output
    assert "Vacuumed 1 table(s)" in result.output


def test_release_db_stops_postgres_when_idle_and_never_fails_the_scan(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from mmscan import cli
    from mmscan.railway import RailwayControl

    class Fake:
        stopped = 0

        def stop(self):
            Fake.stopped += 1

    monkeypatch.setattr(cli, "DB_PATH", tmp_path / "r.db")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(RailwayControl, "from_env", classmethod(lambda cls, env: None))
    out = CliRunner().invoke(cli.app, ["release-db"])
    assert out.exit_code == 0 and "not configured" in out.output  # no token: nothing happens

    monkeypatch.setattr(RailwayControl, "from_env", classmethod(lambda cls, env: Fake()))
    out = CliRunner().invoke(cli.app, ["release-db"])
    assert out.exit_code == 0 and Fake.stopped == 1 and "stopped" in out.output

    class Broken:
        def stop(self):
            raise RuntimeError("api down")

    monkeypatch.setattr(RailwayControl, "from_env", classmethod(lambda cls, env: Broken()))
    assert CliRunner().invoke(cli.app, ["release-db"]).exit_code == 0
