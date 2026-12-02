"""The optional AI through the CLI: it may veto, and when it is off or broken nothing changes."""

import json

from autotrade import cli
from autotrade.ai.client import AiAuthError, AiCompletion, AiTransientError
from autotrade.ai.gateway import AiGateway
from tests.integration.test_discovery_cli import NEW, env, rows, run_cli
from tests.integration.test_risk_cli import RISK_ENV, prepared

FAKE_KEY = "sk-test-not-" + "real"  # not a credential
CONCERN = '{"verdict":"concern","severity":"high","reasons":["wash-trading pattern"]}'
FINE = '{"verdict":"no_concern","severity":"low","reasons":[]}'


class Fake:
    def __init__(self, reply):
        self.reply, self.calls = reply, 0

    def complete(self, system, user):
        self.calls += 1
        if isinstance(self.reply, Exception):
            raise self.reply
        return AiCompletion(self.reply, 50, 20)


def ai_env(tmp_path, **extra):
    return env(
        tmp_path,
        AUTOTRADE_ALERT_FILE=str(tmp_path / "alerts.log"),
        AUTOTRADE_AI_ENABLED="true",
        ANTHROPIC_API_KEY="sk-test-not-real",  # secretscan: allow
        **RISK_ENV,
        **extra,
    )


def use_fake(monkeypatch, fake):
    monkeypatch.setattr(cli, "AiGateway", lambda s: AiGateway(s, factory=lambda _s: fake))


def ingest(monkeypatch, tmp_path, sleeper, e):
    return run_cli(monkeypatch, tmp_path, sleeper, ["ingest", "--once"], e=e, m5=(30, 10))


def approvals(tmp_path):
    return rows(tmp_path, "SELECT COUNT(*) n FROM risk_decisions WHERE approved=1")[0]["n"]


def test_ai_off_by_default_changes_nothing(tmp_path, monkeypatch, capsys, sleeper):
    prepared(tmp_path)
    e = env(tmp_path, **RISK_ENV)
    ingest(monkeypatch, tmp_path, sleeper, e)
    out = capsys.readouterr().out
    assert "risk APPROVED" in out and "ai review" not in out
    assert rows(tmp_path, "SELECT COUNT(*) n FROM ai_reviews")[0]["n"] == 0


def test_high_concern_vetoes_the_paper_intent(tmp_path, monkeypatch, capsys, sleeper):
    prepared(tmp_path)
    fake = Fake(CONCERN)
    use_fake(monkeypatch, fake)
    ingest(monkeypatch, tmp_path, sleeper, ai_env(tmp_path))
    out = capsys.readouterr().out
    assert "ai review" in out and "concern/high" in out
    assert "risk REJECTED" in out and "AI_REVIEW" in out and approvals(tmp_path) == 0
    assert rows(tmp_path, "SELECT * FROM ai_reviews")[0]["signal_id"] is not None
    assert fake.calls == 1


def test_no_concern_does_not_change_the_outcome(tmp_path, monkeypatch, capsys, sleeper):
    prepared(tmp_path)
    use_fake(monkeypatch, Fake(FINE))
    ingest(monkeypatch, tmp_path, sleeper, ai_env(tmp_path))
    assert "risk APPROVED" in capsys.readouterr().out and approvals(tmp_path) == 1


def test_broken_or_expired_ai_leaves_the_system_fully_working(
    tmp_path, monkeypatch, capsys, sleeper
):
    for reply in (AiAuthError("401"), AiTransientError("overloaded"), RuntimeError("bug")):
        prepared_dir = tmp_path / type(reply).__name__
        prepared_dir.mkdir()
        prepared(prepared_dir)
        use_fake(monkeypatch, Fake(reply))
        code = ingest(monkeypatch, prepared_dir, sleeper, ai_env(prepared_dir))
        out = capsys.readouterr().out
        assert code == 0 and "risk APPROVED" in out, (reply, out)
        assert approvals(prepared_dir) == 1
        alerts = (
            (prepared_dir / "alerts.log").read_text()
            if (prepared_dir / "alerts.log").exists()
            else ""
        )
        assert "intent_" in alerts  # normal alerting continues


