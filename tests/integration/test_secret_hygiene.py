"""No credential may reach stdout, logs, the database, alerts or reports (task T-014).

Every secret-carrying setting is given a recognisable value and an outage is forced so error
paths (which tend to echo URLs and headers) run; then every artifact is searched."""

import httpx

from autotrade import cli
from autotrade.data.providers.dexscreener import DexScreenerProvider
from autotrade.runtime import Providers
from tests.conftest import MINT, make_rest, make_rpc
from tests.integration.test_discovery_cli import env
from tests.integration.test_risk_cli import prepared

SECRETS = {
    "rpc": "RPCKEY0123456789abcdef",
    "anthropic": "ANTHKEY0123456789abcdef",
    "jupiter": "JUPKEY0123456789abcdef",
    "birdeye": "BIRDKEY0123456789abcdef",
    "hook": "HOOKPATH0123456789abcdef",
}


def leaking_failure(request: httpx.Request) -> httpx.Response:
    # worst case: the failure text itself contains the full URL, query string and a header
    raise httpx.ConnectError(f"cannot reach {request.url} auth={request.headers}", request=request)


def test_no_secret_reaches_any_artifact_even_when_every_provider_fails(
    tmp_path, monkeypatch, capsys, sleeper, clock
):
    prepared(tmp_path)
    e = env(
        tmp_path,
        SOLANA_RPC_URL=f"https://rpc.example.test/v2/{SECRETS['rpc']}",
        ANTHROPIC_API_KEY=SECRETS["anthropic"],
        JUPITER_API_KEY=SECRETS["jupiter"],
        BIRDEYE_API_KEY=SECRETS["birdeye"],
        AUTOTRADE_ALERT_WEBHOOK_URL=f"https://hooks.example.test/{SECRETS['hook']}",
        AUTOTRADE_ALERT_FILE=str(tmp_path / "alerts.log"),
        AUTOTRADE_REPORT_DIR=str(tmp_path / "reports"),
        AUTOTRADE_AI_ENABLED="true",
        AUTOTRADE_USD_IDR_RATE="16000",
        AUTOTRADE_WATCH_MINTS=MINT,
    )

    def failing_providers(config):
        url = f"https://rpc.example.test/v2/{SECRETS['rpc']}?api-key={SECRETS['rpc']}"
        rpc = make_rpc(
            httpx.MockTransport(leaking_failure), clock, sleeper, endpoints=[url], attempts=2
        )
        dex = make_rest(
            DexScreenerProvider,
            leaking_failure,
            clock,
            sleeper,
            name="dexscreener",
            base=f"https://api.example.test/{SECRETS['jupiter']}",
            headers={"x-api-key": SECRETS["jupiter"]},
            attempts=2,
        )
        return Providers(rpc=rpc, dex=dex)

    monkeypatch.setattr(cli, "build_providers", failing_providers)
    cli.main(["ingest", "--once"], e)
    cli.main(["providers", "health"], e)
    cli.main(["healthcheck"], e)
    cli.main(["report", "daily"], e)
    cli.main(["status"], e)
    cli.main(["ai", "status"], e)
    out = capsys.readouterr()

    import sqlite3

    con = sqlite3.connect(tmp_path / "d.db")
    dump = "\n".join(con.iterdump())
    artifacts = [out.out, out.err, dump]
    for name in ("alerts.log",):
        f = tmp_path / name
        artifacts.append(f.read_text() if f.exists() else "")
    reports = tmp_path / "reports"
    artifacts += [p.read_text() for p in reports.glob("*")] if reports.exists() else []
    blob = "\n".join(artifacts)
    assert "provider" in blob.lower()  # the failure paths really ran and were recorded
    for label, secret in SECRETS.items():
        assert secret not in blob, f"{label} secret leaked"


def test_config_repr_and_dump_hide_every_secret():
    from autotrade.config import AppConfig

    cfg = AppConfig.from_env(
        {
            "ANTHROPIC_API_KEY": SECRETS["anthropic"],
            "JUPITER_API_KEY": SECRETS["jupiter"],
            "BIRDEYE_API_KEY": SECRETS["birdeye"],
            "AUTOTRADE_ALERT_WEBHOOK_URL": f"https://hooks.example.test/{SECRETS['hook']}",
        }
    )
    text = repr(cfg) + cfg.model_dump_json() + str(cfg.model_dump())
    for label in ("anthropic", "jupiter", "birdeye", "hook"):
        assert SECRETS[label] not in text, label
