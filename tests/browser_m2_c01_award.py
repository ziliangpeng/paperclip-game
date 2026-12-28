#!/usr/bin/env python3
"""Real Chrome/HTTP/SSE/SQLite evidence for #43-A Trust and allocation."""
from __future__ import annotations

from contextlib import closing
from decimal import Decimal, localcontext
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import check_api_process as api  # noqa: E402
import check_persistence_process as stored  # noqa: E402


RESOURCE_FIELDS = {
    "lifetime_clips": "lifetime",
    "wire": "wire",
    "trust": "trust",
    "processors": "processors",
    "memory": "memory",
    "available_trust": "availableTrust",
    "next_trust_target": "nextTrustTarget",
    "temporary_ops": "temporaryOps",
    "standard_ops_capacity": "standardOpsCapacity",
    "console_messages": "consoleMessages",
}
UNLOCKED = {"computing_hidden": False, "projects_hidden": False}


def trust_announcement(target: int) -> str:
    return f"Trust target {target} reached: +1 Trust; Processor/Memory capacity increased."


def resources_match(dom: dict[str, Any], game: dict[str, Any]) -> bool:
    return (dom.get("viewState") == "ready" and not dom["computingHidden"] and
            all(dom[field] == game[key] for key, field in RESOURCE_FIELDS.items()))


def assert_resources(game: dict[str, Any], expected: dict[str, Any]) -> None:
    for field in RESOURCE_FIELDS:
        assert game[field] == expected[field], field


def assert_ops(standard: str, temporary: str, combined: str, capacity: str) -> None:
    assert Decimal("0") <= Decimal(standard) <= Decimal(capacity)
    assert Decimal(combined) == Decimal(standard) + Decimal(temporary)


def assert_view_ops(view: dict[str, Any], expected: Decimal) -> None:
    game = view["game"]
    assert Decimal(game["standard_ops"]) == expected, (view["revision"], game, expected)
    assert_ops(game["standard_ops"], game["temporary_ops"], game["combined_ops"],
               game["standard_ops_capacity"])


def assert_dom_ops(dom: dict[str, Any], expected: Decimal) -> None:
    assert Decimal(dom["standardOps"]) == expected, (dom, expected)
    assert_ops(dom["standardOps"], dom["temporaryOps"], dom["combinedOps"],
               dom["standardOpsCapacity"])


def restart_backend(binary: Path, case: dict[str, Any], label: str) -> api.Process:
    with ((case["temporary"] / f"{label}.stdout").open("wb") as out,
          (case["temporary"] / f"{label}.stderr").open("wb") as err):
        replacement = api.start_ready(binary, case["backendArguments"], case["port"],
                                      case["temporary"], out, err)
    case["backendOwner"] = replacement
    case["backendProcess"] = replacement.process
    return replacement


def close_page(browser: Any, page: Any, target: str) -> None:
    assert browser.browser_connection.call("Target.closeTarget", {"targetId": target})["success"]
    browser.pages.remove(page)
    page.close()


def seed_retained_checkpoint(database: Path, changes: dict[str, Any]) -> None:
    # Only retained tests call this on their own stopped, server-created V4 row.
    with closing(sqlite3.connect(database)) as connection, connection:
        row = connection.execute(
            "SELECT payload, checksum FROM game_snapshot WHERE slot = 'default'"
        ).fetchone()
        assert row is not None and sha256(row[0].encode()).hexdigest() == row[1]
        snapshot = api.checked_json(row[0].encode())
        snapshot["pro"].update(changes)
        payload = json.dumps(snapshot, separators=(",", ":"))
        connection.execute(
            "UPDATE game_snapshot SET payload = ?, checksum = ? WHERE slot = 'default'",
            (payload, sha256(payload.encode()).hexdigest()),
        )
        assert connection.total_changes == 1


def large_get(agent: api.Client) -> tuple[dict[str, Any], int]:
    status, raw = agent.get()
    assert status == 200 and len(raw) > 16 * 1024, (status, len(raw))
    view = api.checked_json(raw)
    api.assert_view_schema(view, availability_values=UNLOCKED)
    return view, len(raw)


