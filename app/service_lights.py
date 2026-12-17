"""Bounded lamp tests on assigned outputs of the identified lighting ECU."""

import hashlib
import json
import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.protocol.contracts import OperationCancelled, ProtocolFailure, WriteConditionsBlocked
from app.resources import resource_path
from app.service_functions import (
    STAGE_CONFIRMATION_SECONDS,
    ServiceAction,
    ServiceCard,
    ServiceContext,
    ServiceResult,
    rejected_before_execution,
)
from app.vehicle_metadata import describe_model

_ASSET = "coding_data/service_lights.json"
_WALK_ORDER = (
    "standing",
    "low",
    "drl",
    "front-fog",
    "rear-fog",
    "high",
    "hazards",
    "left-turn",
    "right-turn",
    "brake",
    "reverse",
)
_WALK_PREFIX = "walk:"
_KEEP_PARKED = "The transmission is in Park or neutral and the parking brake is applied."


@lru_cache(maxsize=2)
def light_profiles(root: Path | None = None) -> dict[str, Any]:
    """Load the reviewed lighting profiles; a build root precedes manifest publication."""
    path = root / _ASSET if root is not None else resource_path(_ASSET)
    with path.open("rb") as stream:
        raw = stream.read(262145)
    if len(raw) > 262144:
        raise ValueError("Lighting definitions exceed their size limit")
    try:
        if root is None:
            manifest = json.loads(resource_path("runtime-assets.json").read_bytes())
            record = manifest["files"][_ASSET]
            if record["bytes"] != len(raw) or record["sha256"] != hashlib.sha256(raw).hexdigest():
                raise ValueError("Lighting definitions do not match the runtime manifest")
        data = json.loads(raw)
        if data["schema"] != 1 or not isinstance(data["variants"], dict):
            raise ValueError("Invalid lighting definitions")
        for spec in data["variants"].values():
            if (
                len(bytes.fromhex(spec["sha256"])) != 32
                or type(spec["address"]) is not int
                or not 0 <= spec["address"] <= 0xFFFF
                or not isinstance(spec["jobs"], dict)
                or not isinstance(spec["output_positions"], dict)
                or not spec["functions"]
            ):
                raise ValueError("Invalid lighting controller definition")
            for f in spec["functions"].values():
                if f["kind"] not in ("digital", "timed lamp") or not 0 < f["seconds"] <= 10:
                    raise ValueError("Invalid lamp test or duration")
                if f["kind"] == "timed lamp" and (
                    not f["outputs"]
                    or not all(channel in spec["output_positions"] for channel in f["outputs"])
                    or not isinstance(f["conflict_fields"], list)
                    or f["field"] in f["conflict_fields"]
                ):
                    raise ValueError("Invalid timed lamp state definition")
        return dict(data["variants"])
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Incomplete lighting definitions") from exc


class _PhaseFailure(Exception):
    def __init__(self, state: str, message: str) -> None:
        super().__init__(message)
        self.state = state


def _quarantined(context: ServiceContext, name: str) -> bool:
    return name in getattr(context.connection, "uncertain_light_targets", ())


