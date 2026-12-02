import asyncio

import pytest

from autotrade.data.providers.rpc_adapters import RpcTokenMetadataProvider
from autotrade.data.providers.token_ext import metadata_names, normalize_extensions
from autotrade.data.storage import repositories as repo
from tests.conftest import MINT, WALLET, make_rpc, mint_account, rpc_transport

run = asyncio.run
# Shape captured live from a Token-2022 mainnet mint (metadataPointer + tokenMetadata).
LIVE = [
    {"extension": "metadataPointer", "state": {"authority": None, "metadataAddress": MINT}},
    {
        "extension": "tokenMetadata",
        "state": {
            "additionalMetadata": [],
            "mint": MINT,
            "name": "Flywheel",
            "symbol": "FLYWHEEL",
            "updateAuthority": None,
            "uri": "https://x.test/m",
        },
    },
]
# Shape per the Solana jsonParsed docs for fee/delegate/hook extensions (not a live capture).
DOCS = [
    {
        "extension": "transferFeeConfig",
        "state": {
            "newerTransferFee": {"epoch": 9, "maximumFee": 5, "transferFeeBasisPoints": 250},
            "olderTransferFee": {"epoch": 1, "maximumFee": 1, "transferFeeBasisPoints": 10},
            "transferFeeConfigAuthority": WALLET,
            "withdrawWithheldAuthority": None,
            "withheldAmount": 0,
        },
    },
    {"extension": "permanentDelegate", "state": {"delegate": WALLET}},
    {"extension": "transferHook", "state": {"authority": None, "programId": WALLET}},
    {"extension": "defaultAccountState", "state": {"accountState": "frozen"}},
    {"extension": "pausableConfig", "state": {"authority": WALLET}},
]


def test_live_shape_normalises_and_exposes_onchain_names():
    exts = normalize_extensions(LIVE)
    assert [e.name for e in exts] == ["metadataPointer", "tokenMetadata"]
    assert metadata_names(LIVE) == ("FLYWHEEL", "Flywheel")
    assert metadata_names([]) == (None, None) and metadata_names(None) == (None, None)


def test_docs_shape_keeps_only_analysed_fields():
    d = {e.name: e.detail for e in normalize_extensions(DOCS)}
    assert d["transferFeeConfig"] == {"fee_bps": "250", "config_authority": WALLET}  # larger fee
    assert (
        "fee_bps"
        not in normalize_extensions([{"extension": "transferFeeConfig", "state": {}}])[0].detail
    )
    assert d["permanentDelegate"] == {"delegate": WALLET}
    assert d["transferHook"]["program_id"] == WALLET
    assert d["defaultAccountState"] == {"state": "frozen"}
    assert d["pausableConfig"] == {"authority": WALLET}


@pytest.mark.parametrize(
    "bad", ["x", {"extension": "a"}, [1], [{"extension": 5}], [{"extension": "a", "state": "no"}]]
)
def test_malformed_extension_data_raises(bad):
    with pytest.raises(ValueError):
        normalize_extensions(bad)


def token2022_account(extensions, space=None):
    acct = mint_account(program="spl-token-2022")
    if space is None:
        acct.pop("space", None)
    else:
        acct["space"] = space
    if extensions is not None:
        acct["data"]["parsed"]["info"]["extensions"] = extensions
    acct["owner"] = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
    return acct


def test_provider_parses_token_2022_extensions_and_names(clock, sleeper):
    rpc = make_rpc(
        rpc_transport(lambda m, p: {"context": {"slot": 1}, "value": token2022_account(LIVE)}),
        clock,
        sleeper,
    )
    t = run(RpcTokenMetadataProvider(rpc).get_token(MINT)).items[0]
    assert t.symbol == "FLYWHEEL" and t.name == "Flywheel"
    assert [e.name for e in t.extensions] == ["metadataPointer", "tokenMetadata"]
    assert t.token_program == "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"


def test_base_size_mint_without_extensions_is_verified_empty(clock, sleeper):
    rpc = make_rpc(
        rpc_transport(
            lambda m, p: {"context": {"slot": 1}, "value": token2022_account(None, space=82)}
        ),
        clock,
        sleeper,
    )
    assert run(RpcTokenMetadataProvider(rpc).get_token(MINT)).items[0].extensions == ()


@pytest.mark.parametrize("space", [None, 0, 165, 200, True, "82"])
def test_missing_extension_data_is_unknown_not_empty(clock, sleeper, space):
    rpc = make_rpc(
        rpc_transport(
            lambda m, p: {"context": {"slot": 1}, "value": token2022_account(None, space=space)}
        ),
        clock,
        sleeper,
    )
    assert run(RpcTokenMetadataProvider(rpc).get_token(MINT)).items[0].extensions is None


def test_malformed_extensions_reject_the_record(clock, sleeper):
    rpc = make_rpc(
        rpc_transport(lambda m, p: {"context": {"slot": 1}, "value": token2022_account("garbage")}),
        clock,
        sleeper,
    )
    res = run(RpcTokenMetadataProvider(rpc).get_token(MINT))
    assert res.items == [] and "extensions" in res.rejections[0]


