"""Read-only bundled resource paths independent of the working directory."""

import hashlib
import json
import sys
from pathlib import Path


def resource_path(relative: str) -> Path:
    """Resolve a shipped asset in a source checkout or PyInstaller bundle."""
    root = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return root / relative


def verified_asset_bytes(relative: str, limit: int, root: Path | None = None) -> bytes:
    """Read a bounded runtime asset or an explicit producer input before manifest publication."""
    path = root / relative if root is not None else resource_path(relative)
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError(f"Runtime asset exceeds its size limit: {relative}")
    if root is None:
        try:
            manifest = json.loads(resource_path("runtime-assets.json").read_bytes())
            record = manifest["files"][relative]
            if record["bytes"] != len(raw) or record["sha256"] != hashlib.sha256(raw).hexdigest():
                raise ValueError(f"Runtime asset does not match the manifest: {relative}")
        except (KeyError, TypeError) as exc:
            raise ValueError(
                f"Runtime asset manifest entry is missing or invalid: {relative}"
            ) from exc
    return raw
