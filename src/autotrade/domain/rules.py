"""Shared constructors for rule results (used by the safety screen and the risk gate)."""

from __future__ import annotations

from autotrade.domain.models import RuleResult, RuleStatus


def rule_result(
    rule: str,
    status: RuleStatus,
    observed: object = None,
    threshold: object = None,
    detail: str | None = None,
) -> RuleResult:
    return RuleResult(
        rule=rule,
        status=status,
        observed=None if observed is None else str(observed),
        threshold=None if threshold is None else str(threshold),
        detail=detail,
    )


def unknown(rule: str, why: str) -> RuleResult:
    """Missing, stale or unverifiable critical data: treated as a rejection by every consumer."""
    return rule_result(rule, RuleStatus.UNKNOWN, detail=why)
