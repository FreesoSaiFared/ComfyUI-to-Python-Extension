"""Private gallery selection to blind bundle; no external service transport."""

import re
from pathlib import Path

from .evaluation import blind_task, lookup, ident
from .ingest import digest_ref, MAX_BLOB

EVIDENCE = re.compile(r"evidence:[0-9a-f]{64}")
ART = re.compile(r"art:[0-9a-f]{64}")


def prepare_selection(db, request, gallery, out):
    if (
        not isinstance(request, dict)
        or set(request) != {"schema", "left", "right", "objective"}
        or request["schema"] != "superfluid.evaluation-selection.v1"
    ):
        raise ValueError("Invalid selection schema")
    objective = request["objective"]
    if not isinstance(objective, str) or not objective.strip() or len(objective) > 4000:
        raise ValueError("Objective must be 1..4000 characters")
    root = Path(gallery).resolve(strict=True)
    files = {}
    for side in ("left", "right"):
        entry = request[side]
        if not isinstance(entry, dict) or set(entry) != {"evidence_id", "artifact_id"}:
            raise ValueError("Invalid selection entry")
        eid, ref = entry["evidence_id"], entry["artifact_id"]
        if (
            not isinstance(eid, str)
            or not EVIDENCE.fullmatch(eid)
            or not isinstance(ref, str)
            or not ART.fullmatch(ref)
        ):
            raise ValueError("Invalid selection identity")
        row = lookup(db, "ingested_observations", eid)
        if ident("evidence", row) != eid or row["artifact_id"] != ref:
            raise ValueError("Selection does not match stored evidence")
        path = root / "images" / (ref[4:] + ".png")
        if path.is_symlink() or path.resolve().parent != root / "images":
            raise ValueError("Unexpected gallery image path")
        with path.open("rb") as f:
            raw = f.read(MAX_BLOB + 1)
        if (
            len(raw) > MAX_BLOB
            or len(raw) != row["byte_count"]
            or digest_ref(raw) != ref
        ):
            raise ValueError("Gallery image identity mismatch")
        files[eid] = path
    return blind_task(
        db,
        request["left"]["evidence_id"],
        request["right"]["evidence_id"],
        objective,
        out,
        local_files=files,
    )


def informed_assessments(db):
    """Only export the explicitly informed phase, never pending blind mappings."""
    rows = db.execute("""SELECT e.id,e.body,t.id,t.body FROM evaluations e
                         JOIN evaluation_tasks t ON e.task_id=t.id
                         WHERE t.phase='informed' ORDER BY e.id""").fetchall()
    result = {}
    for eid, body, tid, task_body in rows:
        import json

        record, task = json.loads(body), json.loads(task_body)
        if (
            ident("evaluation", record) != eid
            or ident("evaltask", task) != tid
            or task["phase"] != "informed"
            or record["task_id"] != tid
        ):
            raise ValueError("Invalid informed evaluation identity")
        a, b = (task["mapping"][s]["evidence_id"] for s in ("A", "B"))
        if a == b or not EVIDENCE.fullmatch(a) or not EVIDENCE.fullmatch(b):
            raise ValueError("Invalid informed pair")
        for left, right in ((a, b), (b, a)):
            sides = (
                {"A": "left", "B": "right"}
                if left == a
                else {"B": "left", "A": "right"}
            )
            response = record["response"]
            entry = {
                "evaluation_id": eid,
                "evaluator": record["evaluator"],
                "objective": task["objective"],
                "preference": sides.get(response["preference"], response["preference"]),
                "reason": response["reason"],
                "limitations": response["limitations"],
                "observations": [
                    {**o, "image": sides[o["image"]]} for o in response["observations"]
                ],
                "hypotheses": response["hypotheses"],
            }
            result.setdefault(left + "|" + right, []).append(entry)
    return {
        k: json.dumps(v, indent=2, ensure_ascii=False, allow_nan=False)
        for k, v in result.items()
    }
