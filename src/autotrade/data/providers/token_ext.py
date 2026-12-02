"""Token-2022 extension normalisation from `getAccountInfo` (jsonParsed) mint data.

Live shape (verified on mainnet): `data.parsed.info.extensions` is a list of
`{"extension": <name>, "state": {...}}`. Only the fields the safety screen needs are kept."""

from __future__ import annotations

from typing import Any

from autotrade.domain.models import TokenExtension


def _s(v: Any) -> str | None:
    return None if v is None else str(v)


BASE_MINT_SPACE = 82  # bytes of a Token-2022 mint with no extensions (spl-token-2022 layout)


def _bps(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int | str):
        raise ValueError("transfer fee basis points malformed")
    try:
        bps = int(value)
    except ValueError as exc:
        raise ValueError("transfer fee basis points malformed") from exc
    if not 0 <= bps <= 10_000:
        raise ValueError("transfer fee basis points out of range")
    return bps


def _fee_bps(state: dict[str, Any]) -> str | None:
    # Both the current and the scheduled ("older") fee matter; report the larger one.
    values = []
    for key in ("newerTransferFee", "olderTransferFee"):
        fee = state.get(key)
        if isinstance(fee, dict) and fee.get("transferFeeBasisPoints") is not None:
            values.append(_bps(fee["transferFeeBasisPoints"]))
    return str(max(values)) if values else None


def _present(state: dict[str, Any], /, **fields: str) -> dict[str, str | None]:
    """Keep only fields the RPC actually returned. A missing key stays missing (=> UNKNOWN
    downstream); an explicit null is kept as None (= verified 'not set')."""
    return {out: _s(state[src]) for out, src in fields.items() if src in state}


def normalize_extensions(raw: Any, *, space: Any = None) -> tuple[TokenExtension, ...] | None:
    """None = extension data missing/unverifiable (UNKNOWN downstream); () = verified empty.

    jsonParsed omits `extensions` for a mint without any, so an absent key is only accepted as
    "empty" when the account is exactly the base mint size. Raises ValueError on malformed input
    (the caller rejects the token record)."""
    if raw is None:
        return () if space == BASE_MINT_SPACE and not isinstance(space, bool) else None
    if not isinstance(raw, list):
        raise ValueError("extensions must be a list")
    out: list[TokenExtension] = []
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("extension"), str):
            raise ValueError("malformed extension entry")
        name, state = item["extension"], item.get("state", {})
        if state is None:
            state = {}
        if not isinstance(state, dict):
            raise ValueError(f"malformed state for {name}")
        detail: dict[str, str | None] = {}
        if name == "transferFeeConfig":
            detail = _present(state, config_authority="transferFeeConfigAuthority")
            fee = _fee_bps(state)
            if fee is not None:
                detail["fee_bps"] = fee
        elif name == "permanentDelegate":
            detail = _present(state, delegate="delegate")
        elif name == "transferHook":
            detail = _present(state, program_id="programId", authority="authority")
        elif name in ("pausableConfig", "pausable"):
            detail = _present(state, authority="authority")
        elif name == "defaultAccountState":
            detail = _present(state, state="accountState")
        elif name == "mintCloseAuthority":
            detail = _present(state, authority="closeAuthority")
        out.append(TokenExtension(name=name, detail=detail))
    return tuple(out)


def metadata_names(raw: Any) -> tuple[str | None, str | None]:
    """On-chain (verified) symbol/name from the tokenMetadata extension, if present."""
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, dict) and item.get("extension") == "tokenMetadata":
            st = item.get("state") or {}
            sym, nm = st.get("symbol"), st.get("name")
            return (
                sym.strip() or None if isinstance(sym, str) else None,
                nm.strip() or None if isinstance(nm, str) else None,
            )
    return None, None