def run_large_award(m1: Any, unlock: Any, binary: Path, case: dict[str, Any],
                    target_index: int, predecessor: int, target: int) -> dict[str, Any]:
    browser, state = case["browser"], case["state"]
    prior = str(target - 1)
    seed_retained_checkpoint(case["database"], {
        "lifetime_clips": prior, "unused_clips": prior, "unsold_clips": "0", "clips_sold": prior,
        "wire": "1", "trust": str(target_index - 2), "next_trust_target": str(target),
        "trust_target_predecessor": str(predecessor), "standard_ops": "2000",
        "temporary_ops": "0.000000000000000001",
    })
    pre_saved = stored.read_snapshot(case["database"], availability_values=UNLOCKED)["pro"]
    backend = restart_backend(binary, case, "large-before-award")
    message = trust_announcement(target)
    with closing(api.Client(case["port"])) as agent:
        before, before_bytes = large_get(agent)
        prior_game = before["game"]
        assert prior_game["lifetime_clips"] == str(target - 1) and prior_game["wire"] == "1"
        assert prior_game["next_trust_target"] == str(target)
        assert prior_game["trust"] == str(target_index - 2)
        assert (prior_game["processors"], prior_game["memory"], prior_game["available_trust"]) == (
            "2", "2", str(target_index - 6),
        )
        assert prior_game["console_messages"] == pre_saved["console_messages"]
        for field in ("processors", "memory", "standard_ops", "temporary_ops"):
            assert prior_game[field] == pre_saved[field], field

        cap = Decimal("2000")
        assert_view_ops(before, cap)
        assert prior_game["combined_ops"] == "2000.000000000000000001"
        expected = {
            **prior_game, "wire": "0", "lifetime_clips": str(target),
            "trust": str(target_index - 1),
            "available_trust": str(target_index - 5),
            "next_trust_target": str(target + predecessor),
            "console_messages": prior_game["console_messages"][1:] + [message],
        }
        # Keep the real bootstrap GET held across the crossing: both the
        # initial View and the new announcement must arrive on native SSE.
        state.hold_next_get = True
        state.get_captured.clear()
        state.get_release.clear()
        try:
            page, _, page_target = browser.new_page("/")
            assert state.get_captured.wait(8), "real large browser GET captured"
            baseline_dom = unlock.wait_dom(m1, page, lambda value: resources_match(value, prior_game),
                                           "large real SSE baseline without GET")
            assert baseline_dom["runId"] == before["run_id"]
            assert_dom_ops(baseline_dom, cap)
            receipt = unlock.native_make(m1, page, state)["response_body"]
            applied_dom = unlock.wait_dom(m1, page, lambda value:
                resources_match(value, expected) and int(value["revision"]) >= receipt["revision"],
                "large exact Trust announcement through native SSE")
            assert applied_dom["runId"] == before["run_id"]
            assert_dom_ops(applied_dom, cap)
            assert applied_dom["headlineTooltip"] == str(target)
            assert applied_dom["headlineText"] == format(target, ",")
            assert state.get_record is not None and not state.get_record["delivered"]
        finally:
            state.get_release.set()

        # Sample an independent Agent subscription after the receipt rather
        # than buffering idle tick Views during the Chrome interaction.
        with closing(api.SseClient(case["port"])) as stream:
            frame = stream.read_event()
            assert frame is not None and frame["revision"] >= receipt["revision"]
        assert frame["run_id"] == before["run_id"]
        assert_resources(frame["game"], expected)
        assert_view_ops(frame, cap)
        assert frame["game"]["console_messages"].count(message) == 1
        after, after_bytes = large_get(agent)
        assert after["run_id"] == before["run_id"] and after["revision"] >= receipt["revision"]
        assert_resources(after["game"], expected)
        assert_view_ops(after, cap)
        close_page(browser, page, page_target)
    backend.stop()
    saved = stored.read_snapshot(case["database"], availability_values=UNLOCKED)
    assert saved["revision"] >= receipt["revision"]
    for field in set(RESOURCE_FIELDS) & saved["pro"].keys():
        assert saved["pro"][field] == expected[field], field
    assert saved["pro"]["standard_ops"] == "2000"
    assert saved["pro"]["trust_target_predecessor"] == str(target)
    assert saved["pro"]["creativity_speed"] == pre_saved["creativity_speed"]

    replacement = restart_backend(binary, case, "large-after-award")
    with closing(api.Client(case["port"])) as agent:
        recovered, recovered_bytes = large_get(agent)
        assert recovered["run_id"] != frame["run_id"] and recovered["revision"] >= saved["revision"]
        assert_resources(recovered["game"], expected)
        assert_view_ops(recovered, cap)
        with closing(api.SseClient(case["port"], f"{frame['run_id']}:{frame['revision']}")) as stream:
            reconnected = stream.read_event()
            assert reconnected is not None and reconnected["run_id"] == recovered["run_id"]
            assert_resources(reconnected["game"], expected)
            assert_view_ops(reconnected, cap)

        # No stream headers or frames have been forwarded to this page. Its
        # ready post-restart DOM must come from the real oversized app GET.
        state.hold_first_stream = True
        state.first_stream_captured.clear()
        state.first_stream_release.clear()
        try:
            page, _, page_target = browser.new_page("/")
            assert state.first_stream_captured.wait(8), "real recovery SSE request captured"
            recovered_dom = unlock.wait_dom(m1, page, lambda value:
                resources_match(value, expected) and value["runId"] == recovered["run_id"],
                "large exact award recovered by the browser's GET alone")
            assert recovered_dom["headlineTooltip"] == str(target)
            assert_dom_ops(recovered_dom, cap)
            assert recovered_dom["headlineText"] == format(target, ",")
        finally:
            state.first_stream_release.set()
        unlock.public(agent, "raise_price", "large-award-post-recovery-continuation")
        continued, _ = large_get(agent)
        assert continued["run_id"] == recovered["run_id"]
        assert_resources(continued["game"], expected)
        assert_view_ops(continued, cap)
        close_page(browser, page, page_target)
    replacement.stop()
    final = stored.read_snapshot(case["database"], availability_values=UNLOCKED)["pro"]
    for field in ("console_messages", "next_trust_target", "trust_target_predecessor",
                  "creativity_speed", "standard_ops", "temporary_ops"):
        assert final[field] == saved["pro"][field], field
    return {
        "fixture": "owned-checksummed-v4-sqlite", "targetDigits": len(str(target)),
        "exactAnnouncementSha256": sha256(message.encode()).hexdigest(),
        "getBytes": [before_bytes, after_bytes, recovered_bytes],
        "awardRevision": receipt["revision"], "sseRevision": frame["revision"],
        "domRevision": applied_dom["revision"], "recoveredGetDomRevision": recovered_dom["revision"],
        "savedRevision": saved["revision"], "reconnectedSseRevision": reconnected["revision"],
        "sseOnlyBaselineAndAward": True, "getOnlyRecovery": True, "sameOpsAfterRestart": True,
        "cappedStandardOps": "2000", "combinedOps": prior_game["combined_ops"],
        "duplicateAnnouncements": 0,
    }


