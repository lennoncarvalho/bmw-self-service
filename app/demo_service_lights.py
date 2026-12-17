"""Virtual lamp channels, diagnostic overrides and ECU-local lamp timers."""

import logging
import time
from dataclasses import dataclass
from pathlib import Path

from app.service_lights import light_profiles


def demo_lamp_readings(root: Path) -> dict[str, str]:
    """Declare the fitted outputs and inactive functions of the synthetic BDC."""
    spec = light_profiles(root)["BDC"]
    jobs = spec["jobs"]
    outputs = bytearray([255]) * (jobs["lighting:outputs"]["size"] - 3)
    # The native D542 result decoder requires a valid state for every function.
    functions = bytes(jobs["lighting:functions"]["size"] - 3)
    for position in spec["output_positions"].values():
        outputs[position] = 0
    return {
        jobs["lighting:outputs"]["request"][2:].upper(): outputs.hex(),
        jobs["lighting:functions"]["request"][2:].upper(): functions.hex(),
    }


@dataclass(frozen=True)
class _Override:
    started: float
    expires: float
    value: int
    session_owner: dict[int, int] | None


class DemoLights:
    """Apply diagnostic lamp control over immutable normal vehicle output states."""

    def __init__(self) -> None:
        try:
            self._profiles = light_profiles()
        except (OSError, ValueError):
            logging.getLogger(__name__).warning(
                "Virtual lamp definitions unavailable", exc_info=True
            )
            self._profiles = {}
        self._active: dict[tuple[int, str, str], _Override] = {}

    def end_session(self, owner: dict[int, int], address: int | None = None) -> None:
        """Release this stream's digital channels while independent ECU timers continue."""
        self._active = {
            key: state
            for key, state in self._active.items()
            if state.session_owner is not owner or (address is not None and key[0] != address)
        }

    @staticmethod
    def _channels(key: str, function: dict) -> frozenset[str]:
        return (
            frozenset((key,)) if function["kind"] == "digital" else frozenset(function["outputs"])
        )

    @staticmethod
    def _bank(job: dict, reads: dict[str, str]) -> bytearray | None:
        data = bytearray.fromhex(reads.get(job["request"][2:].upper(), ""))
        return data if len(data) + 3 in job.get("sizes", (job["size"],)) else None

    def reply(
        self,
        *,
        address: int,
        variant: str,
        request: bytes,
        sessions: dict[int, int],
        reads: dict[str, str],
    ) -> bytes | None:
        """Return the generated job reply or an effective reading for a supported lamp."""
        spec = self._profiles.get(variant)
        if spec is None or spec["address"] != address:
            return None
        now = time.monotonic()
        self._active = {key: state for key, state in self._active.items() if state.expires > now}
        jobs, functions, positions = spec["jobs"], spec["functions"], spec["output_positions"]
        output_read = jobs["lighting:outputs"]
        function_read = jobs["lighting:functions"]
        command = request.hex()
        if command in (output_read["request"], function_read["request"]):
            bank = output_read if command == output_read["request"] else function_read
            raw = self._bank(bank, reads)
            if raw is None:
                return None  # Delegate missing or malformed baselines to the normal profile reader.
            for (target, name, key), state in self._active.items():
                if target != address or name != variant:
                    continue
                function = functions[key]
                if bank is output_read:
                    # All channels of a virtual indicator function share one blink phase.
                    value = (
                        0
                        if function.get("flashing") and (now - state.started) % 1 >= 0.5
                        else state.value
                    )
                    for channel in self._channels(key, function):
                        position = positions[channel]
                        if position < len(raw) and raw[position] in (0, 1):
                            raw[position] = value
                elif function["kind"] == "timed lamp" and raw[function["selector"]] in (0, 1):
                    raw[function["selector"]] = state.value
            return b"\x62" + request[1:] + raw
        for key, function in functions.items():
            digital = function["kind"] == "digital"
            for action in ("1", "0", "64") if digital else ("start", "end"):
                job = jobs[f"{key}:{action}"]
                if command != job["request"]:
                    continue
                token = (address, variant, key)
                previous = self._active.get(token)
                if digital and (
                    sessions.get(address) != 3
                    or previous is not None
                    and previous.session_owner is not sessions
                ):
                    return bytes((0x7F, request[0], 0x22))
                channels = self._channels(key, function)
                outputs = self._bank(output_read, reads)
                if outputs is None or any(
                    positions[channel] >= len(outputs) or outputs[positions[channel]] not in (0, 1)
                    for channel in channels
                ):
                    return bytes((0x7F, request[0], 0x31))
                if not digital:
                    states = self._bank(function_read, reads)
                    if states is None or states[function["selector"]] != 0:
                        return bytes((0x7F, request[0], 0x22))
                if action in ("end", "64"):
                    self._active.pop(token, None)
                else:
                    # An indicator and the hazards can share an output. Keep the
                    # currently held channel under its original control.
                    if any(
                        target == address
                        and name == variant
                        and other != key
                        and not channels.isdisjoint(self._channels(other, functions[other]))
                        for target, name, other in self._active
                    ):
                        return bytes((0x7F, request[0], 0x22))
                    if not digital and (
                        previous is not None
                        or any(outputs[positions[channel]] for channel in channels)
                    ):
                        return bytes((0x7F, request[0], 0x22))
                    # Only the synthetic ECU gives digital overrides a local watchdog.
                    duration = function["seconds"]
                    self._active[token] = _Override(
                        now, now + duration, int(action != "0"), sessions if digital else None
                    )
                return bytes.fromhex(job["reply"])
        return None
