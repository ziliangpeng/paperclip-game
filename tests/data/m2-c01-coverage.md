# M2-C01 integration coverage

Scope: **selected M2-C01 package, ten feature owners**. This file maps the
canonical IDs from `requirements/data/execution-plan.json` to implementation
and evidence. Match the checkout containing this file to the verification SHA
in the PR (and separately in the post-merge main record). The browser marker
reports `ciCheckoutSha`; the evaluator marker reports `head` and evidence-input
hashes. An old marker or this file alone is not an execution result.

## Evidence keys

- **Playable / retained**: `python3 -B scripts/run_browser_tests.py target/debug/paperclip-game --require-browser`.
  `NATIVE_M2_C01_UNLOCK_EVIDENCE` records two separate fresh routes.
  `NATIVE_M2_C01_AWARD_EVIDENCE.playable` is the fresh public path only; it
  contains authoritative GET initial/final Views and an ordered operation trace.
  Bulk Make operations are represented as contiguous command-ID ranges with
  verified applied counts and first/last receipt revisions. Online sales and
  unlock checkpoints, two allocations, capacity rejection, replay/conflict,
  refresh, process restart and the old-run SSE ID are recorded separately.
  `retainedCatchUp` and `largeAward` are owned V4 database fixtures, not fresh
  play. Catch-up starts with Wire for one production tick that crosses 3,000, 5,000,
  8,000 and 13,000; GET, SSE, native render and the committed cursor agree.
  Later ticks, a same-key retry and the restarted run add no duplicate.
  `liveWidthAllocations` is two separate accepted V4 fixtures: native Make
  widens live Trust, and a two-target production tick grants one available
  Trust for native Add Memory, widening both Memory and its capacity. Both
  actions are observed through live SSE, current GET and same-run reconnect;
  this is not a claim that the oversized state can be reloaded from disk.
- **Engine/API/storage**: `cargo test --locked --all-targets` on Linux x86_64.
  The fake-clock writer tests are controlled scheduling evidence, not real
  wall-clock observations. `tests/persistence.rs` uses actual SQLite schema
  fixtures, including V1/V2/V3 migration and post-migration allocation; these
  are separate from the fresh playable sequence's actual V4 restart.
  `src/api/tests.rs` runs typed socket-level GET/SSE/reconnect from accepted
  V4 states with a controlled clock: both first-tick overflow cases, exact
  16,406-byte standard and 16,407-byte combined Ops, Trust/available Trust
  overflow, Trust cursor carry, and live Memory/capacity overflow. The PR's
  Assumptions table gives the field bounds and the separate #50 reload scope.
- **Numeric**: `python3 -B scripts/check_m2_c01_evidence.py` on Linux x86_64.
  Search the job log for `NATIVE_M2_C01_EVALUATOR_EVIDENCE` and `NATIVE_C01`.
  This runs the production evaluator, raw overflow, historical replay,
  independent kernel checks and Decimal comparisons from the checked-out SHA.
  See [PCG-026 proof and provenance](m2-c01-evaluator/README.md).

## Ten canonical owners

| ID | Implementation | Evidence to match to the execution record |
|---|---|---|
| `PROG-COMP-UNLOCK` | `src/game/economy.rs::computational_resources_unlock_condition`, `observe_computational_resources`; `src/runtime.rs` invokes the latch in the writer | `tests/m2_c01_unlock.rs` exact boundaries, atomic latch, and pre/post snapshots; `actual_commands_expose_both_computational_unlock_routes_through_typed_get`; native `lifetimeRoute` and `strandedRoute` show the exact triggers and simultaneous availability plus one message. |
| `RES-TRUST` | `src/game/state.rs::ProState` (fresh defaults, total vs. available capacity); `src/snapshot.rs::ProSnapshot`; `src/api/view.rs::ProductionView` | `tests/m2_c01_trust.rs` fresh 2 and 3,000 target, exact progression, V4 preservation and V3 defaults; `playable` shows 2 → 3 → 4 with allocation not spending total Trust. |
| `PROG-TRUST` | `src/game/economy.rs::observe_trust_targets`, `add_processor`, `add_memory` | `exact_target_table_multi_crossings_replays_and_fixed_words` (3,000/5,000/8,000/13,000 and later recurrence), adjacent 161-digit targets and five-line retention tests; writer `one_production_tick_crosses_two_trust_targets_before_queued_allocation` verifies serialized order, retries and restore; `playable`, `retainedCatchUp` and `largeAward` verify public observations. |
| `UI-TRUST` | `static/index.html`, `static/app.js`, `static/view-model.js` Trust, next target, allocation-capacity and existing console rendering | `playable` fresh single crossings and rejection; `retainedCatchUp` ordered exact console parity in GET/SSE/Chrome and after restore; `largeAward` SSE-only native crossing and GET-only recovery; native `strandedRoute` rejection feedback. All four per-target messages remain in the five-line history for the retained fixture. |
| `ACT-PROCESSOR-ADD` | `src/api` closed command envelope; `src/game/economy.rs::add_processor`; `src/game/evaluator.rs::creativity_speed_ratio_stages` | `closed_allocation_commands_cover_retries_arguments_full_capacity_and_domain`, `concurrent_allocation_serializes_capacity_and_coalesces_same_key`; native `allocationPending`, replay/conflict and P2; migration tests and numeric rows below. |
| `ACT-MEMORY-ADD` | `src/api` closed command envelope; `src/game/economy.rs::add_memory`; `src/game/state.rs::standard_ops_capacity` | Same API retry, boundary and contention tests; `standard_ops_caps_without_banking_surplus_before_memory_allocation`; native `allocationPending` and `playable` show M2, 1,000 → 2,000 cap and one benefit. |
| `RES-COMPUTE` | Exact Processor/Memory, speed, standard/temporary pools in `ProState` and `ProSnapshot`; public pools and derived values in `ProductionView` (speed is retained authority, not a new UI field) | `v4_restore_retains_stored_speed_targets_and_ops_without_recompute`, `actual_schema_three_migration_retains_old_compute_progress_and_c01_defaults`, `actual_schema_migrations_preserve_processor_allocation_boundaries`; typed `retained_v4_combined_ops_decode_through_get_sse_and_reconnect` and `retained_v4_max_memory_capacity_decodes_through_get_sse_and_reconnect`. |
| `SYS-TRUST-OPS-CREATIVITY` | C01 capacity and evaluator only: `src/game/economy.rs::{check_allocation_availability,advance_standard_ops}` and `src/game/evaluator.rs` | `strict_allocation_capacity_benefits_and_outward_domain_are_atomic`, controlled writer crossing/allocation; native `playable` and numeric evidence. No activation or generation of Creativity. |
| `UI-COMPUTATION` | Native panel, control handlers and exact readouts in `static/index.html`, `app.js`, `commands.js`, `stream.js`, `view-model.js` | Native unlock and `allocationPending` prove empty typed commands, no local grant, and two-context readouts of standard/temporary/combined/max; `playable` restart has one refreshed and one unrefreshed page plus independent Agent GET and old-run SSE. `largeAward` verifies exact oversized rendering. |
| `PROG-OPS` | `src/game/economy.rs::advance_standard_ops` and `src/runtime.rs` serialized phase order; `src/snapshot.rs` restores both pools | `standard_ops_regeneration_is_exact_for_small_and_large_counts`, `standard_ops_caps_without_banking_surplus_before_memory_allocation`, `production_crossing_earns_ops_on_the_unlock_update`, and controlled writer continuation; native revision-based P1/P2 Ops checks and V4 old-run reconnect parity. |

