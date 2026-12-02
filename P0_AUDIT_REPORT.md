# P0 Audit Report — Autotrade-11 (paper only)

Scope: `main` @ `b04016d` plus PR #16, audited against source (not documentation claims).
Line references are to `main` before this change unless marked *(now)*.
**Status: all P0 findings below are fixed in code with regression tests, pending independent human review. This is not a live-readiness statement. No live path, signer or key handling exists or was added.**

## Findings

### P0-1 Paper execution quote freshness
| ID | Finding | Location | Root cause | Fix |
|---|---|---|---|---|
| F1 | Orders filled against a snapshot of any age. Freshness was checked only in the risk gate at decision time, never at fill. | `paper/broker.py:90-99, 172` | `_first_at_or_after` bounded the quote by `observed_at <= now` only; no `now - observed_at` limit. | `_fresh_tick` (broker.py): quote must be within `AUTOTRADE_PAPER_MAX_FILL_QUOTE_AGE_SECONDS` (default 30). No fresh quote ⇒ entry stays pending until expiry, then `missed`. |
| F2 | Future-dated or invalid quotes usable: `received_at` ignored; price/liquidity not checked for finite/positive at fill. | `broker.py:80-99` | Query filtered only `observed_at`. | Both `observed_at` and `received_at` must be `<= now`; `CAST(price)>0 AND CAST(liquidity)>0` (NaN casts to 0, so excluded). |
| F3 | A delayed broker (restart, slow cycle) filled at the *oldest* tick after the latency point, even if newer data existed. | `broker.py:172` | `ORDER BY observed_at ASC`. | Newest fresh tick at/after the latency point. On-time cycles pick the same tick as before. |
| F3b | A pending exit with no fresh quote blocked the dead-token path forever (`detect_exits` skips positions with a pending order). | `broker.py:107-111` | No handover. | Exit with no usable quote for `dead_after_seconds` is closed `missed` and reissued as a dead exit next cycle. |