class _Lighting:
    """Execute the approved phases for one ECU on its held transport."""

    def __init__(self, context: ServiceContext, name: str, spec: dict) -> None:
        self.context, self.name, self.spec = context, name, spec

    def read(self, key: str) -> dict:
        """Read an entire defined native status bank, rejecting absent or malformed data."""
        job = self.spec["jobs"][key]
        try:
            sizes = job.get("sizes", ())
            size = tuple(value - 3 for value in sizes) if sizes else job["size"] - 3
            fields, payload = self.context.read_fields(
                self.name,
                self.spec["address"],
                job["job"],
                job["args"],
                bytes.fromhex(job["request"]),
                size,
            )
        except (OSError, OperationCancelled, ValueError, ProtocolFailure) as exc:
            raise _PhaseFailure("Unavailable", f"{self.name} lighting status unavailable.") from exc
        if key == "lighting:outputs":
            # Some native programs expose an abbreviated result bank. Only a
            # received octet and its matching native field can establish fitment.
            checked = {}
            for channel, position in self.spec["output_positions"].items():
                field = "STAT_AUSGANG_" + channel + "_EIN"
                if 0 <= position < len(payload) and fields.get(field) == payload[position]:
                    checked[field] = payload[position]
            return checked
        return fields

    def control(self, key: str, sid: int) -> None:
        """Send exactly one approved phase and validate its native and final ECU response."""
        job = self.spec["jobs"][key]
        request = bytes.fromhex(job["request"])
        if request[0] != sid or not self.context.connection.alive_ok:
            raise _PhaseFailure("Unavailable", "Lighting phase unavailable before transmission.")
        try:
            run = self.context.run_job(
                self.name, self.spec["address"], job["job"], job["args"], request
            )
        except (OSError, ProtocolFailure, OperationCancelled) as exc:
            raise _PhaseFailure("Uncertain", f"{self.name} did not confirm {job['job']}.") from exc
        reply = run.reply(request)
        if run.exchanges == [(request, reply)] and rejected_before_execution(request, reply):
            raise _PhaseFailure(
                "Rejected", f"{self.name} rejected {job['job']} (NRC 0x{reply[2]:02X})."
            )
        accepted = (
            len(reply) == job["size"] and reply.startswith(bytes.fromhex(job["prefix"]))
            if sid == 0x10
            else reply == bytes.fromhex(job["reply"])
        )
        if not (
            accepted
            and run.ok
            and run.result
            and len(run.result.sets) == 1
            and run.exchanges == [(request, reply)]
        ):
            uncertain = (
                run.sent(request)
                or not self.context.connection.alive_ok
                or isinstance(run.error, (OSError, ProtocolFailure, OperationCancelled))
            )
            raise _PhaseFailure(
                "Uncertain" if uncertain else "Unavailable",
                f"{self.name} did not confirm {job['job']}.",
            )

    def wait_until(self, deadline: float, *, can_end: bool) -> None:
        """Wait for the next reading or for an early end, inside the common operation deadline."""
        while (left := deadline - time.monotonic()) > 0:
            if not self.context.connection.alive_ok or self.context.ctx.remaining() < 1:
                raise _PhaseFailure("Uncertain", "Connection or release time unavailable.")
            interval = min(left, 0.1)
            if can_end:
                if self.context.stop_requested.wait(interval):
                    return
            else:
                time.sleep(interval)

    def active_outputs(self, key: str, expected: int, earliest: float) -> dict[str, int]:
        """Verify the running function and its assigned ECU channels, including blink phases."""
        function = self.spec["functions"][key]
        if function["kind"] == "timed lamp" and not _function_states_match(
            function, self.read("lighting:functions"), tested=1
        ):
            raise _PhaseFailure(
                "Uncertain", "ECU did not confirm the requested lamp function alone."
            )
        seen_on: set[str] = set()
        while True:
            current = _channels(key, function, self.read("lighting:outputs"))
            if not current:
                raise _PhaseFailure("Uncertain", "ECU lamp assignments became unavailable.")
            if not function.get("flashing", False):
                if any(value != expected for value in current.values()):
                    raise _PhaseFailure(
                        "Uncertain",
                        "ECU did not report the requested output state. "
                        f"Reported outputs: {_reported(current)}.",
                    )
                return current
            seen_on.update(channel for channel, value in current.items() if value)
            if seen_on == set(current):
                return current
            if self.context.stop_requested.is_set():
                raise _PhaseFailure(
                    "Ended", "The test ended before the ECU reported every assigned indicator on."
                )
            if time.monotonic() >= earliest:
                raise _PhaseFailure(
                    "Unverified",
                    "The ECU did not report every assigned indicator on before the test ended.",
                )
            self.wait_until(min(earliest, time.monotonic() + 0.2), can_end=True)

    def end_timed(
        self,
        key: str,
        confirmed: bool,
        earliest: float,
        latest: float,
        *,
        stop_early: bool,
        report: Callable[[str], None],
    ) -> None:
        """Stop only our active timer, or observe its ECU-side expiry and verify idle."""
        function = self.spec["functions"][key]
        field = function["field"]
        if confirmed and stop_early and time.monotonic() < earliest:
            statuses = self.read("lighting:functions")
            if _function_states_match(function, statuses, tested=1) and time.monotonic() < earliest:
                try:
                    self.control(f"{key}:end", 0x2E)
                except _PhaseFailure as exc:
                    if exc.state != "Rejected":
                        raise
                    report(f"Early release rejected. {exc} Checking ECU timer expiry.")
                    self.wait_until(latest, can_end=False)
            elif statuses.get(field) != 0:
                self.wait_until(latest, can_end=False)
        else:
            # An unconfirmed activation can still have applied. After its latest
            # ECU expiry, an active function could belong to another control.
            self.wait_until(latest, can_end=False)
        if not _function_states_match(function, self.read("lighting:functions"), tested=0):
            raise _PhaseFailure(
                "Uncertain", "ECU lamp function states differ from the initial inactive readings."
            )


