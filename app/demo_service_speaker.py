"""ECU-local speaker timer in the bundled synthetic vehicle."""

import logging
import time
from pathlib import Path

from app.service_speaker import speaker_profiles


def demo_speaker_readings(root: Path) -> dict[str, str]:
    """Provide the bundled NBT with its explicit synthetic stereo configuration."""
    profile = speaker_profiles(root)["NBT"]
    if profile["systems"]["00"]["decoded"] != "STEREO":
        raise ValueError("Bundled speaker configuration changed")
    return {profile["read"]["request"][2:].upper(): "00"}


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
        self._until: dict[int, float] = {}

    def is_playing(self, address: int) -> bool:
        """Expose virtual playback state independently of application acknowledgements."""
        return time.monotonic() < self._until.get(address, 0.0)

    def reply(
        self, *, address: int, variant: str, job_hash: str, request: bytes, reads: dict[str, str]
    ) -> bytes | None:
        """Apply the exact fixture-backed start and stop, retaining the local watchdog."""
        profile = self._profiles.get(variant)
        if profile is None or profile["address"] != address or profile["sha256"] != job_hash:
            return None
        start, stop = profile["start"], profile["stop"]
        if request.hex() == stop["request"]:
            self._until.pop(address, None)
            return bytes.fromhex(stop["reply"])
        if request.hex() != start["request"]:
            return None
        system_did = profile["read"]["request"][2:].upper()
        system = bytes.fromhex(reads.get(system_did, "")).hex()
        if system not in profile["systems"] or self.is_playing(address):
            return bytes((0x7F, request[0], 0x22))
        self._until[address] = time.monotonic() + profile["seconds"]
        return bytes.fromhex(start["reply"])
