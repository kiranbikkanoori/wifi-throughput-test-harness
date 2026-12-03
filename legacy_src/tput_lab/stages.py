"""TX/RX stage plans and runner (backend supplies handlers)."""

from __future__ import annotations

from typing import Mapping

from tput_lab import console
from tput_lab.types import RunContext, StageHandler, StageId, StageResult, TputType


def stage_plan(tput_type: TputType, *, use_sniffer: bool, use_peer_wifi: bool) -> list[StageId]:
    """Ordered stages for one AP throughput type."""
    plan: list[StageId] = [
        "artifacts",
        "environment",
        "commander",
        "flash_app",
        "flash_nwp",
    ]
    if use_sniffer:
        plan.append("sniffer")
    plan.append("dut_reach")
    if use_peer_wifi:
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
    )
    console.plain(f"=== Dry run AP {ctx.label} ===")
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
