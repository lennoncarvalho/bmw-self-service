"""Exact fixed-function joins shared by the component contract producers."""

from pathlib import Path

from scripts.recover_ista_texts import query


def coordinates(
    reader: Path, catalog: Path, variant: str, fixed: int, activation: tuple[int, int] = (0, 0)
) -> dict:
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
    if len(rows) != 1 or (rows[0]["activation"], rows[0]["ms"]) != activation:
        raise ValueError(f"Unresolved function applicability or timer: {variant} {fixed}")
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
            raise ValueError(f"Unresolved rule on function job or argument: {variant} {fixed}")
        phase = phases.setdefault(
            (row["phase"], row["rank"]),
            {k: row[k] for k in ("phase", "rank", "job", "job_id")} | {"params": []},
        )
        if phase["job_id"] != row["job_id"] or row["param"] != f"P{len(phase['params']) + 1}":
            raise ValueError(f"Ambiguous function phase: {variant} {fixed}")
        phase["params"].append(row["value"])
    return {**rows[0], "phases": list(phases.values())}
