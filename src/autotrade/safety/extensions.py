"""Token-2022 extension risk analysis for traders (what can hurt a buyer who wants to sell).

Benign: metadata/grouping/ownership-hygiene extensions. Dangerous: a delegate that can move or burn
holder tokens, a transfer hook (arbitrary code on every transfer), non-transferable mints, frozen
default accounts, confidential transfers (amounts cannot be audited), pausable mints with a live
authority, and transfer fees that are high or changeable.

Fail-closed: an unrecognised extension REJECTS; a recognised one whose required field the RPC
did not return is UNKNOWN (never PASS); only an explicit null means 'not set'."""

from __future__ import annotations

import json
from typing import Any

from autotrade.config import SafetyPolicy
from autotrade.domain.models import RuleResult, RuleStatus

BENIGN = frozenset(
    {
        "metadataPointer",
        "tokenMetadata",
        "groupPointer",
        "groupMemberPointer",
        "tokenGroup",
        "tokenGroupMember",
        "immutableOwner",
        "memoTransfer",
        "cpiGuard",
        "mintCloseAuthority",
    }
)
CHECKED = frozenset(
    {
        "permanentDelegate",
        "transferHook",
        "pausableConfig",
        "pausable",
        "defaultAccountState",
        "transferFeeConfig",
    }
)
ALWAYS_DANGEROUS = {
    "nonTransferable": "mint is non-transferable",
    "confidentialTransferMint": "confidential transfers hide amounts",
    "confidentialTransferFeeConfig": "confidential transfer fees",
    "confidentialMintBurn": "confidential mint/burn",
}


def _missing(d: dict[str, Any], *keys: str) -> list[str]:
    return [k for k in keys if k not in d]


def _check(name: str, d: dict[str, Any], policy: SafetyPolicy) -> tuple[list[str], list[str]]:
    """(problems, unknown) for one recognised extension. A required field that the RPC did not
    return is UNKNOWN; an explicit null means 'not set' and is verified."""
    problems: list[str] = []
    unknown: list[str] = []
    if name == "permanentDelegate":
        if _missing(d, "delegate"):
            unknown.append("permanentDelegate: delegate field missing")
        elif d["delegate"]:
            problems.append("permanentDelegate: a delegate can move/burn any holder's tokens")
    elif name == "transferHook":
        if _missing(d, "program_id"):
            unknown.append("transferHook: programId field missing")
        elif d["program_id"]:
            problems.append("transferHook: custom program runs on every transfer")
        elif d.get("authority"):
            problems.append("transferHook: authority can install a hook later")
    elif name in ("pausableConfig", "pausable"):
        if _missing(d, "authority"):
            unknown.append(f"{name}: authority field missing")
        elif d["authority"]:
            problems.append("pausable: an authority can pause all transfers")
    elif name == "defaultAccountState":
        if d.get("state") is None:
            unknown.append("defaultAccountState: accountState missing")
        elif d["state"] != "initialized":
            problems.append(f"defaultAccountState: new accounts start {d['state']}")
    elif name == "transferFeeConfig":
        bps = d.get("fee_bps")
        if bps is None or _missing(d, "config_authority"):
            unknown.append("transferFeeConfig: fee or authority unreadable")
        elif int(bps) > policy.max_transfer_fee_bps:
            problems.append(f"transferFeeConfig: fee {bps} bps > {policy.max_transfer_fee_bps}")
        elif d["config_authority"]:
            problems.append("transferFeeConfig: authority can change the fee later")
    return problems, unknown


def analyze(raw_json: str | None, policy: SafetyPolicy) -> RuleResult:
    rule = "token_extensions"

    def unk(detail: str, observed: str | None = None) -> RuleResult:
        return RuleResult(rule=rule, status=RuleStatus.UNKNOWN, observed=observed, detail=detail)

    if raw_json is None:
        return unk("extensions were not analysed for this mint")
    try:
        items = json.loads(raw_json)
    except ValueError:
        return unk("unreadable extension data")
    if not isinstance(items, list):
        return unk("extension data is not a list")  # e.g. JSON null is NOT 'verified empty'
    if not items:
        return RuleResult(rule=rule, status=RuleStatus.PASS, observed="none")
    if not all(isinstance(i, dict) and isinstance(i.get("name"), str) for i in items):
        return unk("malformed extension entry")
    problems: list[str] = []
    unknown: list[str] = []
    for item in items:
        name = item["name"]
        d = item.get("detail")
        if not isinstance(d, dict):
            unknown.append(f"{name}: detail missing")
            continue
        if name in BENIGN:
            continue
        if name in ALWAYS_DANGEROUS:
            problems.append(f"{name}: {ALWAYS_DANGEROUS[name]}")
        elif name in CHECKED:
            try:
                p, u = _check(name, d, policy)
            except (ValueError, TypeError):
                p, u = [], [f"{name}: unparseable value"]
            problems += p
            unknown += u
        else:
            problems.append(f"{name}: unrecognised extension (fail-closed)")
    names = ",".join(i["name"] for i in items)
    if problems:
        return RuleResult(
            rule=rule, status=RuleStatus.FAIL, observed=names, detail="; ".join(problems)
        )
    if unknown:
        return unk("; ".join(unknown), names)
    return RuleResult(rule=rule, status=RuleStatus.PASS, observed=names)
