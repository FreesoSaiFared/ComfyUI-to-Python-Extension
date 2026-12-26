"""Read-only, evidence-seeking recommendations. No render submission."""

import copy
import itertools
import json

from .lineage import compare, configuration, canonical_text


def evaluation_context(db, left_artifacts, right_artifacts):
    """Match only unambiguous cross-endpoint pairs; preserve each assessment."""
    if left_artifacts & right_artifacts:
        return []
    tables = {
        r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    if not {"evaluation_tasks", "evaluations"} <= tables:
        return []
    rows = db.execute("""SELECT e.id,e.body,t.body FROM evaluations e
        JOIN evaluation_tasks t ON t.id=e.task_id ORDER BY e.id""")
    result = []
    for ident, raw, task_raw in rows:
        record, task = json.loads(raw), json.loads(task_raw)
        mapping = task["mapping"]
        a, b = mapping["A"]["artifact_id"], mapping["B"]["artifact_id"]
        if a in left_artifacts and b in right_artifacts:
            sides = {"A": "source", "B": "target"}
        elif b in left_artifacts and a in right_artifacts:
            sides = {"B": "source", "A": "target"}
        else:
            continue
        response = record["response"]
        result.append(
            {
                "evaluation_id": ident,
                "phase": record["phase"],
                "evaluator": record["evaluator"],
                "objective": task["objective"],
                "preference": sides.get(response["preference"], response["preference"]),
                "limitations": response["limitations"],
                "hypotheses": response.get("hypotheses", []),
            }
        )
    return result


def recommend(store, source, target, limit=12):
    """Rank unobserved subset configurations by new single-factor comparisons.

    Endpoint controls are declared, not independently certified. Scores count
    potential comparisons, not probability of improvement.
    """
    if type(limit) is not int or not 1 <= limit <= 256:
        raise ValueError("Limit must be 1..256")
    a, b = store.get(source), store.get(target)
    ao, bo = store.observations(source), store.observations(target)
    if not ao or not bo:
        raise ValueError("Observed comparison endpoints required")
    delta = compare(a, b)
    if not delta:
        raise ValueError("No parameter difference")
    if len(delta) > 12:
        raise ValueError("Too many changed parameters; narrow comparison")
    observed = [
        row["configuration"]
        for row in store.graph()["configurations"]
        if row["status"] == "observed"
        and row["configuration"]["recipe_sha256"] == a["recipe_sha256"]
        and canonical_text(row["configuration"]["controls"])
        == canonical_text(a["controls"])
    ]
    observed_ids = {row["id"] for row in observed}
    context = evaluation_context(
        store.db, {o["artifact_id"] for o in ao}, {o["artifact_id"] for o in bo}
    )
    # Generate candidates without inserting rows or modifying comparisons.
    candidates = []
    for count in range(1, len(delta)):
        for subset in itertools.combinations(delta, count):
            graph = copy.deepcopy(a["api_prompt"])
            for change in subset:
                graph[change["node"]]["inputs"][change["input"]] = change["after"]
            cfg = configuration(a["recipe_sha256"], graph, a["controls"])
            if cfg["id"] in observed_ids:
                continue
            neighbors = []
            for other in observed:
                try:
                    difference = compare(other, cfg)
                except ValueError:
                    continue
                if len(difference) == 1:
                    neighbors.append(
                        {"observed_config": other["id"], "change": difference[0]}
                    )
            candidates.append(
                {
                    "kind": "missing_intermediate",
                    "configuration": cfg,
                    "changes_from_source": list(subset),
                    "single_factor_neighbors": neighbors,
                    "potential_comparisons": len(neighbors),
                    "status": "unobserved",
                    "quality_prediction": None,
                }
            )
    candidates.sort(
        key=lambda c: (
            -c["potential_comparisons"],
            len(c["changes_from_source"]),
            c["configuration"]["id"],
        )
    )
    # Replicates are separate recommendations, never fabricated observations.
    repeats = [
        {
            "kind": "replicate",
            "config_id": ident,
            "existing_execution_count": len({o["execution_id"] for o in obs}),
            "reason": "Measure repeatability at unchanged parameters",
            "quality_prediction": None,
        }
        for ident, obs in ((source, ao), (target, bo))
        if len({o["execution_id"] for o in obs}) < 2
    ]
    return {
        "schema": "superfluid.recommendation.v1",
        "source": source,
        "target": target,
        "control_status": "matching_declared_controls_not_independently_certified",
        "ranking_rule": "potential single-factor comparisons descending, then fewer changes",
        "candidates": candidates[:limit],
        "replicate_recommendations": repeats,
        "evaluation_context": context,
        "dispatch": False,
        "limitations": [
            "Candidate ranking measures comparison opportunity, not expected image quality.",
            "Evaluations are contextual evidence, not causal effects or votes to aggregate.",
            "Changes are relative to the source configuration, not an executable base-recipe patch.",
        ],
    }
