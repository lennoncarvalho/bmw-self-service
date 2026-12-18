"""Compile the exact head-unit jobs used by the synthetic speaker test."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ediabas import JobEngine  # noqa: E402
from scripts.recover_ista_texts import sha256_file  # noqa: E402
from scripts.recover_power_readers import _Peer, _run, _table, _write  # noqa: E402
from scripts.service_catalog import coordinates  # noqa: E402

CATALOG_SHA256 = "247682de1535d6e6aeef7d641001a7bc253410f198f130111eb01785213ee28a"
SOURCES = {
    "NBT": (
        "e94e3b4434c9f8563448ee0b89153ed62856cce3d72db61b18373b184f896415",
        20000131690349,
        20000131690918,
        40,
    ),
    "ENTRYNAV": (
        "8adf15810a89fcc46a0814b61e40d33d02bc9ddbc2a3641819557f0d208bae67",
        20000131776117,
        20000131776112,
        20,
    ),
}
# These native standard channels form the virtual stereo fixture. The D002
# encoding alone does not establish any physical speaker or wiring.
STEREO_OUTPUTS = {
    1: ("Links vorne", "Front left"),
    2: ("Rechts vorne", "Front right"),
    32: ("Links hinten", "Rear left"),
    64: ("Rechts hinten", "Rear right"),
}


def compile_profile(root: Path, reader: Path, catalog: Path, name: str) -> dict:
    """Bind the exact source selections and verify every native exchange without sockets."""
    digest, read_id, tone_id, level = SOURCES[name]
    path = root / "Ecu" / f"{name.lower()}.prg"
    if sha256_file(path) != digest:
        raise ValueError(f"Reviewed speaker job changed for {name}")

    system = coordinates(reader, catalog, name, read_id)
    tone = coordinates(reader, catalog, name, tone_id)
    if system["address"] != tone["address"]:
        raise ValueError(f"Inconsistent speaker controller address for {name}")
    read_args = ["ARG", "STATUS_LESEN_SYSTEMAUDIO"]
    start_args = ["ARG", "SINUSGENERATOR", "STR", "100", str(level), "0"]
    stop_args = ["ARG", "SINUSGENERATOR", "STPR"]

    def phases(source: dict) -> list[tuple[str, int, str, list[str]]]:
        return [(p["phase"], p["rank"], p["job"], p["params"]) for p in source["phases"]]

    if phases(system) != [("Main", 1, "STATUS_LESEN", read_args)] or phases(tone) != [
        ("Main", 1, "STEUERN_ROUTINE", start_args),
        ("Reset", 1, "STEUERN_ROUTINE", stop_args),
    ]:
        raise ValueError(f"Speaker source sequence changed for {name}")

    functions = {r["ARG"]: r for r in _table(path, "SG_FUNKTIONEN")}
    system_field = functions[read_args[1]]
    routine = functions[start_args[1]]
    args = _table(path, routine["ARG_TABELLE"])
    systems = {int(r["WERT"], 16): r["TEXT"] for r in _table(path, system_field["NAME"])}
    channels = {int(r["WERT"], 16): r["TEXT"] for r in _table(path, "TAudioKanal")}
    if (
        system_field["ID"] != "0xD002"
        or system_field["DATENTYP"] != "unsigned char"
        or routine["ID"] != "0xA001"
        or routine["RES_TABELLE"] != "-"
        or [(r["ARG"], r["STR"], r["STPR"]) for r in args]
        != [(arg, "+", "-") for arg in ("ARG_FREQUENZ", "ARG_LEVEL", "ARG_KANAL")]
        or systems.get(0) != "STEREO"
        or channels.get(0) != "Alle Kanäle"
        or any(
            not channels[mask].startswith(raw + " (Standardkanal")
            for mask, (raw, _) in STEREO_OUTPUTS.items()
        )
    ):
        raise ValueError(f"Speaker routine or stereo mapping changed for {name}")

    peer = _Peer(system["address"])
    engine = JobEngine(peer)

    def control(args: list[str], request: bytes, reply: bytes) -> dict:
        peer.request, peer.response, peer.sent = request, reply, []
        job = "STEUERN_ROUTINE"
        encoded = ";".join(args)
        run = engine.run_job(job, encoded, timeout=3, grant=frozenset({request[0]}))
        if run.status != "OKAY" or len(run.sets) != 1 or peer.sent != [request]:
            raise ValueError(f"Speaker command encoding changed for {name}: {encoded}")
        return {"job": job, "args": encoded, "request": request.hex(), "reply": reply.hex()}

    read = {
        "job": "STATUS_LESEN",
        "args": ";".join(read_args),
        "request": "22d002",
        "size": 4,
        "field": system_field["RESULTNAME"] + "O",
    }
    try:
        engine.load(path, ecu_dir=path.parent)
        decoded = _run(engine, peer, read, b"\x00")
        if len(decoded.sets) != 1 or decoded.sets[0].get(read["field"]) != systems[0]:
            raise ValueError(f"Native stereo decoder changed for {name}")
        start = control(
            start_args,
            bytes.fromhex("3101a0010064") + bytes((level, 0, 0, 0, 0)),
            bytes.fromhex("7101a001"),
        )
        stop = control(stop_args, bytes.fromhex("3102a001"), bytes.fromhex("7102a001"))
    finally:
        engine.close()
    return {
        "sha256": digest,
        "address": system["address"],
        "sources": {"system": system, "tone": tone},
        "synthetic_only": True,
        "frequency": 100,
        "seconds": 3,
        "read": read,
        "start": start,
        "stop": stop,
        "systems": {
            "00": {
                "decoded": systems[0],
                "label": "Stereo",
                "outputs": [label for _, label in STEREO_OUTPUTS.values()],
            }
        },
    }


def main() -> None:
    """Generate the standalone, synthetic-only contracts."""
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("rheingold", "reader", "output"):
        parser.add_argument("--" + option, type=Path, required=True)
    inputs = parser.parse_args()
    catalog = inputs.rheingold / "SQLiteDBs/DiagDocDb.sqlite"
    if sha256_file(catalog) != CATALOG_SHA256:
        raise ValueError("Speaker service catalog changed")
    variants = {
        name: compile_profile(inputs.rheingold, inputs.reader, catalog, name) for name in SOURCES
    }
    _write(inputs.output, {"schema": 1, "catalog_sha256": CATALOG_SHA256, "variants": variants})


if __name__ == "__main__":
    main()