def _channels(key: str, f: dict, values: dict) -> dict[str, int]:
    channels = (key,) if f["kind"] == "digital" else f["outputs"]
    states = {}
    for name in channels:
        value = values.get("STAT_AUSGANG_" + name + "_EIN")
        if value not in (0, 1):
            return {}
        states[name] = int(value)
    return states


def _reported(states: dict[str, int]) -> str:
    return ", ".join(f"{name} {'on' if value else 'off'}" for name, value in states.items())


def _function_states_match(f: dict, functions: dict, *, tested: int) -> bool:
    # A shared output can read off during the dark phase of a different signal.
    return functions.get(f["field"]) == tested and all(
        functions.get(field) == 0 for field in f["conflict_fields"]
    )


def _applicable(context: ServiceContext, function: dict) -> bool:
    if not function.get("bmw_passenger"):
        return True
    try:
        order = context.order
        return bool(describe_model(order.get("type_code", ""), order.get("model_range", "")))
    except (OSError, ValueError):
        return False


def _walk_card(name: str, functions: dict, available: set[str]) -> ServiceCard | None:
    stages = tuple(key for key in _WALK_ORDER if key in available)
    if len(stages) < 2:
        return None
    budget = 30.0 + sum(functions[key]["seconds"] + 5 for key in stages)
    if "reverse" in stages:
        budget += STAGE_CONFIRMATION_SECONDS
    full = ServiceAction(
        "all",
        "Full walk-around",
        temporary=True,
        end_label="End inspection",
        # Standard discovery/queue budget plus each ECU timer and stage readback.
        operation_seconds=budget,
    )
    actions = (full,) + tuple(
        ServiceAction(
            key,
            functions[key]["label"],
            requirements=(_KEEP_PARKED,) if key == "reverse" else (),
            temporary=True,
            end_label="End inspection",
        )
        for key in stages
    )
    return ServiceCard(
        f"lights/{name}/{_WALK_PREFIX}{'.'.join(stages)}",
        "Walk-around Lights",
        "Lighting",
        name,
        "Run all stages in order or select one stage. Each stage ends with an ECU release check. "
        + (
            "Confirm the vehicle is secured again before the reverse stage. "
            if "reverse" in stages
            else ""
        )
        + "Use End inspection to stop the active stage and skip any remaining stages.",
        actions,
        tuple(
            f"{functions[key]['label']} · up to {functions[key]['seconds']:g} s" for key in stages
        ),
        "Visual lamp check",
        "Available stages",
        staged=True,
    )