def test_expired_key_is_remembered_and_flagged_without_calling_again(
    tmp_path, monkeypatch, capsys, sleeper
):
    prepared(tmp_path)
    fake = Fake(AiAuthError("401"))
    use_fake(monkeypatch, fake)
    e = ai_env(tmp_path)
    ingest(monkeypatch, tmp_path, sleeper, e)
    assert cli.main(["ai", "status"], e) == 0
    status = capsys.readouterr().out
    assert "NOT IN USE" in status and "rejected" in status
    calls = fake.calls
    assert cli.main(["ai", "test"], e) == 3  # skipped: no call attempted
    assert fake.calls == calls


def test_ai_missing_sdk_package_is_survivable(tmp_path, monkeypatch, capsys, sleeper):
    prepared(tmp_path)

    def no_sdk(_s):
        raise AiTransientError("the 'anthropic' package is not installed")

    monkeypatch.setattr(cli, "AiGateway", lambda s: AiGateway(s, factory=no_sdk))
    ingest(monkeypatch, tmp_path, sleeper, ai_env(tmp_path))
    assert "risk APPROVED" in capsys.readouterr().out


def test_status_test_and_review_commands(tmp_path, monkeypatch, capsys, sleeper):
    prepared(tmp_path)
    off = env(tmp_path, **RISK_ENV)
    assert cli.main(["ai", "status"], off) == 0
    out = capsys.readouterr().out
    assert "NOT IN USE" in out and "disabled" in out
    assert cli.main(["ai", "test"], off) == 3
    use_fake(monkeypatch, Fake(FINE))
    e = ai_env(tmp_path, AUTOTRADE_AI_CACHE_TTL_SECONDS="0")  # no cache: each call is real
    ingest(monkeypatch, tmp_path, sleeper, e)  # creates a signal
    capsys.readouterr()
    assert cli.main(["ai", "status"], e) == 0
    assert "USABLE" in capsys.readouterr().out
    use_fake(monkeypatch, Fake("ok"))
    assert cli.main(["ai", "test"], e) == 0
    sid = rows(tmp_path, "SELECT id FROM signals")[0]["id"]
    use_fake(monkeypatch, Fake(CONCERN))
    assert cli.main(["ai", "review", "--signal", str(sid)], e) == 0
    assert "concern/high" in capsys.readouterr().out
    assert cli.main(["ai", "review", "--signal", "999"], e) == 1


def test_daily_report_gets_a_labelled_ai_summary_only_when_available(tmp_path, monkeypatch, capsys):
    e = ai_env(tmp_path, AUTOTRADE_REPORT_DIR=str(tmp_path / "r"))
    cli.main(["db", "init"], e)
    use_fake(monkeypatch, Fake("Data collection ran normally; no trades were made."))
    capsys.readouterr()
    assert cli.main(["report", "daily"], e) == 0
    out = capsys.readouterr().out
    assert "## AI summary (generated by claude-haiku-5-5" in out and "no trades were made" in out
    assert "Live trading: LOCKED" in out  # the factual report is untouched
    use_fake(monkeypatch, Fake(AiTransientError("down")))
    assert cli.main(["report", "daily", "--date", "2026-01-02"], e) == 0
    assert "AI summary not available" in capsys.readouterr().out
    assert (
        cli.main(
            ["report", "daily", "--date", "2026-01-03"],
            env(tmp_path, AUTOTRADE_REPORT_DIR=str(tmp_path / "r")),
        )
        == 0
    )
    assert "AI summary" not in capsys.readouterr().out


def test_no_secret_reaches_storage_or_logs(tmp_path, monkeypatch, capsys, sleeper):
    prepared(tmp_path)
    fake = Fake(CONCERN)
    use_fake(monkeypatch, fake)
    ingest(monkeypatch, tmp_path, sleeper, ai_env(tmp_path))
    dump = json.dumps([dict(r) for r in rows(tmp_path, "SELECT * FROM ai_reviews")])
    dump += capsys.readouterr().out
    log = tmp_path / "alerts.log"
    dump += log.read_text() if log.exists() else ""
    assert "sk-test-not-real" not in dump and NEW[:8] in dump