Existing checks kept: price vs stop, liquidity floor, impact cap, cash, kill switch (added in PR #16). Pending entries remain bounded by `expires_at`.

### P0-2 Mark-to-market risk
| ID | Finding | Location | Root cause | Fix |
|---|---|---|---|---|
| F4 | Open positions valued from a mark of any age, including future-dated rows; a position with no quote was silently valued at cost. Daily/drawdown gates therefore trusted unverified equity. | `paper/ledger.py:49-62, 65-80`; `paper/portfolio.py:22` | `last_prices` had no `now`/age concept. | `ledger.last_marks/stale_marks` (future rows ignored); `PortfolioState.stale_marks`; new risk rule `marks_fresh` ⇒ **UNKNOWN (entry rejected)** if any open position mark is missing or older than `AUTOTRADE_RISK_MARK_MAX_AGE_SECONDS` (300). |
| F5 | Daily loss stop counted realized PnL only (fixed in PR #16 by using equity − start-of-day). **PR #16 introduced a new defect found in this audit:** the persisted peak could ratchet up on stale marks. | `risk/engine.py:250-258`; `risk/state.py:update_peak` | Peak updated from unverified equity. | Peak only ratchets when all marks are fresh (`state.current_peak` otherwise). |

Drawdown halt (PR #16) is retained: breach ⇒ rejection + persistent halt; release re-baselines.

### P0-3 Token-2022 fail-closed
| ID | Finding | Location | Root cause | Fix |
|---|---|---|---|---|
| F6 | A Token-2022 mint whose RPC response had no `extensions` key was recorded as **verified empty** and passed. | `data/providers/token_ext.py:30`; `rpc_adapters.py:63` | `None → ()`. jsonParsed omits the key for empty mints, so absence is ambiguous. | Absent key is "empty" only if account `space == 82` (base mint size); otherwise `None` ⇒ UNKNOWN. |
| F7 | Missing required fields were read as "safe": `d.get("delegate")`, `programId`, pausable `authority`, and `defaultAccountState` (`None` allowed). `state or {}` hid a missing state. | `safety/extensions.py:60-72`; `token_ext.py:37` | Absence and explicit null were indistinguishable. | Normaliser keeps only fields the RPC returned; analyser: missing key ⇒ UNKNOWN, explicit null ⇒ "not set", `defaultAccountState` anything but `initialized` ⇒ FAIL. Also `transferHook` with a live authority ⇒ FAIL (can install a hook later). |
| F8 | Unrecognised extensions returned UNKNOWN (not a reject); stored `null`, `{}`, `0` passed as "no extensions". | `extensions.py:49, 80` | `if not items`. | Unrecognised ⇒ FAIL (fail-closed); stored data must be a list of well-formed entries else UNKNOWN. |
| F9 | Transfer-fee basis points not range-checked: a **negative** value passed the `> max` test; `True` coerced to 1; non-numeric input surfaced as an unrelated exception. | `token_ext.py:23` | bare `int()`. | `_bps`: int/str only, 0..10 000, else `ValueError` ⇒ record rejected. |
| F10 | Token-2022 enabled by default although parsing is unverified against live data. | `config.py:165` | Default `True`. | Default **False** (`AUTOTRADE_SAFETY_ALLOW_TOKEN_2022`); mints rejected by policy until T-034 is done. |

Verified: `permanentDelegate`, `transferHook`, `pausableConfig`/`pausable`, `defaultAccountState`, `transferFeeConfig` each have missing-field (UNKNOWN), dangerous (FAIL) and benign (PASS) cases in `tests/unit/test_screening.py`, plus malformed-RPC fixtures and a Hypothesis property test in `tests/unit/test_token_ext.py`.

### P0-4 Paper validation gate
| ID | Finding | Location | Root cause | Fix |
|---|---|---|---|---|
| F11 | "N consecutive paper days" counted days with any successful **ingestion** run. A pure data-collection history could satisfy it; no paper-execution evidence was stored. | `ops/gate.py:36-50, 106-111` | No per-day paper evidence table. | Migration 12 `paper_validation_days`, written by `paper/evidence.py` from the reconcile step each cycle (cycles, reconciled cycles, mismatches, stale-mark cycles, orders/fills/failed/missed, end equity, running peak, marked drawdown, valuation policy). A day counts only with ≥ `AUTOTRADE_GATE_MIN_DAILY_CYCLES` (proposed 720) reconciled cycles and zero mismatches. Cycles closer than 30 s apart are not new evidence. Ingestion days are reported but never counted. |
| F12 | Drawdown item was "realized only" yet named "drawdown within approved budget"; excluded open-position losses. | `ops/gate.py:75-96, 160-175` | Valuation policy unstated. | Item renamed "marked-to-market drawdown …"; uses recorded marked drawdown; any stale/missing-mark cycle ⇒ UNKNOWN; realized-only figure printed and labelled "EXCLUDES open-position losses". Policy recorded per row and in `docs/M8_PREREGISTRATION.md`. |

Holdout contamination control untouched; regression test added that a contaminated holdout still fails with full paper evidence.

## Regression evidence (this branch)
| Check | Result |
|---|---|
| `ruff check .` / `ruff format --check .` | pass / pass |
| `mypy` (strict, 71 files) | pass |
| `pytest` | **578 passed**; coverage 96.15 % (gate 94 %) |
| Property tests (`tests/property`, token-ext Hypothesis test) | pass (48 passed in those paths) |
| `scripts/scan_secrets.py` | 0 findings |
| `scripts/check_tasks.py` | ok (32 tasks) |
| `pip-audit -r constraints.txt` | no known vulnerabilities. Whole-environment audit lists 55 issues in container packages (pip, httplib2, oauthlib, …) that are **not** project dependencies |
| Wheel build + clean venv install: `--help`, `db init` (migrations 1–12), `db check`, `doctor` | pass |

Raw output: `/tmp/claude-0/audit/evidence.txt` (not committed). Git diffs were read file by file; one self-inflicted bug (keyword `state` colliding with a parameter in the new normaliser) and the F5 peak defect were found by the new property/scenario tests, not by the build.

New regression tests: stale/future/future-received/missing/invalid/delayed quotes, stale-exit dead handover; multiple losing positions, recovery, stale/missing/future marks, peak not ratcheted on stale marks; Token-2022 missing/malformed/unknown/null cases and property test; gate: ingestion-only history cannot pass, mismatch/low-cycle/unreconciled days, marked vs realized labelling, rapid-cycle inflation.

## Remaining risks and blocked items
1. **T-034 (blocked):** the `space == 82` rule and "extensions omitted when empty" are inferred from the account layout; not verified against live RPC here. Token-2022 stays disabled by default until verified.
2. Unrecognised extensions now hard-reject: new benign Solana extensions will be rejected until whitelisted (intentional).
3. ~~T-035~~ closed after the audit: orders carry the approved entry price (migration 13) and an entry is refused when the fill mid exceeds it by more than `max_slippage_fraction`.
4. Held mints must stay in the ingestion watch list; otherwise marks go stale and new entries are (safely) blocked.
5. `paper_validation_days` is plain SQLite: a user with DB access can edit it. Not tamper-evident; `min_daily_cycles` (720) and the 30 s spacing are proposals, not yet frozen in the M8 pre-registration.
6. Drawdown halt needs a human `kill-switch --release`, which re-baselines the live peak (the gate's marked drawdown is recorded separately and is not reset).
7. Backtester has no wall clock, so fill-time quote age and kill switch are not mirrored there. Fill pricing parity is now tested (`tests/unit/test_parity.py`, T-032); differences are documented in that file.
8. Blocked/open: T-020 independent human review (none yet), T-021 supervised ≥ 7-day run, T-022 freeze M8 (FX, edge, budgets), real-history backtest. No strategy parameters were changed; no safety rule was weakened.

**Not live-ready.** The independent review, long paper run and the pre-registered readiness gate have not happened.