## Numeric speed and Trust feedback

| Proof area | Implementation and exact-checkout evidence |
|---|---|
| Exact points / domain | Fresh stored speed is 1 (`ProState::fresh`); helper P=1 is exactly zero, P=2 has positive exact native grid reference `1.645271921560140793`. `tests/m2_c01_evaluator.rs` and native/head sweep cover `[1,2^923]` and neighbors. The PCG-026 proof derives the fresh legal bound `P <= T <= 2 + lifetime <= 2 + 1000*2^53 < 2^923`; C03 adds no route at this checkout. #43's distinct retained out-of-domain candidate `P+1` rejects before mutation; it is not a new cap or a change to stored counts. See real migration boundary tests. |
| Conversion / rejection | `ExactRatio::to_f64` uses exact quotient/remainder and ties-to-even with the domain checked first. `exact_p_conversion_covers_binary53_and_ties_to_even`, `exact_ratio_conversion_checks_both_sides_and_the_tie_at_overflow`, exact-domain helper negatives and native raw composition overflow distinguish conversion-to-nonfinite, nonintegral, below-one, above-upper and command rejection. No clamp or null. |
| Named composition / finite range | `creativity_speed_ratio_stages` and `normalized_processor_power` bind L = log10(P), Q = P^(11/10), R = L*Q + P - 1 in order, with exact P=1 and finite stage checks; proof, pinned `libm`, native sweep and Decimal/source comparison distinguish this from the preexisting exponent 1.15. |
| Continuous / composite error | PCG-026 proof and independent kernel certificate bound input rounding, log, both power reductions, product, addition and subtraction. Decimal checks the `2^-48` valid nonzero relative budget; exact zero and the absolute bound handle cancellation (no global epsilon). The native raw-overflow test covers pre-mutation nonfinite handling. |
| Final grid | `processor_speed_to_amount` makes one toward-zero `10^-18` conversion from the final exact dyadic, never at an intermediate. Boundary vectors are below/on/above exact and nearest dyadics. Decimal outward enclosures independently adjudicate error budgets; an unresolved source floor/ceil relation stays explicitly indeterminate, not a falsely certified exact-source rounding. Repeated P is bit/grid identical; V4 preserves stored speed without recomputing. |
| Independent / native | `tests/generate_m2_c01_references.py`, `tests/data/m2-c01-evaluator/{generation.json,references.json,sweep.native}`, certificate and HEAD-bound native evidence marker bind exact exponent, independent source/error bounds, requested and observed rows and hashes. Historical replay alone is not current native execution. |
| Per-target feedback | Award table and controlled writer check every attained target; fresh browser trace correlates both target commands with +1, cursor and existing console through GET/SSE/native. Retained tick exposes four ordered increments and messages, with later tick, same-key replay and restoration checks. No debug event or special wording added. |

## Scope limits

No M2-C02 offers, eligibility, purchase lifecycle, Beg for More Wire, additive
production/Wire projects or completed `ENG-PROJECT-OFFER-LATCH`; no M2-C03
Creativity activation, generation, pause, currency or UI; no RevTracker,
Xavier/reset, Quantum or temporary-Operations behavior. The stored temporary
balance is only preserved and projected. No M3 or later milestone, full M2,
full `ENG-TRUST-OPS-CREATIVITY`, `E2E-XAVIER-ALLOCATION-RESET`, historical G03
transport resolution, catalog-wide completion or scenario status changes.
Issue #50's stored Amount growth is outside this change. Review, latest-main
merge-result checks and actual verification on main are separate from PR CI.
