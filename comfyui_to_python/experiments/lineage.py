"""Immutable experiment configurations, observations and comparison edges."""

import copy
import hashlib
import itertools
import json
import re
import sqlite3
from pathlib import Path

from ..generator.parameter_patch import canonical_digest

ART = re.compile(r"art:[0-9a-f]{64}")
SHA = re.compile(r"[0-9a-f]{64}")


def canonical_text(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def artifact_id(value):
    if not isinstance(value, str) or not ART.fullmatch(value):
        raise ValueError("Expected complete art:<sha256>")
    return value


def scalar_delta(before, after):
    """Fail closed on any structural or nonscalar changes."""
    if set(before) != set(after):
        raise ValueError("Node topology differs")
    changes = []
    for node in sorted(before):
        a, b = before[node], after[node]
        if {k: v for k, v in a.items() if k != "inputs"} != {
            k: v for k, v in b.items() if k != "inputs"
        }:
            raise ValueError("Node class or metadata differs")
        if set(a["inputs"]) != set(b["inputs"]):
            raise ValueError("Input topology differs")
        for key in sorted(a["inputs"]):
            x, y = a["inputs"][key], b["inputs"][key]
            if canonical_text(x) == canonical_text(y):
                continue
            if type(x) not in (str, int, float, bool) or type(x) is not type(y):
                raise ValueError("Non-scalar or type-changing difference")
            changes.append({"node": node, "input": key, "before": x, "after": y})
    return changes


def configuration(recipe_sha256, prompt, controls):
    """Controls are an explicit comparison stratum, not inferred equivalence."""
    if not isinstance(recipe_sha256, str) or not SHA.fullmatch(recipe_sha256):
        raise ValueError("Invalid recipe digest")
    if not isinstance(prompt, dict) or not prompt:
        raise ValueError("Missing API graph")
    for node, data in prompt.items():
        if (
            not isinstance(node, str)
            or not isinstance(data, dict)
            or not isinstance(data.get("class_type"), str)
            or not isinstance(data.get("inputs"), dict)
        ):
            raise ValueError("Invalid API graph")
    required = {
        "runtime_ref",
        "asset_refs",
        "input_artifacts",
        "selection",
        "seed_policy",
    }
    if not isinstance(controls, dict) or set(controls) != required:
        raise ValueError(
            "Explicit runtime/assets/inputs/selection/seed controls required"
        )
    artifact_id(controls["runtime_ref"])
    for key in ("asset_refs", "input_artifacts"):
        if not isinstance(controls[key], dict):
            raise ValueError("Named content-addressed bindings required")
        for name, ref in controls[key].items():
            if not isinstance(name, str) or not name:
                raise ValueError("Invalid binding name")
            artifact_id(ref)
    selection = controls["selection"]
    if (
        not isinstance(selection, dict)
        or set(selection) != {"node_id", "batch_index"}
        or selection["node_id"] not in prompt
        or type(selection["batch_index"]) is not int
        or selection["batch_index"] < 0
    ):
        raise ValueError("Invalid output selection")
    if controls["seed_policy"] != "fixed":
        raise ValueError("Controlled comparison requires fixed seed policy")
    record = {
        "schema": "superfluid.experiment-config.v1",
        "recipe_sha256": recipe_sha256,
        "api_prompt": copy.deepcopy(prompt),
        "controls": copy.deepcopy(controls),
    }
    return {"id": "cfg:" + canonical_digest(record), **record}


def compare(a, b):
    if a["recipe_sha256"] != b["recipe_sha256"] or canonical_text(
        a["controls"]
    ) != canonical_text(b["controls"]):
        raise ValueError("Different comparison strata")
    return scalar_delta(a["api_prompt"], b["api_prompt"])


class Lineage:
    """SQLite adjacency store. No worker, queue, or automatic execution."""

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS configs(id TEXT PRIMARY KEY, body TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS observations(id TEXT PRIMARY KEY, config_id TEXT NOT NULL REFERENCES configs(id), artifact_id TEXT NOT NULL, body TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS obs_config ON observations(config_id);
        CREATE INDEX IF NOT EXISTS obs_artifact ON observations(artifact_id);
        CREATE TABLE IF NOT EXISTS comparisons(src TEXT NOT NULL REFERENCES configs(id), dst TEXT NOT NULL REFERENCES configs(id), body TEXT NOT NULL, PRIMARY KEY(src,dst));
        CREATE TABLE IF NOT EXISTS derivations(parent TEXT NOT NULL REFERENCES observations(id), child TEXT NOT NULL REFERENCES observations(id), evidence_ref TEXT NOT NULL, PRIMARY KEY(parent,child));
        """)

    def close(self):
        self.db.close()

    def add_config(self, recipe_sha256, prompt, controls):
        record = configuration(recipe_sha256, prompt, controls)
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO configs VALUES (?,?)",
                (record["id"], canonical_text(record)),
            )
        return record["id"]

    def get(self, config_id):
        row = self.db.execute(
            "SELECT body FROM configs WHERE id=?", (config_id,)
        ).fetchone()
        if row is None:
            raise KeyError(config_id)
        return json.loads(row["body"])

    def observations(self, config_id):
        return [
            json.loads(row["body"])
            for row in self.db.execute(
                "SELECT body FROM observations WHERE config_id=? ORDER BY id",
                (config_id,),
            )
        ]

    def observe(self, config_id, path, evidence_ref, execution_id, iteration=0):
        """Hash actual local bytes; evidence_ref binds a separately staged receipt."""
        self.get(config_id)
        artifact_id(evidence_ref)
        if (
            not isinstance(execution_id, str)
            or not execution_id
            or type(iteration) is not int
            or iteration < 0
        ):
            raise ValueError("Invalid execution coordinates")
        digest = hashlib.sha256()
        size = 0
        with Path(path).open("rb") as file:
            for block in iter(lambda: file.read(1024 * 1024), b""):
                digest.update(block)
                size += len(block)
        record = {
            "schema": "superfluid.experiment-observation.v1",
            "config_id": config_id,
            "artifact_id": "art:" + digest.hexdigest(),
            "byte_count": size,
            "evidence_ref": evidence_ref,
            "execution_id": execution_id,
            "iteration": iteration,
            "verification": "local_bytes_verified",
        }
        obs_id = "obs:" + canonical_digest(record)
        record["id"] = obs_id
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO observations VALUES (?,?,?,?)",
                (obs_id, config_id, record["artifact_id"], canonical_text(record)),
            )
        return record

    def link(self, source, target):
        changes = compare(self.get(source), self.get(target))
        if not changes:
            raise ValueError("No parameter difference")
        edge = {
            "kind": "parameter_difference",
            "source": source,
            "target": target,
            "changes": changes,
        }
        with self.db:
            self.db.execute(
                "INSERT OR IGNORE INTO comparisons VALUES (?,?,?)",
                (source, target, canonical_text(edge)),
            )
        return edge

    def derive(self, parent, child, evidence_ref):
        """Explicit observed parent relation; comparison edges never imply derivation."""
        artifact_id(evidence_ref)
        if parent == child:
            raise ValueError("Self derivation")
        with self.db:
            cycle = self.db.execute(
                """
                WITH RECURSIVE descendants(id) AS (
                    SELECT child FROM derivations WHERE parent=?
                    UNION SELECT d.child FROM derivations d JOIN descendants x ON d.parent=x.id
                ) SELECT 1 FROM descendants WHERE id=?
            """,
                (child, parent),
            ).fetchone()
            if cycle:
                raise ValueError("Cyclic derivation")
            old = self.db.execute(
                "SELECT evidence_ref FROM derivations WHERE parent=? AND child=?",
                (parent, child),
            ).fetchone()
            if old and old[0] != evidence_ref:
                raise ValueError("Conflicting immutable derivation")
            self.db.execute(
                "INSERT OR IGNORE INTO derivations VALUES (?,?,?)",
                (parent, child, evidence_ref),
            )

    def missing_intermediates(self, source, target, limit=32):
        """Propose bounded subsets of observed endpoint changes; no quality claims."""
        if type(limit) is not int or not 1 <= limit <= 256:
            raise ValueError("Limit must be 1..256")
        a, b = self.get(source), self.get(target)
        if not self.observations(source) or not self.observations(target):
            raise ValueError("Observed comparison endpoints required")
        delta = compare(a, b)
        if len(delta) < 2:
            return []
        if len(delta) > 12:
            raise ValueError("Too many changed parameters; narrow comparison")
        result = []
        # Single changes first, then increasingly complex interactions.
        for count in range(1, len(delta)):
            for subset in itertools.combinations(delta, count):
                graph = copy.deepcopy(a["api_prompt"])
                for change in subset:
                    graph[change["node"]]["inputs"][change["input"]] = change["after"]
                candidate = configuration(a["recipe_sha256"], graph, a["controls"])
                if self.observations(candidate["id"]):
                    continue
                config_id = self.add_config(a["recipe_sha256"], graph, a["controls"])
                self.link(source, config_id)
                self.link(config_id, target)
                result.append(
                    {
                        "config_id": config_id,
                        "status": "unobserved",
                        "changes": list(subset),
                        "reason": "isolate parameter effects between observed endpoints",
                    }
                )
                if len(result) == limit:
                    return result
        return result

    def graph(self):
        return {
            "configurations": [
                {
                    "id": row["id"],
                    "status": "observed" if row["n"] else "unobserved",
                    "observation_count": row["n"],
                    "configuration": json.loads(row["body"]),
                }
                for row in self.db.execute(
                    "SELECT c.id,c.body,count(o.id) AS n FROM configs c LEFT JOIN observations o ON c.id=o.config_id GROUP BY c.id ORDER BY c.id"
                )
            ],
            "observations": [
                json.loads(row["body"])
                for row in self.db.execute("SELECT body FROM observations ORDER BY id")
            ],
            "comparisons": [
                json.loads(row["body"])
                for row in self.db.execute(
                    "SELECT body FROM comparisons ORDER BY src,dst"
                )
            ],
            "derivations": [
                dict(row)
                for row in self.db.execute(
                    "SELECT * FROM derivations ORDER BY parent,child"
                )
            ],
        }