def discover(context: ServiceContext) -> list[ServiceCard]:
    """Offer only source-selected lamps with independently reported assigned channels."""
    cards: list[ServiceCard] = []
    if not context.component_controls:
        return cards
    for name, spec in light_profiles().items():
        target = context.target(name, spec["sha256"])
        if target is None or target["address"] != spec["address"]:
            continue
        if _quarantined(context, name):
            context.listing.notices.append(
                f"Reconnect and check {name} lighting after the uncertain test."
            )
            continue
        lamps = _Lighting(context, name, spec)
        try:
            outputs = lamps.read("lighting:outputs")
        except _PhaseFailure:
            context.listing.notices.append(f"{name} could not report its assigned lamp outputs.")
            continue
        if not any(
            _channels(key, f, outputs)
            for key, f in spec["functions"].items()
            if f["kind"] != "digital" or context.synthetic_outputs
        ):
            context.listing.notices.append(
                f"{name} reported no assigned outputs for the supported lamp tests."
            )
            continue
        try:
            functions = lamps.read("lighting:functions")
        except _PhaseFailure:
            functions = {}
            context.listing.notices.append(f"{name} could not report timed lamp function states.")
        timed: set[str] = set()
        individual: list[ServiceCard] = []
        for key, f in spec["functions"].items():
            states = _channels(key, f, outputs)
            if not states or not _applicable(context, f):
                continue
            digital = f["kind"] == "digital"
            seconds = f["seconds"]
            actions: tuple[ServiceAction, ...]
            if digital:
                if not context.synthetic_outputs:
                    continue
                actions = (
                    ServiceAction("on", "Switch on", temporary=True, end_label="End test"),
                    ServiceAction("off", "Switch off", temporary=True, end_label="End test"),
                )
                description = f"Test this output for up to {seconds:g} seconds. End test returns control to the ECU."
            else:
                if any(states.values()) or not _function_states_match(f, functions, tested=0):
                    continue
                timed.add(key)
                actions = (
                    ServiceAction(
                        "on",
                        "Switch on",
                        requirements=(_KEEP_PARKED,) if key == "reverse" else (),
                        temporary=True,
                        end_label="Switch off",
                    ),
                )
                description = f"The ECU runs the fitted lamps for up to {seconds:g} seconds. Select Switch off to end the test early."
            individual.append(
                ServiceCard(
                    f"lights/{name}/{key}",
                    f["label"],
                    "Cabin" if key == "LCI_3" else "Lighting",
                    name,
                    description,
                    actions,
                    ("ECU output state: " + _reported(states) + ".",),
                    "Visual lamp check",
                )
            )
        if walk := _walk_card(name, spec["functions"], timed):
            cards.append(walk)
        cards.extend(individual)
    return cards


def execute(context: ServiceContext, card: ServiceCard, action: ServiceAction) -> ServiceResult:
    """Apply one reviewed lamp test, verify channel state and confirm return to ECU control."""
    _, name, key = card.key.split("/")
    spec = light_profiles()[name]
    lamps = _Lighting(context, name, spec)
    if key.startswith(_WALK_PREFIX):
        stages = tuple(key.removeprefix(_WALK_PREFIX).split("."))
        return _execute_walk(lamps, stages, action.key)
    return _execute_lamp(lamps, key, action.key)


def _execute_walk(lamps: _Lighting, stages: tuple[str, ...], action: str) -> ServiceResult:
    context = lamps.context
    if action != "all":
        if action not in stages:
            return ServiceResult("Blocked", ("This stage is no longer available.",))
        return _execute_lamp(lamps, action, "on")

    lines: list[str] = []
    for i, key in enumerate(stages):
        if context.stop_requested.is_set():
            return ServiceResult("Ended", (*lines, "Remaining stages skipped."))
        label = lamps.spec["functions"][key]["label"]
        heading = f"{i + 1} of {len(stages)} · {label}"
        try:
            if key == "reverse" and not context.confirm_stage(_KEEP_PARKED):
                return ServiceResult(
                    "Ended" if context.stop_requested.is_set() else "Partial",
                    (*lines, f"{heading} · Skipped", "Reverse lamp conditions were not confirmed."),
                )
            # The first stage passed this check in ServiceWorker. Recheck before
            # every later activation, even though the operation holds the owner.
            if i or key == "reverse":
                context.check_stationary()
        except WriteConditionsBlocked as exc:
            return ServiceResult(
                "Partial",
                (*lines, f"{heading} · Preflight blocked", str(exc), "No later stage started."),
            )
        except (OSError, OperationCancelled, ProtocolFailure):
            return ServiceResult(
                "Partial", (*lines, f"{heading} · Preflight interrupted", "No later stage started.")
            )
        context.progress(heading)
        result = _execute_lamp(lamps, key, "on", progress_prefix=heading + "\n")
        lines.extend((f"{heading} · {result.state}", *result.lines))
        if result.state != "Completed":
            state = "Partial" if i and result.state not in ("Uncertain", "Ended") else result.state
            if i + 1 < len(stages):
                lines.append("Remaining stages skipped.")
            return ServiceResult(state, tuple(lines), result.post_observation)
    return ServiceResult("Completed", tuple(lines), "Full walk-around (after release)")


