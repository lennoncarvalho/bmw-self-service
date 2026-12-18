"""Speaker test for the bounded synthetic audio controller."""

import json
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.protocol.contracts import OperationCancelled, ProtocolFailure
from app.resources import verified_asset_bytes
from app.service_functions import (
    ServiceAction,
    ServiceCard,
    ServiceContext,
    ServiceResult,
    rejected_before_execution,
)

_ASSET = "coding_data/service_speaker.json"


@lru_cache(maxsize=2)
def speaker_profiles(root: Path | None = None) -> dict[str, Any]:
    """Read the reviewed, synthetic-only audio definitions."""
    data = json.loads(verified_asset_bytes(_ASSET, 32768, root))
    try:
        if data["schema"] != 1 or not isinstance(data["variants"], dict):
            raise ValueError("Invalid speaker definitions")
        for profile in data["variants"].values():
            systems = profile["systems"]
            if (
                profile["synthetic_only"] is not True
                or len(bytes.fromhex(profile["sha256"])) != 32
                or not 0 < profile["seconds"] <= 3
                or profile["read"]["size"] != 4
                or not systems
                or any(
                    len(bytes.fromhex(raw)) != 1 or not s["outputs"] for raw, s in systems.items()
                )
            ):
                raise ValueError("Invalid speaker test definition")
        return dict(data["variants"])
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError("Incomplete speaker definitions") from exc


def _configured_system(context: ServiceContext, name: str, profile: dict) -> str:
    read = profile["read"]
    fields, payload = context.read_fields(
        name,
        profile["address"],
        read["job"],
        read["args"],
        bytes.fromhex(read["request"]),
        read["size"] - 3,
    )
    known = profile["systems"].get(payload.hex())
    return payload.hex() if known and fields.get(read["field"]) == known["decoded"] else ""


def discover(context: ServiceContext) -> list[ServiceCard]:
    """Offer a tone only for an identified virtual controller with a modeled output set."""
    if not context.synthetic_outputs:
        return []
    cards = []
    for name, profile in speaker_profiles().items():
        target = context.target(name, profile["sha256"])
        if target is None or target["address"] != profile["address"]:
            continue
        if name in getattr(context.connection, "uncertain_speaker_targets", ()):
            context.listing.notices.append("Reconnect before another simulated speaker test.")
            continue
        try:
            configuration = _configured_system(context, name, profile)
        except (OSError, ProtocolFailure, ValueError):
            configuration = ""
        if not configuration:
            context.listing.notices.append(
                f"{name} did not report a supported virtual audio system."
            )
            continue
        system = profile["systems"][configuration]
        cards.append(
            ServiceCard(
                f"speaker/{name}/{configuration}",
                "Speaker test tone",
                "Audio and display",
                name,
                f"Simulate a {profile['frequency']:g} Hz tone for up to {profile['seconds']:g} seconds. "
                "The virtual audio controller has its own stop timer.",
                (ServiceAction("play", "Play tone", temporary=True, end_label="Stop tone"),),
                (
                    f"Audio configuration: {system['label']}.",
                    "Fitted virtual outputs: " + ", ".join(system["outputs"]) + ".",
                ),
            )
        )
    return cards


def _phase(context: ServiceContext, name: str, profile: dict, phase: str) -> tuple[str, str]:
    job = profile[phase]
    request = bytes.fromhex(job["request"])
    if not context.connection.alive_ok:
        return "Unavailable", f"Connection lost before requesting tone {phase}."
    try:
        context.ctx.remaining()
    except (TimeoutError, OperationCancelled):
        return "Unavailable", f"Tone {phase} was blocked by the operation deadline."
    try:
        run = context.run_job(name, profile["address"], job["job"], job["args"], request)
    except (OSError, OperationCancelled, ProtocolFailure):
        return "Uncertain", f"The audio controller did not confirm tone {phase}."
    reply = run.reply(request)
    if run.exchanges == [(request, reply)] and rejected_before_execution(request, reply):
        return "Rejected", f"The audio controller rejected tone {phase} (NRC 0x{reply[2]:02X})."
    if (
        run.ok
        and run.result
        and len(run.result.sets) == 1
        and run.exchanges == [(request, bytes.fromhex(job["reply"]))]
    ):
        return "Confirmed", f"The audio controller confirmed tone {phase}."
    state = "Uncertain" if run.sent(request) else "Unavailable"
    return state, f"The audio controller did not confirm tone {phase}."


def execute(context: ServiceContext, card: ServiceCard, action: ServiceAction) -> ServiceResult:
    """Verify virtual fitment, start at most once and settle the stop response."""
    if not context.synthetic_outputs or context.connection.read_only or action.key != "play":
        return ServiceResult("Blocked", ("Speaker control is available only in writable DEMO.",))
    _, name, configuration = card.key.split("/")
    profile = speaker_profiles()[name]
    if name in getattr(context.connection, "uncertain_speaker_targets", ()):
        return ServiceResult("Blocked", ("Reconnect before another simulated speaker test.",))
    try:
        if _configured_system(context, name, profile) != configuration:
            return ServiceResult("Blocked", ("The virtual audio configuration changed.",))
        if context.ctx.remaining() < profile["seconds"] + 5:
            return ServiceResult(
                "Unavailable", ("Insufficient time for the speaker test and stop.",)
            )
    except (OSError, OperationCancelled, ProtocolFailure, ValueError):
        return ServiceResult(
            "Unavailable", ("The virtual audio configuration could not be verified.",)
        )
    if context.stop_requested.is_set():
        return ServiceResult("Ended", ("The test ended before activation.",))

    until = time.monotonic() + profile["seconds"]
    start, line = _phase(context, name, profile, "start")
    if start in ("Rejected", "Unavailable"):
        return ServiceResult(start, (line,))
    context.progress(line)
    if start == "Confirmed":
        while (remaining := until - time.monotonic()) > 0 and context.connection.alive_ok:
            if context.ctx.cancelled.is_set() or context.stop_requested.wait(min(0.1, remaining)):
                break
    # The simulator's watchdog is independent of this wait. Always verify the
    # separate stop response when the connection still permits it.
    stop, release = _phase(context, name, profile, "stop")
    lines = (line, release)
    if stop != "Confirmed":
        targets = set(getattr(context.connection, "uncertain_speaker_targets", ()))
        context.connection.uncertain_speaker_targets = targets | {name}
        return ServiceResult(
            "Uncertain",
            (
                *lines,
                "The virtual audio controller has a local stop timer. Reconnect to test again.",
            ),
        )
    state = "Uncertain" if start != "Confirmed" else "Completed"
    if state == "Completed" and context.stop_requested.is_set():
        state = "Ended"
    return ServiceResult(state, (*lines, "The routine does not report playback state."))