def run_retained_catch_up(m1: Any, unlock: Any, binary: Path, case: dict[str, Any]) -> dict[str, Any]:
    # As in the controlled two-target writer test, one real AutoClipper tick
    # consumes the entire retained spool. Here it traverses all four named targets.
    seed_retained_checkpoint(case["database"], {
        "lifetime_clips": "2999", "unused_clips": "2999", "unsold_clips": "0",
        "clips_sold": "2999", "wire": "10001", "trust": "2", "next_trust_target": "3000",
        "trust_target_predecessor": "2000", "processors": "1", "memory": "1",
        "creativity_speed": "1", "standard_ops": "1000", "temporary_ops": "0",
        "auto_clipper_revealed": True, "auto_clippers": "1000100",
        "console_messages": ["", "", "", "", unlock.ANNOUNCEMENT],
    })
    before = stored.read_snapshot(case["database"], availability_values=UNLOCKED)
    targets = [3000, 5000, 8000, 13000]
    messages = [trust_announcement(target) for target in targets]
    expected = {
        **before["pro"], "lifetime_clips": "13000", "wire": "0", "trust": "6",
        "available_trust": "4", "next_trust_target": "21000", "standard_ops_capacity": "1000",
        "console_messages": before["pro"]["console_messages"][4:] + messages,
    }

    def verify(view: dict[str, Any]) -> None:
        assert_resources(view["game"], expected)
        assert_view_ops(view, Decimal("1000"))
        assert view["clock"]["update_count"] > before["clock"]["update_count"]

    def observe_page(view: dict[str, Any], description: str) -> dict[str, Any]:
        dom = unlock.wait_dom(m1, page, lambda value:
            resources_match(value, expected) and value["runId"] == view["run_id"] and
            int(value["revision"]) >= view["revision"], description)
        assert_dom_ops(dom, Decimal("1000"))
        return dom

    backend = restart_backend(binary, case, "retained-before-catch-up")
    browser = case["browser"]
    page, _, target = browser.new_page("/")
    with closing(api.Client(case["port"])) as agent:
        caught = unlock.wait_current(m1, agent, lambda view: view["game"]["lifetime_clips"] == "13000",
                                     "real tick crosses four retained Trust targets", timeout=10)
        verify(caught)
        with closing(api.SseClient(case["port"])) as stream:
            frame = stream.read_event()
            assert frame is not None and frame["run_id"] == caught["run_id"]
            verify(frame)
            later_tick = stream.next_revision(frame["revision"] + 1)
            verify(later_tick)
        dom = observe_page(frame, "native page renders all caught-up announcements in order")
        command_id = "retained-catch-up-continuation"
        receipt = unlock.public(agent, "raise_price", command_id)
        after_command = unlock.current(agent)
        replay = unlock.public(agent, "raise_price", command_id)
        assert replay == receipt
        after_retry = unlock.current(agent)
        assert after_retry["game"]["price_per_clip"] == after_command["game"]["price_per_clip"]
        verify(after_retry)
    close_page(browser, page, target)
    backend.stop()
    saved = stored.read_snapshot(case["database"], availability_values=UNLOCKED)
    assert saved["pro"]["trust_target_predecessor"] == "13000"
    assert saved["pro"]["creativity_speed"] == before["pro"]["creativity_speed"]
    assert saved["pro"]["console_messages"] == expected["console_messages"]
    for field in set(RESOURCE_FIELDS) & saved["pro"].keys():
        assert saved["pro"][field] == expected[field], field

    replacement = restart_backend(binary, case, "retained-after-catch-up")
    with closing(api.Client(case["port"])) as agent:
        recovered = unlock.current(agent)
        assert recovered["run_id"] != frame["run_id"] and recovered["revision"] >= saved["revision"]
        verify(recovered)
        last_event_id = f"{later_tick['run_id']}:{later_tick['revision']}"
        with closing(api.SseClient(case["port"], last_event_id)) as stream:
            reconnected = stream.read_event()
            assert reconnected is not None and reconnected["run_id"] == recovered["run_id"]
            verify(reconnected)
        page, _, target = browser.new_page("/")
        restored_dom = observe_page(reconnected, "native recovery does not repeat caught-up awards")
        close_page(browser, page, target)
    replacement.stop()
    return {
        "source": "retained V4 fixture; not the fresh playable run",
        "checkpoint": {"revision": before["revision"], "lifetime": "2999", "wire": "10001",
                       "trust": "2", "target": "3000", "predecessor": "2000", "autoClippers": "1000100"},
        "targets": targets, "messagesInOrder": messages, "get": caught, "sse": frame,
        "nativeDomRevision": dom["revision"], "laterTickRevision": later_tick["revision"],
        "sameKeyRetry": replay, "afterRetry": after_retry,
        "savedRevision": saved["revision"], "savedPredecessor": saved["pro"]["trust_target_predecessor"],
        "oldRunLastEventId": last_event_id, "recoveredGet": recovered, "reconnectedSse": reconnected,
        "recoveredDomRevision": restored_dom["revision"],
    }