def test_extensions_persist_and_update(db, clock, sleeper):
    rpc = make_rpc(
        rpc_transport(lambda m, p: {"context": {"slot": 1}, "value": token2022_account(DOCS)}),
        clock,
        sleeper,
    )
    t = run(RpcTokenMetadataProvider(rpc).get_token(MINT)).items[0]
    with db.session() as conn, db.transaction(conn):
        assert repo.upsert_token(conn, t) is repo.Outcome.INSERTED
        row = conn.execute("SELECT extensions FROM tokens").fetchone()
    assert "permanentDelegate" in row["extensions"]
    clock.advance(30)
    rpc2 = make_rpc(
        rpc_transport(lambda m, p: {"context": {"slot": 1}, "value": token2022_account(LIVE)}),
        clock,
        sleeper,
    )
    t2 = run(RpcTokenMetadataProvider(rpc2).get_token(MINT)).items[0]
    with db.session() as conn, db.transaction(conn):
        assert repo.upsert_token(conn, t2) is repo.Outcome.UPDATED
        row = conn.execute("SELECT extensions, symbol FROM tokens").fetchone()
    assert "permanentDelegate" not in row["extensions"] and row["symbol"] == "FLYWHEEL"


# ---- malformed fixtures and properties (fail-closed) ----
MALFORMED = [
    [
        {
            "extension": "transferFeeConfig",
            "state": {"newerTransferFee": {"transferFeeBasisPoints": {}}},
        }
    ],
    [
        {
            "extension": "transferFeeConfig",
            "state": {"newerTransferFee": {"transferFeeBasisPoints": "x"}},
        }
    ],
    [
        {
            "extension": "transferFeeConfig",
            "state": {"newerTransferFee": {"transferFeeBasisPoints": -1}},
        }
    ],
    [
        {
            "extension": "transferFeeConfig",
            "state": {"newerTransferFee": {"transferFeeBasisPoints": 10001}},
        }
    ],
    [
        {
            "extension": "transferFeeConfig",
            "state": {"newerTransferFee": {"transferFeeBasisPoints": True}},
        }
    ],
    [
        {
            "extension": "transferFeeConfig",
            "state": {"newerTransferFee": {"transferFeeBasisPoints": [1]}},
        }
    ],
    {"extension": "x"},
    42,
    [None],
    [{"state": {}}],
]


@pytest.mark.parametrize("bad", MALFORMED)
def test_malformed_rpc_fixtures_raise_valueerror_only(bad):
    with pytest.raises(ValueError):
        normalize_extensions(bad)


def test_missing_state_keeps_fields_missing():
    for name in ("permanentDelegate", "transferHook", "pausableConfig", "defaultAccountState"):
        for item in ({"extension": name}, {"extension": name, "state": None}):
            assert normalize_extensions([item])[0].detail == {}


@pytest.mark.parametrize("raw", ["null", "{}", "0", '"x"', "[1]", '[{"detail": {}}]', "not json"])
def test_analyzer_never_passes_malformed_stored_data(raw):
    from autotrade.config import SafetyPolicy
    from autotrade.domain.models import RuleStatus
    from autotrade.safety.extensions import analyze

    assert analyze(raw, SafetyPolicy()).status is RuleStatus.UNKNOWN


def test_analyze_none_and_empty_distinguished():
    from autotrade.config import SafetyPolicy
    from autotrade.domain.models import RuleStatus
    from autotrade.safety.extensions import analyze

    assert analyze(None, SafetyPolicy()).status is RuleStatus.UNKNOWN
    assert analyze("[]", SafetyPolicy()).status is RuleStatus.PASS


def test_property_normalise_and_analyse_never_pass_dangerous_or_crash():
    import json

    from hypothesis import given
    from hypothesis import strategies as st

    from autotrade.config import SafetyPolicy
    from autotrade.domain.models import RuleStatus
    from autotrade.safety.extensions import analyze

    scalar = st.none() | st.booleans() | st.integers(-5, 20000) | st.text(max_size=8)
    state = st.dictionaries(
        st.sampled_from(
            [
                "delegate",
                "programId",
                "authority",
                "accountState",
                "transferFeeConfigAuthority",
                "newerTransferFee",
                "olderTransferFee",
            ]
        ),
        scalar | st.dictionaries(st.just("transferFeeBasisPoints"), scalar, max_size=1),
        max_size=5,
    )
    name = st.sampled_from(
        [
            "permanentDelegate",
            "transferHook",
            "pausableConfig",
            "defaultAccountState",
            "transferFeeConfig",
            "weird",
            "tokenMetadata",
        ]
    )
    item = st.fixed_dictionaries({"extension": name}, optional={"state": state | st.none()})

    @given(st.lists(item, max_size=4))
    def check(raw):
        try:
            exts = normalize_extensions(raw)
        except ValueError:
            return
        stored = json.dumps([{"name": e.name, "detail": e.detail} for e in exts])
        res = analyze(stored, SafetyPolicy(allow_token_2022=True))
        if res.status is RuleStatus.PASS:
            for e in exts:
                assert e.name in ("tokenMetadata",) or e.name in (
                    "permanentDelegate",
                    "transferHook",
                    "pausableConfig",
                    "defaultAccountState",
                    "transferFeeConfig",
                )
                if e.name == "permanentDelegate":
                    assert e.detail.get("delegate", "x") in (None, "")
                if e.name == "defaultAccountState":
                    assert e.detail.get("state") == "initialized"
                if e.name == "transferFeeConfig":
                    assert "fee_bps" in e.detail and "config_authority" in e.detail
                if e.name == "weird":
                    raise AssertionError("unrecognised extension passed")

    check()
