"""TX/RX stage plans and runner (backend supplies handlers)."""

from __future__ import annotations

from typing import Mapping

from src import console
from src.types import RunContext, StageHandler, StageId, StageResult, TputType, WifiMode


def stage_plan(
    tput_type: TputType,
    *,
    use_sniffer: bool,
    use_peer_wifi: bool,
    wifi_mode: WifiMode = "ap",
) -> list[StageId]:
    """Ordered stages for one throughput type (AP or STA)."""
    plan: list[StageId] = [
        "artifacts",
        "environment",
        "commander",
        "flash_app",
        "flash_nwp",
    ]
    if use_sniffer:
        plan.append("sniffer")
    # AP live arms TX server before RTT; dry plan keeps peer_wifi before iperf.
    # STA: no peer_wifi; TX server / RX client after dut_reach (dry timing).
    plan.append("dut_reach")
    if wifi_mode == "ap" and use_peer_wifi:
        plan.append("peer_wifi")
    if tput_type.endswith("_tx"):
        plan.append("iperf_server")
    else:
        plan.append("iperf_client")
    plan.extend(["tput_result", "package"])
    return plan


def run_stage_plan(
    ctx: RunContext,
    handlers: Mapping[str, StageHandler],
) -> list[StageResult]:
    """
    Execute the plan for ctx.tput_type. Stop this type on first hard fail
    (skipped stages do not abort).
    """
    plan = stage_plan(
        ctx.tput_type,
        use_sniffer=ctx.use_sniffer,
        use_peer_wifi=ctx.use_peer_wifi,
        wifi_mode=ctx.wifi_mode,
    )
    console.plain(f"=== Dry run {ctx.mode_label} {ctx.label} ===")
    console.detail(f"Stage plan: {' → '.join(plan)}")

    for stage_id in plan:
        handler = handlers.get(stage_id)
        if handler is None:
            res = StageResult(
                stage=stage_id,
                ok=False,
                message=f"No handler for stage {stage_id}",
            )
            console.stage_fail(res.message)
            ctx.results.append(res)
            ctx.abort = True
            break

        res = handler(ctx)
        ctx.results.append(res)
        if res.skipped:
            console.stage_skip(res.message or stage_id)
            continue
        if not res.ok:
            console.stage_fail(res.message or f"{stage_id} failed")
            if res.detail:
                console.plain(res.detail[-2000:])
            ctx.abort = True
            break
        console.stage_ok(res.message or stage_id)

    return ctx.results