def _execute_lamp(
    lamps: _Lighting, key: str, action: str, *, progress_prefix: str = ""
) -> ServiceResult:
    context, name, spec = lamps.context, lamps.name, lamps.spec
    f = spec["functions"][key]
    digital = f["kind"] == "digital"
    if (
        not context.component_controls
        or digital
        and not context.synthetic_outputs
        or _quarantined(context, name)
        or action not in (("on", "off") if digital else ("on",))
        or not _applicable(context, f)
    ):
        return ServiceResult("Blocked", ("This lighting test is unavailable for the session.",))
    lines: list[str] = []

    def report(message: str) -> None:
        lines.append(message)
        context.progress(progress_prefix + message)

    try:
        before = _channels(key, f, lamps.read("lighting:outputs"))
        if (
            not before
            or not digital
            and (
                any(before.values())
                or not _function_states_match(f, lamps.read("lighting:functions"), tested=0)
            )
        ):
            return ServiceResult("Blocked", ("Lamp assignment or initial output state changed.",))
        if context.ctx.remaining() < f["seconds"] + 2:
            return ServiceResult(
                "Unavailable", ("Insufficient time to verify the test and release.",)
            )
    except _PhaseFailure as exc:
        return ServiceResult(exc.state, (f"Lamp preflight: {exc}",))
    except (OSError, OperationCancelled, ProtocolFailure):
        return ServiceResult("Unavailable", ("Lamp preflight interrupted before activation.",))

    expected = int(action == "on")
    state = "Completed"
    preset = attempted = confirmed = False
    earliest = latest = 0.0
    try:
        if context.stop_requested.is_set():
            return ServiceResult("Ended", ("Test ended before activation.",))
        if digital:
            preset = True
            try:
                lamps.control("lighting:preset", 0x10)
            except _PhaseFailure as exc:
                preset = exc.state == "Uncertain"
                raise
        if not context.stop_requested.is_set():
            earliest = time.monotonic() + f["seconds"]
            attempted = True
            try:
                lamps.control(
                    f"{key}:{expected}" if digital else f"{key}:start", 0x2F if digital else 0x2E
                )
                confirmed = True
            except _PhaseFailure as exc:
                attempted = exc.state == "Uncertain"
                raise
            finally:
                latest = time.monotonic() + f["seconds"]
            current = lamps.active_outputs(key, expected, earliest)
            report("ECU output state: " + _reported(current) + ".")
            if digital and current == before:
                report("The output already reported this state before the test.")
            context.observe(f["label"] + (" on" if expected else " off"))
            lamps.wait_until(earliest, can_end=True)
    except _PhaseFailure as exc:
        state = "Uncertain" if attempted and exc.state == "Unavailable" else exc.state
        report(str(exc))
    except (OSError, OperationCancelled):
        state = "Uncertain" if attempted or preset else "Unavailable"
        report("Connection or operation deadline lost during the lighting test.")
    finally:
        context.observe("")

    release_unconfirmed = False
    if attempted:
        try:
            if digital:
                lamps.control(f"{key}:64", 0x2F)
            else:
                lamps.end_timed(
                    key,
                    confirmed,
                    earliest,
                    latest,
                    stop_early=context.stop_requested.is_set() or state != "Completed",
                    report=report,
                )
            final = _channels(key, f, lamps.read("lighting:outputs"))
            if final != before:
                raise _PhaseFailure(
                    "Uncertain", "Released ECU outputs differ from the initial readings."
                )
            report("Control returned to the ECU. Output state: " + _reported(final) + ".")
        except (_PhaseFailure, OSError, OperationCancelled) as exc:
            release_unconfirmed = True
            report(
                str(exc)
                if isinstance(exc, _PhaseFailure)
                else "Lamp release could not be confirmed."
            )
    if preset:
        try:
            lamps.control("lighting:default", 0x10)
        except _PhaseFailure:
            release_unconfirmed = True
            report("Return to the default diagnostic session was unconfirmed.")
    if release_unconfirmed:
        name_set = set(getattr(context.connection, "uncertain_light_targets", ()))
        context.connection.uncertain_light_targets = name_set | {name}
        report("Check the actual lamps. Reconnect and check availability before another test.")
        state = "Uncertain"
    if state == "Completed" and context.stop_requested.is_set():
        state = "Ended"
    observed = (
        f"{f['label']} (after release)" if confirmed and state in ("Completed", "Ended") else ""
    )
    return ServiceResult(state, tuple(lines), observed)