def run_live_width_allocations(m1: Any, unlock: Any, binary: Path,
                               case: dict[str, Any]) -> dict[str, Any]:
    """Retained V4 live Views only: neither post-growth state is a reload claim."""
    browser, state = case["browser"], case["state"]
    nines = "9" * 16_384
    limit = "1" + "0" * 16_384
    next_two_trust = "1" + "0" * 16_383 + "1"
    result = {}
    for two_awards in (False, True):
        kind = "add_memory" if two_awards else "make_paperclip"
        seed_retained_checkpoint(case["database"], {
            "lifetime_clips": "2999", "unused_clips": "2999", "unsold_clips": "0",
            "clips_sold": "2999", "wire": "2001" if two_awards else "1", "trust": nines,
            "next_trust_target": "3000", "trust_target_predecessor": "2000", "processors": "1",
            "memory": nines if two_awards else "1", "creativity_speed": "1",
            "standard_ops": "0", "temporary_ops": "0", "auto_clipper_revealed": True,
            "auto_clippers": "200100" if two_awards else "0", "auto_clipper_cost": "5",
            "auto_clipper_rate": "0", "auto_clipper_production_accumulator": "0",
            "console_messages": ["", "", "", "", unlock.ANNOUNCEMENT],
        })
        backend = restart_backend(binary, case, f"live-width-{kind}")
        with closing(api.Client(case["port"])) as agent:
            if two_awards:
                before = unlock.wait_current(m1, agent,
                    lambda view: view["game"]["lifetime_clips"] == "5000", "two real Trust awards")
                assert before["game"]["trust"] == next_two_trust
                assert before["game"]["available_trust"] == "1"
                assert before["game"]["console_messages"][-2:] == [
                    trust_announcement(3000), trust_announcement(5000)]
                assert before["game"]["memory"] == nines
            else:
                before, _ = large_get(agent)
                assert before["game"]["trust"] == nines and before["game"]["lifetime_clips"] == "2999"
            expected = {**before["game"], **({
                "memory": limit, "standard_ops_capacity": limit + "000", "available_trust": "0",
                "console_messages": before["game"]["console_messages"][1:] +
                ["Memory added, max operations increased."],
            } if two_awards else {
                "lifetime_clips": "3000", "wire": "0", "trust": limit,
                "available_trust": "9" * 16_383 + "8", "next_trust_target": "5000",
                "console_messages": before["game"]["console_messages"][1:] + [trust_announcement(3000)],
            })}
            # Run the native action while the bootstrap GET is still held, so
            # both initial and updated DOM come from the real server stream.
            state.hold_next_get = True
            state.get_captured.clear()
            state.get_release.clear()
            try:
                page, _, target = browser.new_page("/")
                assert state.get_captured.wait(8)
                initial = unlock.wait_dom(m1, page, lambda value: resources_match(value, before["game"]),
                                          f"live-width native {kind} SSE baseline")
                if two_awards:
                    count = len(state.command_records)
                    page.call("Page.bringToFront")
                    page.evaluate("document.getElementById('add-memory').focus()")
                    page.press("Space")
                    record = m1.wait_commands(state, count + 1)[-1]
                    m1.exact_command(record, kind)
                    receipt = m1.wait_for(lambda: record.get("response_body"),
                        lambda value: isinstance(value, dict), "real native max Memory response")
                    assert receipt == record["response_body"]
                    assert record["forwarded"] == 1 and record["response_status"] == 200
                    assert receipt["status"] == "applied"
                else:
                    receipt = unlock.native_make(m1, page, state)["response_body"]
                updated = unlock.wait_dom(m1, page, lambda value: resources_match(value, expected) and
                                          int(value["revision"]) >= receipt["revision"],
                                          f"live-width native {kind} SSE update")
                assert initial["runId"] == updated["runId"] == before["run_id"]
                assert state.get_record is not None and not state.get_record["delivered"]
            finally:
                state.get_release.set()
            after, _ = large_get(agent)
            assert_resources(after["game"], expected)
            last_event_id = f"{initial['runId']}:{initial['revision']}"
            with closing(api.SseClient(case["port"], last_event_id)) as stream:
                reconnected = stream.read_event()
                assert reconnected is not None and reconnected["run_id"] == before["run_id"]
                assert reconnected["revision"] >= receipt["revision"]
                assert_resources(reconnected["game"], expected)
            close_page(browser, page, target)

            # Hold SSE before its headers to prove native GET bootstrap of the
            # same live width, independent of the active connection above.
            state.hold_first_stream = True
            state.first_stream_captured.clear()
            state.first_stream_release.clear()
            try:
                page, _, target = browser.new_page("/")
                assert state.first_stream_captured.wait(8)
                reopened = unlock.wait_dom(m1, page, lambda value: resources_match(value, expected),
                                           f"live-width native {kind} GET bootstrap")
                assert reopened["runId"] == before["run_id"]
            finally:
                state.first_stream_release.set()
            close_page(browser, page, target)
        result[kind] = {
            "runId": before["run_id"], "nativeInitialRevision": initial["revision"],
            "receiptRevision": receipt["revision"], "nativeSseRevision": updated["revision"],
            "getRevision": after["revision"], "reconnectLastEventId": last_event_id,
            "reconnectRevision": reconnected["revision"], "nativeGetRevision": reopened["revision"],
            "trustDigits": len(expected["trust"]), "memoryDigits": len(expected["memory"]),
            "capacityDigits": len(expected["standard_ops_capacity"]),
            "nextTarget": expected["next_trust_target"],
        }
        backend.stop()
    return result


def check_award_decoder_boundary(page: Any, fresh: dict[str, Any]) -> list[int]:
    # Exercise the production decoder inside Chrome without claiming a restart
    # through the separate snapshot Amount limit.
    digits = page.evaluate(f"""(async () => {{
      const {{assertCompleteGameView}} = await import('/static/stream.js');
      const view = {json.dumps(fresh)};
      let previous = 0n, target = 1000n;
      for (let index = 1; index < 78384; index++) {{
        [previous, target] = [target, previous + target];
      }}
      const targets = [target, previous + target].map(String);
      for (const value of targets) {{
        const message = `Trust target ${{value}} reached: +1 Trust; Processor/Memory capacity increased.`;
        view.game.console_messages[4] = message;
        if (assertCompleteGameView(view).game.console_messages[4] !== message) {{
          throw new Error('Trust award changed during View validation');
        }}
      }}
      return targets.map(value => value.length);
    }})()""")
    assert digits == [16_384, 16_385]
    return digits


