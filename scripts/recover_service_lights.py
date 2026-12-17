"""Compile timed lamp functions and synthetic digital controls from exact catalog and ECU jobs."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.ediabas import JobEngine  # noqa: E402
from scripts.recover_ista_texts import query, sha256_file  # noqa: E402
from scripts.recover_power_readers import _Peer, _run, _table, _write  # noqa: E402

CATALOG = "247682de1535d6e6aeef7d641001a7bc253410f198f130111eb01785213ee28a"
STANDING_ABL = "ABL_DIT_AT6300_BDC_SKZL.dll"
STANDING_SHA256 = "6fa4bb74bd3253eae1ab05107695727dc8be0916201197bea15a5422087b9c73"
STANDING_DOCUMENT = 2000008983193
# Only these exact fixed functions were reviewed against their variant, phase order,
# operator instructions, native selector semantics and local per-output assignment reader.
FIXED = {
    "BDC": {
        "reverse": 20000155892945,
        "brake": 20000155893081,
        "low": 20000155892949,
        "high": 20000372804747,
        "hazards": 20000155893086,
        "drl": 20000155892943,
        "front-fog": 20000372804748,
        "rear-fog": 20000372804749,
        "tail": 20000155893084,
        "plate": 20000155893083,
        "footwell": 20000169245427,
    },
    "FEM_20": {
        "low": 20000350469796,
        "high": 20000350471043,
        "front-fog": 20000350471044,
    },
    "BDC_G11": {
        "low": 20000339962642,
        "high": 20000162505446,
        "drl": 20000339962641,
        "front-fog": 20000162505338,
        "brake": 20000162505445,
        "reverse": 20000162505333,
        "hazards": 20000162505339,
        "left-turn": 20000162505332,
        "right-turn": 20000162505331,
    },
}
# P3 values come from the catalog. Require agreement with the independent native
# selector dictionary and the result field before combining it with per-output states.
TIMED = {
    "standing": (
        "Standlicht",
        "STANDLICHT",
        "Position, tail and number-plate lamps",
        ("POL_L", "POL_R", "SL_L", "SL_R", "SL_2_L", "SL_2_R", "KZL"),
    ),
    "low": ("Abblendlicht", "ABBLENDLICHT", "Low-beam headlights", ("AL_L", "AL_R")),
    "high": ("Fernlicht", "FERNLICHT", "High-beam headlights", ("FL_L", "FL_R")),
    "drl": ("Tagfahrlicht", "TAGFAHRLICHT", "Daytime running lights", ("TFL_L", "TFL_R")),
    "front-fog": ("Nebellicht vorne", "NEBELLICHT_VORNE", "Front fog lights", ("NSW_L", "NSW_R")),
    "rear-fog": ("Nebelschlusslicht", "NEBELSCHLUSSLICHT", "Rear fog lights", ("NSL_L", "NSL_R")),
    "brake": ("Bremslicht", "BREMSLICHT", "Brake lights", ("BL_L", "BL_R")),
    "reverse": ("Rückfahrlicht", "RUECKFAHRLICHT", "Reversing lights", ("RFS_L", "RFS_R")),
    "hazards": (
        "Warnblinken",
        "WARNBLINKEN",
        "Hazard warning lights",
        ("FRA_V_L", "FRA_V_R", "FRA_H_L", "FRA_H_R"),
    ),
    "left-turn": (
        "Blinker links",
        "BLINKER_LINKS",
        "Left front indicator and side repeater",
        ("FRA_V_L", "FRA_Z_L"),
    ),
    "right-turn": (
        "Blinker rechts",
        "BLINKER_RECHTS",
        "Right front indicator and side repeater",
        ("FRA_V_R", "FRA_Z_R"),
    ),
}
DIGITAL = {
    "tail": {
        "SL_2_R": "Right secondary tail lamp",
        "SL_2_L": "Left secondary tail lamp",
        "SL_R": "Right tail lamp",
        "SL_L": "Left tail lamp",
    },
    "plate": {"KZL": "Number-plate lamps"},
    "footwell": {"LCI_3": "Front footwell lamp"},
}
# Full payload layouts of the native 4500 status job. G11 explicitly supports two
# sizes with identical positions for the selected exterior outputs.
BANK_SIZES = {"BDC": (66,), "FEM_20": (54,), "BDC_G11": (48, 57)}
# The 4500 job description in these exact artifacts defines 0/1 as assigned off/on
# and FF as unassigned or fault for each selected field. A different artifact requires
# review even when its request and demonstration replies happen to agree.
ARTIFACTS = {
    "BDC": "68d093538e262a3ee431e62812d3871335446db00c99af5334e3f1887bb94666",
    "BDC_G11": "8733bab7214a25b5804952ca7d1e40839e152c9fdfedd903684daf1ea2a4ba54",
    "FEM_20": "b00015f5021e068eafdea0109df2bf87023ae59132a8b97222e4dc72b013f67b",
}
DIGITAL_JOB = "STEUERN_LEUCHTENAUSGANG_DIGITAL"


def coordinates(reader: Path, catalog: Path, variant: str, fixed: int) -> dict:
    """Resolve the exact unruled source path and every ranked parameterized job."""
    # GetEcuFunctionStructure uses the diagnostic group for locating its group functions.
    # It evaluates variant-function and structure rules, not the group object's own date rule.
    rows = query(
        reader,
        catalog,
        f"""SELECT v.ID AS variant_id,rv.ID AS link_id,s.ID AS structure_id,f.ID AS fixed_id,
                   g.DIAGNOSTIC_ADDRESS AS address,g.ID AS group_id,gf.ID AS group_function_id,
                   f.ACTIVATION AS activation,f.ACTIVATION_DURATION_MS AS ms
              FROM XEP_ECUVARIANTS v JOIN XEP_ECUGROUPS g ON g.ID=v.ECUGROUPID
              JOIN XEP_REFECUVARIANTS rv ON rv.ECUVARIANTID=v.ID
              JOIN XEP_ECUVARFUNCTIONS vf ON vf.ID=rv.ID AND upper(vf.NAME)=upper(v.NAME)
              JOIN XEP_ECUGROUPFUNCTIONS gf ON gf.ID=vf.ECUGROUPFUNCTIONID AND gf.ECUGROUPID=g.ID
              JOIN XEP_REFECUFUNCSTRUCTS rs ON rs.ID=vf.ID
              JOIN XEP_ECUFUNCSTRUCTURES s ON s.ID=rs.ECUFUNCSTRUCTID
              JOIN XEP_ECUFIXEDFUNCTIONS f ON f.PARENTID=s.ID
             WHERE upper(v.NAME)='{variant}' AND f.ID={fixed} AND s.PARENTID=0
               AND f.STEUERGERAETEFUNKTIONENRELEVAN=1
               AND f.VALIDFROM='0001-01-01 00:00:00' AND f.VALIDTO=f.VALIDFROM
               AND v.VALIDFROM=f.VALIDFROM AND v.VALIDTO=f.VALIDTO
               AND NOT EXISTS(SELECT 1 FROM XEP_RULES WHERE ID IN (gf.ID,vf.ID,v.ID,rv.ID,rs.ID,s.ID,f.ID))
               AND NOT EXISTS(SELECT 1 FROM XEP_RULES_INCLUDE WHERE ID IN (gf.ID,vf.ID,v.ID,rv.ID,rs.ID,s.ID,f.ID))
        """,
    )
    timers = {20000169245427: (1, 8000), 20000350469796: (1, 10000)}
    if len(rows) != 1 or (rows[0]["activation"], rows[0]["ms"]) != timers.get(fixed, (0, 0)):
        raise ValueError(f"Unresolved lighting applicability or timer: {variant} {fixed}")
    phases: dict[tuple[str, int], dict] = {}
    for row in query(
        reader,
        catalog,
        f"""SELECT r.PHASE AS phase,r.RANK AS rank,j.NAME AS job,j.ID AS job_id,
                   p.NAME AS param,p.PARAMVALUE AS value,
                   EXISTS(SELECT 1 FROM XEP_RULES WHERE ID IN(r.ID,j.ID,p.ID)) AS ruled,
                   EXISTS(SELECT 1 FROM XEP_RULES_INCLUDE WHERE ID IN(r.ID,j.ID,p.ID)) AS included
              FROM XEP_REFECUJOBS r JOIN XEP_ECUJOBS j ON j.ID=r.ECUJOBID
              LEFT JOIN XEP_ECUPARAMETERS p ON p.ECUJOBID=j.ID WHERE r.ID={fixed}
             ORDER BY CASE r.PHASE WHEN 'Preset' THEN 0 WHEN 'Main' THEN 1 ELSE 2 END,
                      r.RANK, p.NAME""",
    ):
        if row["ruled"] or row["included"]:
            raise ValueError(f"Unresolved rule on lighting job or argument: {variant} {fixed}")
        phase = phases.setdefault(
            (row["phase"], row["rank"]),
            {k: row[k] for k in ("phase", "rank", "job", "job_id")} | {"params": []},
        )
        if phase["job_id"] != row["job_id"] or row["param"] != f"P{len(phase['params']) + 1}":
            raise ValueError(f"Ambiguous lighting phase: {variant} {fixed}")
        phase["params"].append(row["value"])
    return {**rows[0], "phases": list(phases.values())}


def standing_source(root: Path, reader: Path, catalog: Path) -> dict:
    """Bind the combined BDC test to its reviewed procedure and applicability rule."""
    if sha256_file(root / "Testmodule" / STANDING_ABL) != STANDING_SHA256:
        raise ValueError("Reviewed position, tail and number-plate test changed")
    rows = query(
        reader,
        catalog,
        f"""SELECT i.ID AS document_id,hex(r.RULE) AS predicate
              FROM XEP_INFOOBJECTS i JOIN XEP_RULES r ON r.ID=i.ID
              JOIN XEP_ECUREPS e ON e.ID=65039147659 AND e.STEUERGERAETEKUERZEL='BDC'
              JOIN XEP_CHARACTERISTICS c ON c.ID=53086475 AND c.PARENTID=53078923
             WHERE i.ID={STANDING_DOCUMENT} AND i.IDENTIFIER='ABL-DIT-AT6300_BDC_SKZL'
               AND c.NAME='BMW PKW' AND i.VALIDFROM='0001-01-01 00:00:00'
               AND i.VALIDTO=i.VALIDFROM
               AND NOT EXISTS(SELECT 1 FROM XEP_RULES_INCLUDE inc WHERE inc.ID=i.ID)
        """,
    )
    (row,) = rows
    # BMW passenger car and installed BDC. Method 0x0600000F runs selector 1
    # for 300 ticks. Methods 0x06000010–16 inspect individual lamps using the
    # same group selector for 1000 ticks (configuration literal 0x70008641).
    if row["predicate"] != "0102000000118BEB2903000000000B092A0300000000128BA2A2240F000000":
        raise ValueError("Combined lamp test applicability changed")
    return {
        **row,
        "sha256": STANDING_SHA256,
        "method": "0x06000010",
        "configuration": "0x70008641",
        "phases": [
            {
                "phase": "Main",
                "rank": 1,
                "job": "STEUERN",
                "params": ["ARG", "LEUCHTEN_FUNKTION", "1", "1000"],
            }
        ],
    }


def compile_variant(root: Path, reader: Path, catalog: Path, name: str) -> dict:
    """Cross-check every encoded command, release, fitment sentinel and status field offline."""
    path = root / "Ecu" / (name.lower() + ".prg")
    digest = sha256_file(path)
    if digest != ARTIFACTS[name]:
        raise ValueError(f"Reviewed lighting artifact changed: {name}")
    sources = {k: coordinates(reader, catalog, name, f) for k, f in FIXED[name].items()}
    (address,) = {source["address"] for source in sources.values()}
    if name == "BDC":
        sources["standing"] = standing_source(root, reader, catalog)
    peer = _Peer(address)
    engine = JobEngine(peer)
    jobs: dict[str, dict] = {}
    functions: dict[str, dict] = {}

    def command(key: str, job: str, args: str, request: bytes, reply: bytes) -> None:
        peer.request, peer.response, peer.sent = request, reply, []
        run = engine.run_job(job, args, timeout=3, grant=frozenset({request[0]}))
        if run.status != "OKAY" or len(run.sets) != 1 or peer.sent != [request]:
            raise ValueError(f"Native lamp command changed: {name} {job} {args}")
        spec = {"job": job, "args": args, "request": request.hex()}
        if request[0] == 0x10:
            spec.update(prefix=reply[:2].hex(), size=len(reply))
        else:
            spec["reply"] = reply.hex()
        jobs[key] = spec

    def read(key: str, job: str, args: str, request: str, data: bytes) -> dict:
        spec = {"job": job, "args": args, "request": request}
        reply = _run(engine, peer, spec, data)
        if len(reply.sets) != 1:
            raise ValueError(f"Ambiguous native lamp results: {name} {key}")
        jobs[key] = {**spec, "size": 3 + len(data), "prefix": "62" + request[2:]}
        return reply.sets[0]

    lamp = next(row for row in _table(path, "SG_FUNKTIONEN") if row["ARG"] == "LEUCHTEN_FUNKTION")
    element, time = _table(path, lamp["ARG_TABELLE"])
    if (
        lamp["ID"] != "0xD542"
        or set(lamp["SERVICE"].split(";")) != {"22", "2E"}
        or time["ARG"] != "ZEIT"
        or "in 10ms  0: aus" not in time["INFO"]
        or time["DATENTYP"] != "signed int"
        or element["ARG"] != "ELEMENT"
    ):
        raise ValueError(f"Unresolved lamp timeout or release: {name}")
    selectors = {int(row["WERT"], 16): row["TEXT"] for row in _table(path, element["NAME"])}
    outputs = {row["TEXT"]: int(row["WERT"], 16) for row in _table(path, "TAB_AUSGANG_LEUCHTEN")}
    fields = _table(path, lamp["RES_TABELLE"])
    if any(r["DATENTYP"] != "unsigned char" for r in fields):
        raise ValueError(f"Unsupported function status layout: {name}")
    try:
        engine.load(path, ecu_dir=path.parent)
        if any(key in DIGITAL for key in sources):
            for key, value, number in (("preset", "ECUEXTDIAG", 3), ("default", "DEFAULT", 1)):
                command(
                    "lighting:" + key,
                    "DIAGNOSE_MODE",
                    value,
                    bytes((0x10, number)),
                    bytes((0x50, number)) + bytes.fromhex("00321388"),
                )
        for key, source in sources.items():
            phases = source["phases"]
            if key in DIGITAL:
                expected = [("Preset", 1, "DIAGNOSE_MODE", ["ECUEXTDIAG"])] + [
                    ("Main", rank, DIGITAL_JOB, [channel, "1"])
                    for rank, channel in enumerate(DIGITAL[key], 1)
                ]
                if [(p["phase"], p["rank"], p["job"], p["params"]) for p in phases] != expected:
                    raise ValueError(f"Digital lamp phase order changed: {name} {key}")
                for channel, label in DIGITAL[key].items():
                    number = outputs[channel]
                    for action, mode, value in ((1, 3, 1), (0, 3, 0), (64, 0, 0)):
                        command(
                            f"{channel}:{action}",
                            DIGITAL_JOB,
                            f"{channel};{action}",
                            bytes.fromhex("2f4501") + bytes((mode, number, value)),
                            bytes.fromhex("6f4501") + bytes([mode]),
                        )
                    functions[channel] = {
                        "label": label,
                        "kind": "digital",
                        "selector": number,
                        "seconds": 8 if key == "footwell" else 10,
                        "source": key,
                        "synthetic_only": True,
                    }
                continue
            (phase,) = phases
            args = phase["params"]
            if (
                (phase["phase"], phase["rank"], phase["job"]) != ("Main", 1, "STEUERN")
                or len(args) != 4
                or args[:2] != ["ARG", "LEUCHTEN_FUNKTION"]
                or args[3] != "1000"
            ):
                raise ValueError(f"Timed lamp activation changed: {name} {key}")
            number = int(args[2])
            native_name, result_name, label, channels = TIMED[key]
            field = f"STAT_FUNKTION_{result_name}_EIN"
            if selectors[number] != native_name or fields[number]["RESULTNAME"] != field:
                raise ValueError(f"Timed lamp selector and result disagree: {name} {key}")
            for duration, stage in ((1000, "start"), (0, "end")):
                command(
                    key + ":" + stage,
                    phase["job"],
                    ";".join([*args[:3], str(duration)]),
                    bytes.fromhex("2ed542") + number.to_bytes(2) + duration.to_bytes(2),
                    bytes.fromhex("6ed542"),
                )
            payload = bytearray(len(fields))
            payload[number] = 1
            status = read(
                "lighting:functions",
                "STATUS_LESEN",
                "ARG;LEUCHTEN_FUNKTION",
                "22d542",
                bytes(payload),
            )
            if status.get(field) != 1:
                raise ValueError(f"Native timed lamp field changed: {name} {key}")
            functions[key] = {
                "label": label,
                "kind": "timed lamp",
                "selector": number,
                "field": field,
                "outputs": list(channels),
                "seconds": 10,
                "source": key,
                "flashing": key in ("hazards", "left-turn", "right-turn"),
            }
            if key == "standing":
                functions[key]["bmw_passenger"] = True
        signal_fields = {
            "STAT_FUNKTION_WARNBLINKEN_EIN",
            "STAT_FUNKTION_BLINKER_LINKS_EIN",
            "STAT_FUNKTION_BLINKER_RECHTS_EIN",
        }
        native_fields = {row["RESULTNAME"]: i for i, row in enumerate(fields)}
        for key, f in functions.items():
            if f["kind"] != "timed lamp":
                continue
            conflicts = {
                other["field"]
                for other in functions.values()
                if other["kind"] == "timed lamp"
                and set(other["outputs"]).intersection(f["outputs"])
            }
            if f["flashing"]:
                conflicts.update(signal_fields)
            if key == "standing":
                conflicts.update(
                    (
                        "STAT_FUNKTION_STANDLICHT_ES_EIN",
                        "STAT_FUNKTION_PARKLICHT_LINKS_EIN",
                        "STAT_FUNKTION_PARKLICHT_RECHTS_EIN",
                    )
                )
            conflicts.discard(f["field"])
            f["conflict_fields"] = sorted(conflicts)
            for field in f["conflict_fields"]:
                payload = bytearray(len(fields))
                payload[native_fields[field]] = 1
                if (
                    read(
                        "lighting:functions",
                        "STATUS_LESEN",
                        "ARG;LEUCHTEN_FUNKTION",
                        "22d542",
                        bytes(payload),
                    ).get(field)
                    != 1
                ):
                    raise ValueError(f"Unresolved conflicting lamp function: {name} {field}")

        channels = {channel for key, f in functions.items() for channel in f.get("outputs", [key])}

        def bank(payload: bytes) -> dict:
            return read("lighting:outputs", "STATUS_LEUCHTENAUSGANG_DIGITAL", "", "224500", payload)

        layouts = []
        for size in BANK_SIZES[name]:
            indexed = bank(bytes(range(size)))
            fault = bank(bytes([255]) * size)
            positions = {}
            for channel in sorted(channels):
                field = f"STAT_AUSGANG_{channel}_EIN"
                index = indexed.get(field)
                if (
                    channel not in outputs
                    or type(index) is not int
                    or not 0 <= index < size
                    or fault.get(field) != 255
                ):
                    raise ValueError(f"Unresolved local lamp assignment: {name} {channel}")
                positions[channel] = index
            layouts.append(positions)
        if len(set(positions.values())) != len(positions) or any(p != positions for p in layouts):
            raise ValueError(f"Ambiguous lamp output positions: {name}")
        if len(layouts) > 1:
            jobs["lighting:outputs"]["sizes"] = [size + 3 for size in BANK_SIZES[name]]
        return {
            "sha256": digest,
            "address": address,
            "sources": sources,
            "jobs": jobs,
            "functions": functions,
            "output_positions": positions,
        }
    finally:
        engine.close()


def main() -> None:
    """Write the reproducible standalone allowlist for the reviewed source release."""
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("rheingold", "reader", "output"):
        parser.add_argument("--" + option, type=Path, required=True)
    args = parser.parse_args()
    catalog = args.rheingold / "SQLiteDBs/DiagDocDb.sqlite"
    if sha256_file(catalog) != CATALOG:
        raise ValueError("Lighting service catalog changed")
    variants = {name: compile_variant(args.rheingold, args.reader, catalog, name) for name in FIXED}
    _write(args.output, {"schema": 1, "catalog_sha256": CATALOG, "variants": variants})


if __name__ == "__main__":
    main()
