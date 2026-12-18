"""ECU-local speaker timer in the bundled synthetic vehicle."""

import logging
import time
from dataclasses import dataclass
from pathlib import Path

from app.service_speaker import speaker_profiles


def demo_speaker_readings(root: Path) -> dict[str, str]:
    """Provide the bundled NBT with its explicit synthetic stereo configuration."""
    profile = speaker_profiles(root)["NBT"]
    if profile["systems"]["00"]["decoded"] != "STEREO":
        raise ValueError("Bundled speaker configuration changed")
    return {profile["read"]["request"][2:].upper(): "00"}


@dataclass(frozen=True)
class _Tone:
    owner: dict[int, int]
    deadline: float


class DemoSpeaker:
    """Simulate the tone lifetime independently of the diagnostic stream."""

    def __init__(self) -> None:
        try:
            self._profiles = speaker_profiles()
        except (OSError, ValueError):
            logging.getLogger(__name__).warning(
                "Virtual speaker definitions unavailable", exc_info=True
            )
            self._profiles = {}
        self._tones: dict[int, _Tone] = {}

    def _active_tone(self, address: int) -> _Tone | None:
        tone = self._tones.get(address)
        return tone if tone is not None and time.monotonic() < tone.deadline else None

    def is_playing(self, address: int) -> bool:
        """Expose virtual playback state independently of application acknowledgements."""
        return self._active_tone(address) is not None

    def reply(
        self,
        *,
        address: int,
        variant: str,
        job_hash: str,
        request: bytes,
        reads: dict[str, str],
        sessions: dict[int, int],
    ) -> bytes | None:
        """Apply the exact fixture-backed start and stop, retaining the local watchdog."""
        profile = self._profiles.get(variant)
        if profile is None or profile["address"] != address or profile["sha256"] != job_hash:
            return None
        start, stop = profile["start"], profile["stop"]
        command = request.hex()
        if command not in (start["request"], stop["request"]):
            return None
        active = self._active_tone(address)
        if command == stop["request"]:
            if active is not None and active.owner is not sessions:
                return bytes((0x7F, request[0], 0x22))
            self._tones.pop(address, None)
            return bytes.fromhex(stop["reply"])
        system_did = profile["read"]["request"][2:].upper()
        system = bytes.fromhex(reads.get(system_did, "")).hex()
        if system not in profile["systems"] or active is not None:
            return bytes((0x7F, request[0], 0x22))
        self._tones[address] = _Tone(sessions, time.monotonic() + profile["seconds"])
        return bytes.fromhex(start["reply"])