def run(binary: Path, executable: str, version: str) -> dict[str, Any]:
    from browser_m2_c01 import load_m1_harness
    import browser_m2_c01 as unlock

    m1 = load_m1_harness()
    with m1.isolated_r2_browser(binary, executable, version, "m2-c01-award") as case:
        browser = case["browser"]
        page, context, target = browser.new_page("/")
        state = case["state"]
        agent: api.Client = case["client"]
        started = time.monotonic()
        trace = []

        def applied(kind: str, command_id: str) -> None:
            receipt = unlock.public(agent, kind, command_id)
            trace.append({"source": "agent", "type": kind, "arguments": {},
                          "commandId": command_id, "httpStatus": 200, "receipt": receipt})

        def native(record: dict[str, Any]) -> None:
            trace.append({"source": "native", "request": record["json"],
                          "httpStatus": record["response_status"], "receipt": record["response_body"]})

        fresh = unlock.current(agent)
        assert fresh["game"]["lifetime_clips"] == "0" and fresh["game"]["wire"] == "1000"
        decoder_award_digits = check_award_decoder_boundary(page, fresh)
        assert fresh["game"]["computing_hidden"] is True
        assert fresh["game"]["available_trust"] == "0"
        assert fresh["game"]["next_trust_target"] == "3000"
        assert fresh["game"]["standard_ops"] == fresh["game"]["temporary_ops"] == "0"
        assert fresh["game"]["standard_ops_capacity"] == "1000"
        locked_dom = unlock.wait_dom(m1, page, lambda value: value.get("viewState") == "ready" and
                                     value["computingHidden"], "fresh #43-A native lock")
        assert locked_dom["availableTrust"] == "0" and locked_dom["standardOpsCapacity"] == "1000"
        for button_id, kind in (("add-processor", "add_processor"), ("add-memory", "add_memory")):
            hidden_controls = page.evaluate(f"""(() => {{
              const button = document.getElementById('{button_id}');
              return {{hidden: !!button.closest('[hidden]'), disabled: button.disabled,
                      text: button.textContent, type: button.type}};
            }})()""")
            assert hidden_controls == {"hidden": True, "disabled": False, "text":
                                      "Add Processor" if kind == "add_processor" else "Add Memory",
                                      "type": "submit"}, hidden_controls

        # Reach 2,000 exactly through public production/sales, just as #42 did.
        # Price buys never grant Trust or Ops; only actual clip counts cross 1,000.
        trace.append(unlock.makes(agent, "award-initial-spool", 1000))
        for index in range(21):
            applied("lower_price", f"award-initial-price-{index}")
        funded = unlock.wait_current(m1, agent, lambda view: Decimal(view["game"]["funds"]) >= Decimal("26") and
                                     view["game"]["computing_hidden"] is True, "award real funded pre-unlock stock")
        trace.append({"observe": "sales funded wire", "view": funded})
        applied("buy_wire", "award-first-replacement-wire")
        trace.append(unlock.makes(agent, "award-second-spool", 999))
        locked = unlock.current(agent)
        assert locked["game"]["lifetime_clips"] == "1999"
        assert locked["game"]["computing_hidden"] is True and locked["game"]["wire"] == "1"
        trace.append({"observe": "locked at 1999", "view": locked})
        native_unlock = unlock.native_make(m1, page, state)
        native(native_unlock)
        two_thousand = unlock.wait_current(m1, agent, lambda view:
            view["game"]["lifetime_clips"] == "2000" and not view["game"]["computing_hidden"],
            "native production unlock before allocation")
        base = two_thousand["game"]
        assert (base["trust"], base["processors"], base["memory"], base["available_trust"]) == ("2", "1", "1", "0"), base
        assert base["next_trust_target"] == "3000" and base["temporary_ops"] == "0"
        unlock_revision = native_unlock["response_body"]["revision"]
        unlock_updates = two_thousand["revision"] - unlock_revision
        assert_view_ops(two_thousand, min(Decimal("1000"), Decimal(unlock_updates) / 10))
        unlocked_dom = unlock.wait_dom(m1, page, lambda value: value["trust"] == "2" and
                                       not value["computingHidden"] and value["availableTrust"] == "0",
                                       "actual native 2000 unlock before first Trust award")

        trace.append({"observe": "unlocked at 2000", "view": two_thousand})
        allocation_evidence = []

        def native_allocate(kind: str, button_id: str, key: str, label: str,
                            changes: dict[str, str], benefit: str) -> dict[str, Any]:
            before = unlock.current(agent)
            baseline = before["game"]
            for tab in (page, observer):
                ready = unlock.wait_dom(m1, tab, lambda value: resources_match(value, baseline) and
                                        int(value["revision"]) >= before["revision"],
                                        f"both allocation contexts ready before {kind}")
                assert ready["runId"] == before["run_id"]

            def before_allocation(revision: int) -> Decimal:
                return min(Decimal(baseline["standard_ops_capacity"]),
                           Decimal(baseline["standard_ops"]) +
                           Decimal(baseline["processors"]) * (revision - before["revision"]) / 10)

            def control(value: dict[str, Any]) -> dict[str, Any]:
                return next(button for button in value["controls"] if button["id"] == button_id)

            with closing(api.SseClient(case["port"])) as stream:
                initial = stream.read_event()
                assert initial is not None
                assert_resources(initial["game"], baseline)
                assert_view_ops(initial, before_allocation(initial["revision"]))
                state.command_release.clear()
                state.hold_commands = True
                try:
                    count = len(state.command_records)
                    page.call("Page.bringToFront")
                    page.evaluate(f"document.getElementById('{button_id}').focus()")
                    page.press(key)
                    record = m1.wait_commands(state, count + 1)[-1]
                    m1.exact_command(record, kind)
                    pending = unlock.wait_dom(m1, page, lambda value:
                        "pending" in value["status"].lower() and control(value)["ariaDisabled"] == "true",
                        f"visible held {kind} pending")
                    assert pending["focus"] == button_id and not control(pending)["disabled"]
                    assert resources_match(pending, baseline)
                    assert pending["status"] == f"{label} is pending. The page has not changed any resources."
                    assert page.evaluate(
                        f"document.getElementById('{button_id}').closest('form').getAttribute('aria-busy')"
                    ) == "true"
                    page.press(key, repeat_too=True)
                    m1.settle_dom(page)
                    assert len(state.command_records) == count + 1 and record["forwarded"] == 0
                    for tab in (page, observer):
                        held = m1.dom_state(tab)
                        assert resources_match(held, baseline)
                        assert control(held)["ariaDisabled"] == ("true" if tab is page else "false")
                        assert_dom_ops(held, before_allocation(int(held["revision"])))
                    held_get = unlock.current(agent)
                    assert_resources(held_get["game"], baseline)
                    assert_view_ops(held_get, before_allocation(held_get["revision"]))
                finally:
                    state.hold_commands = False
                    state.command_release.set()

                m1.wait_for(lambda: record, lambda value: value["forwarded"] == 1,
                            f"native released {kind} response")
                assert record["response_status"] == 200, record
                assert record["response_body"]["status"] == "applied"
                revision = record["response_body"]["revision"]
                frame = stream.next_revision(revision)
            expected = {
                **baseline, **changes, "available_trust": "0",
                "console_messages": baseline["console_messages"][1:] + [benefit],
            }
            assert frame["run_id"] == before["run_id"]
            def after_allocation(update_revision: int) -> Decimal:
                return min(Decimal(expected["standard_ops_capacity"]),
                           before_allocation(revision - 1) +
                           Decimal(expected["processors"]) * (update_revision - revision) / 10)

            assert_resources(frame["game"], expected)
            assert_view_ops(frame, after_allocation(frame["revision"]))
            after_get = unlock.current(agent)
            assert_resources(after_get["game"], expected)
            assert_view_ops(after_get, after_allocation(after_get["revision"]))
            dom_revisions = []
            for tab in (page, observer):
                applied = unlock.wait_dom(m1, tab, lambda value: resources_match(value, expected) and
                    int(value["revision"]) >= revision and control(value)["ariaDisabled"] == "false" and
                    (tab is observer or value["status"].startswith(f"Server applied {label} at revision {revision}.")),
                    f"real {kind} broadcast and benefit in both contexts")
                assert applied["runId"] == frame["run_id"]
                assert_dom_ops(applied, after_allocation(int(applied["revision"])))
                dom_revisions.append(applied["revision"])
            allocation_evidence.append({
                "type": kind, "awaitedWithoutMutation": True, "duplicateActivations": 0,
                "commandRevision": revision, "sseRevision": frame["revision"], "domRevisions": dom_revisions,
                "processors": expected["processors"], "memory": expected["memory"],
                "availableTrust": expected["available_trust"],
                "standardOpsCapacity": expected["standard_ops_capacity"], "benefit": benefit,
                "standardOpsAtSseRevision": frame["game"]["standard_ops"],
                "combinedOpsAtSseRevision": frame["game"]["combined_ops"],
                "onlineOpsVerifiedAgainstSerializedRevisions": True,
            })
            native(record)
            trace.append({"observe": kind, "view": after_get})
            return record

        def cross(target: int, successor: int, trust: str, processors: str, memory: str) -> dict[str, Any]:
            # Tickets change no game values; only serialized public production
            # can move Lifetime. Replenish each actually needed public spool.
            before = unlock.current(agent)
            remaining = target - int(before["game"]["lifetime_clips"])
            assert remaining >= 1, (target, before["game"])
            purchases = 0
            while int(before["game"]["wire"]) < remaining:
                funded = unlock.wait_current(m1, agent, lambda view:
                    Decimal(view["game"]["funds"]) >= Decimal(view["game"]["wire_quote"]),
                    f"real Funds cover spool {purchases + 1} before {target}")
                trace.append({"observe": "sales funded wire", "view": funded})
                applied("buy_wire", f"award-wire-{target}-{purchases}")
                purchases += 1
                before = unlock.current(agent)
            assert int(before["game"]["wire"]) >= remaining
            trace.append(unlock.makes(agent, f"award-before-{target}", remaining - 1))
            prior = unlock.current(agent)
            assert prior["game"]["lifetime_clips"] == str(target - 1)
            assert prior["game"]["next_trust_target"] == str(target)
            assert all(f"Trust target {target} reached" not in message
                       for message in prior["game"]["console_messages"])
            stream = api.SseClient(case["port"])
            assert stream.read_event() is not None
            record = unlock.native_make(m1, page, state)
            revision = record["response_body"]["revision"]
            frame = stream.next_revision(revision)
            game = frame["game"]
            message = trust_announcement(target)
            assert game["lifetime_clips"] == str(target)
            assert (game["trust"], game["available_trust"]) == (trust, "1")
            assert (game["processors"], game["memory"]) == (processors, memory)
            assert game["next_trust_target"] == str(successor)
            assert game["console_messages"].count(message) == 1
            assert game["temporary_ops"] == "0"
            assert Decimal(game["standard_ops"]) >= Decimal(prior["game"]["standard_ops"])
            assert_ops(game["standard_ops"], game["temporary_ops"], game["combined_ops"],
                       game["standard_ops_capacity"])
            dom = unlock.wait_dom(m1, page, lambda value: value["trust"] == trust and
                                  value["nextTrustTarget"] == str(successor) and
                                  message in value["consoleMessages"],
                                  f"native {target} Trust announcement")
            for field, name in (("lifetime_clips", "lifetime"), ("trust", "trust"),
                                ("available_trust", "availableTrust"), ("next_trust_target", "nextTrustTarget"),
                                ("processors", "processors"), ("memory", "memory"),
                                ("temporary_ops", "temporaryOps"),
                                ("standard_ops_capacity", "standardOpsCapacity")):
                assert dom[name] == game[field], (target, field, name)
            award_get = unlock.current(agent)
            assert award_get["game"]["console_messages"].count(message) == 1
            assert_resources(award_get["game"], game)
            assert dom["consoleMessages"] == game["console_messages"]
            assert dom["runId"] == frame["run_id"] == award_get["run_id"]
            native(record)
            trace.append({"observe": "trust award", "target": target, "get": award_get,
                          "sse": frame, "domRevision": dom["revision"]})
            stream.close()
            return {"request": record["json"], "response": record["response_body"],
                    "message": message, "sse": frame, "dom": dom, "target": target}

        first = cross(3000, 5000, "3", "1", "1")
        observer, observer_context, observer_target = browser.new_page("/")
        assert context != observer_context, "independent anonymous allocation contexts"
        p_record = native_allocate(
            "add_processor", "add-processor", "Enter", "Add Processor", {"processors": "2"},
            "Processor added: standard Ops rate +10/s; Creativity speed recomputed.",
        )
        after_p = unlock.wait_current(m1, agent, lambda view:
            view["game"]["processors"] == "2" and view["game"]["memory"] == "1",
            "native actual Processor purchase")
        assert (after_p["game"]["trust"], after_p["game"]["available_trust"],
                after_p["game"]["next_trust_target"]) == ("3", "0", "5000")
        assert after_p["game"]["standard_ops_capacity"] == "1000"
        page_p = unlock.wait_dom(m1, page, lambda value: value["processors"] == "2" and
                                 value["availableTrust"] == "0", "native P=2/available=0 display")
        assert page_p["memory"] == "1" and page_p["temporaryOps"] == "0"
        assert page_p["standardOps"] == page_p["combinedOps"]

        # A successful Processor allocation is replayed even now that capacity is
        # full. A conflicting type may never turn this cached success into Memory.
        same_status, same_raw = agent.post(p_record["raw"])
        same = api.checked_json(same_raw)
        assert same_status == 200 and same == p_record["response_body"], (same_status, same)
        conflict_payload = dict(p_record["json"])
        conflict_payload["type"] = "add_memory"
        conflict_status, conflict_raw = agent.post(json.dumps(conflict_payload, separators=(",", ":")).encode())
        conflict = api.checked_json(conflict_raw)
        assert conflict_status == 409 and conflict == {"status": "conflict"}, (conflict_status, conflict)
        still_allocated = unlock.current(agent)
        assert (still_allocated["game"]["processors"], still_allocated["game"]["memory"]) == ("2", "1")
        full_status, full_raw = agent.post(json.dumps({
            "command_id": "award-capacity-rejection", "type": "add_processor", "arguments": {},
        }, separators=(",", ":")).encode())
        full = api.checked_json(full_raw)
        assert full_status == 422 and full["reason"] == "trust_capacity_full", full
        for request, status, receipt in (
            (p_record["json"], same_status, same),
            (conflict_payload, conflict_status, conflict),
            ({"command_id": "award-capacity-rejection", "type": "add_processor", "arguments": {}},
             full_status, full),
        ):
            trace.append({"source": "agent", "request": request, "httpStatus": status, "receipt": receipt})

        second = cross(5000, 8000, "4", "2", "1")
        crossing_sse = second["sse"]
        expected_announcement = second["message"]
        dom_crossing = second["dom"]
        m_record = native_allocate(
            "add_memory", "add-memory", "Space", "Add Memory", {"memory": "2", "standard_ops_capacity": "2000"},
            "Memory added, max operations increased.",
        )
        after_m = unlock.wait_current(m1, agent, lambda view: view["game"]["memory"] == "2",
                                     "native actual Memory purchase")
        assert (after_m["game"]["trust"], after_m["game"]["processors"],
                after_m["game"]["memory"], after_m["game"]["available_trust"]) == ("4", "2", "2", "0")
        assert (after_m["game"]["temporary_ops"], after_m["game"]["standard_ops_capacity"]) == ("0", "2000")
        assert after_m["game"]["standard_ops"] == after_m["game"]["combined_ops"]
        crossing_game = after_m["game"]
        page_m = unlock.wait_dom(m1, page, lambda value: value["memory"] == "2" and
                                 value["standardOpsCapacity"] == "2000" and value["availableTrust"] == "0",
                                 "native M=2/capacity 2000 display")
        assert page_m["standardOps"] == page_m["combinedOps"] and page_m["temporaryOps"] == "0"
        assert page_m["focus"] == "add-memory"

        # Obtain an actual old-run SSE event ID after both allocations.
        with closing(api.SseClient(case["port"])) as stream:
            old_frame = stream.read_event()
            assert old_frame is not None and old_frame["run_id"] == after_m["run_id"]
            assert old_frame["revision"] >= after_m["revision"]
            assert_resources(old_frame["game"], crossing_game)
            assert_view_ops(old_frame, min(Decimal("2000"), Decimal(crossing_game["standard_ops"]) +
                                          Decimal(old_frame["revision"] - after_m["revision"]) / 5))
        # Real graceful-stop commit, no offline progress, and actual process restart.
        agent.close()
        old_backend = case["backendOwner"]
        old_backend.stop()
        saved = stored.read_snapshot(case["database"], availability_values={
            "computing_hidden": False, "projects_hidden": False,
        })
        pro = saved["pro"]
        assert (pro["trust"], pro["processors"], pro["memory"]) == ("4", "2", "2")
        assert (pro["next_trust_target"], pro["trust_target_predecessor"]) == ("8000", "5000")
        assert pro["creativity_speed"] == "1.645271921560140793", pro["creativity_speed"]
        assert pro["temporary_ops"] == "0"
        assert Decimal(pro["standard_ops"]) == min(
            Decimal("2000"), Decimal(crossing_game["standard_ops"]) +
            Decimal(saved["clock"]["update_count"] - after_m["clock"]["update_count"]) / 5)
        assert pro["lifetime_clips"] == "5000"
        assert pro["console_messages"].count(expected_announcement) == 1
        replacement = restart_backend(binary, case, "award-restart")
        agent = api.Client(case["port"])
        recovered = unlock.current(agent)
        assert recovered["run_id"] != crossing_sse["run_id"]
        for field in ("lifetime_clips", "trust", "available_trust", "next_trust_target",
                      "processors", "memory", "temporary_ops", "standard_ops_capacity"):
            assert recovered["game"][field] == crossing_game[field], field
        assert recovered["game"]["console_messages"] == crossing_game["console_messages"]

        def restored_ops(update: int) -> Decimal:
            return min(Decimal("2000"), Decimal(pro["standard_ops"]) +
                       Decimal(update - saved["clock"]["update_count"]) / 5)

        assert_view_ops(recovered, restored_ops(recovered["clock"]["update_count"]))
        last_event_id = f"{old_frame['run_id']}:{old_frame['revision']}"
        with closing(api.SseClient(case["port"], last_event_id)) as stream:
            reconnected = stream.read_event()
            assert reconnected is not None and reconnected["run_id"] == recovered["run_id"]
            assert reconnected["revision"] >= recovered["revision"] >= saved["revision"]
            assert_resources(reconnected["game"], recovered["game"])
            assert_view_ops(reconnected, restored_ops(reconnected["clock"]["update_count"]))
        trace.append({"observe": "restart and old-run reconnect", "savedRevision": saved["revision"],
                      "oldRunLastEventId": last_event_id, "get": recovered, "sse": reconnected})
        page.call("Page.reload", {"ignoreCache": True,
                                  "scriptToEvaluateOnLoad": "window.c01Reloaded = true;"})

        def refreshed_dom() -> dict[str, Any]:
            # The old document can be destroyed before the new DOM is ready.
            if not page.evaluate("window.c01Reloaded === true && document.readyState !== 'loading'"):
                return {}
            return m1.dom_state(page)

        recovered_dom = m1.wait_for(refreshed_dom, lambda value: value.get("runId") == recovered["run_id"] and
                                    value["trust"] == "4" and value["nextTrustTarget"] == "8000",
                                    "native refreshed recovered Trust/allocation", timeout=15)
        assert resources_match(recovered_dom, recovered["game"])
        assert recovered_dom["consoleMessages"].count(expected_announcement) == 1
        assert recovered_dom["standardOpsCapacity"] == "2000"
        restored_offset = recovered["revision"] - recovered["clock"]["update_count"]
        assert_dom_ops(recovered_dom, restored_ops(int(recovered_dom["revision"]) - restored_offset))
        observer_recovered = unlock.wait_dom(m1, observer, lambda value:
            value.get("runId") == recovered["run_id"] and resources_match(value, recovered["game"]),
            "unrefreshed second context adopts new run", timeout=15)
        assert_dom_ops(observer_recovered,
                       restored_ops(int(observer_recovered["revision"]) - restored_offset))
        trace.append({"observe": "refresh and two-page convergence", "runId": recovered["run_id"],
                      "refreshedDomRevision": recovered_dom["revision"],
                      "unrefreshedDomRevision": observer_recovered["revision"]})
        applied("raise_price", "award-post-recovery-continuation")
        continued = unlock.current(agent)
        assert continued["game"]["price_per_clip"] == "0.05"
        assert continued["game"]["console_messages"].count(expected_announcement) == 1
        assert continued["game"]["trust"] == "4" and continued["game"]["next_trust_target"] == "8000"
        assert_resources(continued["game"], recovered["game"])
        assert_view_ops(continued, restored_ops(continued["clock"]["update_count"]))
        close_page(browser, observer, observer_target)
        agent.close()
        replacement.stop()
        final_saved = stored.read_snapshot(case["database"], availability_values={
            "computing_hidden": False, "projects_hidden": False,
        })
        assert final_saved["pro"]["creativity_speed"] == pro["creativity_speed"]
        assert final_saved["pro"]["temporary_ops"] == "0"
        assert Decimal(final_saved["pro"]["standard_ops"]) == restored_ops(final_saved["clock"]["update_count"])
        assert final_saved["pro"]["console_messages"].count(expected_announcement) == 1
        close_page(browser, page, target)

        playable = {
            "source": "fresh real backend; no fixture, debug endpoint or state injection",
            "initialAuthoritativeView": fresh, "finalAuthoritativeView": continued,
            "finalSavedContinuation": {
                "revision": final_saved["revision"], "clock": final_saved["clock"],
                "trustTargetPredecessor": final_saved["pro"]["trust_target_predecessor"],
                "creativitySpeed": final_saved["pro"]["creativity_speed"],
                "standardOps": final_saved["pro"]["standard_ops"],
            },
            "operationTrace": trace,
        }

        # A real 1000*F_n cursor. Four 4183-digit View amounts exceed the old
        # 16 KiB GET limit well below the per-Amount decoder boundary.
        target_index = 20_000
        predecessor, large_target = 0, 1_000
        for _ in range(target_index - 1):
            predecessor, large_target = large_target, predecessor + large_target
        assert len(str(large_target)) == 4183
        # Shared schema assertions sum the sales ledgers using Decimal.
        with localcontext() as exact_ledgers:
            exact_ledgers.prec = len(str(large_target)) + 18
            large = run_large_award(m1, unlock, binary, case, target_index, predecessor, large_target)
        retained_catch_up = run_retained_catch_up(m1, unlock, binary, case)
        live_width_allocations = run_live_width_allocations(m1, unlock, binary, case)
        result = {
            "status": "pass", "publicStateInjection": False,
            "freshLocked": {"native": locked_dom["computingHidden"], "capacity": "1000"},
            "unlockReceipt": native_unlock["response_body"],
            "allocations": [
                {"type": p_record["json"]["type"], "request": p_record["json"], "response": p_record["response_body"],
                 "processors": "2", "memory": "1", "availableTrust": "0"},
                {"type": m_record["json"]["type"], "request": m_record["json"], "response": m_record["response_body"],
                 "processors": "2", "memory": "2", "availableTrust": "0", "standardOpsCapacity": "2000"},
            ],
            "allocationPending": allocation_evidence, "largeAward": large,
            "sameProcessReplay": True, "conflictingRetryRejected": True, "capacityRejection": full,
            "trustCrossing": {"lifetime": "5000", "trust": "4", "next": "8000",
                               "announcement": expected_announcement, "sseRevision": crossing_sse["revision"],
                               "domRevision": dom_crossing["revision"], "duplicateAnnouncements": 0},
            "restart": {"v4": saved["snapshot_version"], "savedSpeed": pro["creativity_speed"],
                        "restoredSpeed": final_saved["pro"]["creativity_speed"], "trust": "4",
                        "next": "8000", "predecessor": "5000", "offlineOps": "0", "secondAward": False},
            "durationSeconds": round(time.monotonic() - started, 3),
        }
    assert (case["chromeExit"], case["backendExit"]) == (0, 0)
    evidence = {
        "status": "pass", "ciCheckoutSha": os.environ.get("GITHUB_SHA"), "browser": version,
        "scope": "ENG-TRUST-OPS-CREATIVITY — C01 allocation and Operations slice only",
        "playedTargets": [first["target"], second["target"]],
        "decoderAwardTargetDigits": decoder_award_digits,
        "allocationPending": allocation_evidence, "largeAward": large,
        "playable": playable, "retainedCatchUp": retained_catch_up,
        "liveWidthAllocations": live_width_allocations,
        "chromeExit": case["chromeExit"], "backendExit": case["backendExit"],
    }
    print("NATIVE_M2_C01_AWARD_EVIDENCE=" + json.dumps(evidence, separators=(",", ":")), flush=True)
    return {**result, "browser": version, "realBackend": True,
            "chromeExit": case["chromeExit"], "backendExit": case["backendExit"]}
