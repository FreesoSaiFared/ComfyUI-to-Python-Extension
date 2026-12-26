"""Private, read-only static evidence gallery. No queue, network UI or evaluator calls."""

import hashlib
import itertools
import json
import re
import sqlite3
import tempfile
from pathlib import Path

from .ingest import CoordinatorReader, decode_png, digest_ref, MAX_BLOB
from .lineage import canonical_text, scalar_delta, artifact_id

from .evaluation_handoff import informed_assessments

EVIDENCE = re.compile(r"evidence:[0-9a-f]{64}")


def comparison(left, right):
    """Report exact recorded graph differences, never infer visual causes."""
    a = left.get("png", {}).get("metadata", {}).get("prompt")
    b = right.get("png", {}).get("metadata", {}).get("prompt")
    if not isinstance(a, dict) or not isinstance(b, dict):
        return {"kind": "missing_prompt_evidence"}
    try:
        return {"kind": "scalar_delta", "changes": scalar_delta(a, b)}
    except (ValueError, KeyError, TypeError):
        changes = []
        for node in sorted(set(a) | set(b)):
            if node not in a:
                changes.append({"node": node, "kind": "added", "after": b[node]})
            elif node not in b:
                changes.append({"node": node, "kind": "removed", "before": a[node]})
            elif canonical_text(a[node]) != canonical_text(b[node]):
                changes.append(
                    {
                        "node": node,
                        "kind": "changed",
                        "before": a[node],
                        "after": b[node],
                    }
                )
        return {"kind": "structural_or_nonscalar_difference", "changes": changes}


def build_gallery(db_path, output, local_files=None, reader=None):
    """Create a self-contained snapshot from verified evidence, atomically publish."""
    local_files = local_files or {}
    reader = reader or CoordinatorReader()
    output = Path(output).resolve()
    if output.exists():
        raise FileExistsError(output)
    db = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        rows = db.execute(
            "SELECT id,body FROM ingested_observations ORDER BY id LIMIT 65"
        ).fetchall()
        if len(rows) > 64:
            raise ValueError("Gallery snapshot limited to 64 observations")
        tasks = db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='evaluation_tasks'"
        ).fetchone()
        counts = {}
        assessments = {}
        if tasks:
            # Only aggregate counts; never export private blind-task mappings.
            counts = dict(
                db.execute("SELECT phase,count(*) FROM evaluation_tasks GROUP BY phase")
            )
            assessments = informed_assessments(db)
    finally:
        db.close()
    if not rows:
        raise ValueError("No ingested observations")
    if set(local_files) - {key for key, _ in rows}:
        raise ValueError("Unknown local evidence binding")
    records, items, copied = {}, [], set()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".gallery-", dir=output.parent) as temp:
        root = Path(temp) / "snapshot"
        (root / "images").mkdir(parents=True)
        (root / "evidence").mkdir()
        for key, body in rows:
            r = json.loads(body)
            if (
                not EVIDENCE.fullmatch(key)
                or key
                != "evidence:" + hashlib.sha256(canonical_text(r).encode()).hexdigest()
            ):
                raise ValueError("Evidence record identity mismatch")
            ref = artifact_id(r["artifact_id"])
            name = ref[4:] + ".png"
            if ref not in copied:
                if key in local_files:
                    with Path(local_files[key]).open("rb") as file:
                        raw = file.read(MAX_BLOB + 1)
                else:
                    if r["source"] != "coordinator_completed":
                        raise ValueError(
                            "Direct image requires explicit local file binding: " + key
                        )
                    raw = reader.blob(ref)
                if (
                    len(raw) > MAX_BLOB
                    or len(raw) != r["byte_count"]
                    or digest_ref(raw) != ref
                ):
                    raise ValueError("Image byte identity mismatch: " + key)
                (root / "images" / name).write_bytes(raw)
                copied.add(ref)
            raw = (root / "images" / name).read_bytes()
            if len(raw) != r["byte_count"] or decode_png(raw) != r["png"]:
                raise ValueError("PNG evidence mismatch: " + key)
            evidence_name = key.split(":")[1] + ".json"
            (root / "evidence" / evidence_name).write_text(
                json.dumps(r, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                encoding="utf-8",
            )
            records[key] = r
            items.append(
                {
                    "id": key,
                    "artifact": ref,
                    "image": "images/" + name,
                    "evidence": "evidence/" + evidence_name,
                    "source": r["source"],
                    "verification": r["verification"],
                    "job_id": r.get("job_id"),
                    "seed": r.get("seed"),
                    "dimensions": r["png"]["dimensions"],
                    "controls": r["control_status"],
                    "promotion": r["promotion_source"],
                }
            )
        pairs = {}
        for a, b in itertools.permutations(records, 2):
            # Exact Python integer handling: render comparison as text, not JS numbers.
            pairs[a + "|" + b] = json.dumps(
                comparison(records[a], records[b]),
                indent=2,
                ensure_ascii=False,
                allow_nan=False,
            )
        model = {
            "items": items,
            "comparisons": pairs,
            "evaluation_task_counts": counts,
            "informed_assessments": assessments,
        }
        payload = (
            json.dumps(model, ensure_ascii=True, allow_nan=False)
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("&", "\\u0026")
        )
        html = HTML.replace("__MODEL__", payload)
        (root / "index.html").write_text(html, encoding="utf-8")
        files = sorted(p for p in root.rglob("*") if p.is_file())
        (root / "MANIFEST.sha256").write_text(
            "".join(
                hashlib.sha256(p.read_bytes()).hexdigest()
                + "  "
                + p.relative_to(root).as_posix()
                + "\n"
                for p in files
            )
        )
        root.rename(output)
    return {
        "path": str(output / "index.html"),
        "observations": len(items),
        "unique_images": len(copied),
        "ordered_comparisons": len(pairs),
        "evaluation_task_counts": counts,
    }


HTML = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Superfluid | Experiment evidence</title><style>
:root{color-scheme:dark;--bg:#15191e;--panel:#20262d;--line:#3a4651;--text:#e2e8ec;--muted:#a9b5bf;--accent:#a9d8df}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,sans-serif}
main{max-width:1260px;margin:auto;padding:28px}header{border-bottom:1px solid var(--line);padding-bottom:18px;margin-bottom:24px}
h1{font-size:28px;letter-spacing:-.03em;margin:0}h2{font-size:19px;margin:0 0 12px}p{margin:6px 0;color:var(--muted)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px}
.card,.compare{background:var(--panel);border:1px solid var(--line);padding:14px;border-radius:4px;min-width:0}
.card img{width:100%;height:220px;object-fit:contain;background:#101316}
.card h3{margin:8px 0;font-size:15px}a{color:var(--accent)}button,select{background:#29343e;color:var(--text);border:1px solid var(--line);padding:8px;border-radius:3px;font:inherit}
button{cursor:pointer}button:focus-visible,select:focus-visible,a:focus-visible{outline:2px solid var(--accent)}
.controls{display:flex;gap:8px;flex-wrap:wrap;margin-top:8px}.pair{display:grid;grid-template-columns:1fr 1fr;gap:14px}
.pair img{width:100%;height:340px;object-fit:contain;background:#101316}label{display:block;color:var(--muted);margin-bottom:5px}
select{max-width:100%;width:100%}pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:480px;overflow:auto;background:#11161b;padding:12px;border:1px solid var(--line)}
textarea{width:100%;background:#11161b;color:var(--text);border:1px solid var(--line);padding:10px;font:inherit}code{overflow-wrap:anywhere;font-size:12px}section{margin-bottom:24px}@media(max-width:620px){main{padding:14px}.pair{grid-template-columns:1fr}.pair img{height:240px}}
</style></head><body><main><header><h1>Superfluid / Experiment evidence</h1>
<p>Private snapshot of observed images. Recorded differences are not causal findings. Runtime and model controls may be incomplete.</p><p id="count"></p></header>
<section><h2>Observed images</h2><div id="grid" class="grid"></div></section>
<section class="compare"><h2>Compare observations</h2><div class="pair">
<div><label for="left">A</label><select id="left"></select><img id="imageA" alt="Observation A"><p id="infoA"></p></div>
<div><label for="right">B</label><select id="right"></select><img id="imageB" alt="Observation B"><p id="infoB"></p></div></div>
<h2>Recorded parameter / graph differences</h2><p>Exact source records, including structural differences. No automatic dispatch or promotion.</p><pre id="delta" aria-live="polite"></pre>
<h2>Adversarial evaluation</h2><p>Prepare a private selection request; use a separate evaluator session with only the stripped A/B PNGs and prompt. Do not send this gallery to a blind evaluator.</p>
<label for="objective">Evaluation objective</label><textarea id="objective" rows="2" maxlength="4000">Compare composition, detail, visible defects and aesthetic coherence.</textarea>
<div class="controls"><button id="prepare" type="button">Prepare selection JSON</button></div>
<label for="selection">Selection request (copy to a JSON file)</label><textarea id="selection" readonly rows="6"></textarea>
<p>Completed informed assessments for this pair (individual judgments, no consensus score):</p><pre id="assessments"></pre></section>
</main><script id="model" type="application/json">__MODEL__</script><script>
"use strict";
const model=JSON.parse(document.getElementById("model").textContent);
const byId=id=>document.getElementById(id);
const create=(tag,text)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=text;return e};
const label=(r,i)=>"Observation "+(i+1)+" | "+r.dimensions.join(" x ")+" | "+(r.job_id?"managed":"direct");
const left=byId("left"),right=byId("right");
byId("count").textContent=model.items.length+" observations | evaluation tasks: "+JSON.stringify(model.evaluation_task_counts);
model.items.forEach((r,i)=>{
 const card=create("article");card.className="card";
 const img=create("img");img.src=r.image;img.alt=label(r,i);img.loading="lazy";card.append(img,create("h3",label(r,i)));
 card.append(create("p",r.source),create("p","Seed: "+(r.seed===null?"unknown / absent":r.seed)),create("p",r.controls),create("p",r.promotion));
 card.append(create("code",r.artifact));
 const links=create("div");links.className="controls";
 const raw=create("a","Evidence JSON");raw.href=r.evidence;links.append(raw);
 const full=create("a","Original PNG");full.href=r.image;links.append(full);
 for(const [side,sel] of [["A",left],["B",right]]){
   const b=create("button","Compare "+side);b.type="button";b.addEventListener("click",()=>{sel.value=r.id;refresh();});links.append(b);
   const opt=create("option",label(r,i));opt.value=r.id;sel.append(opt);
 }
 card.append(links);byId("grid").append(card);
});
function refresh(){
 const a=model.items.find(r=>r.id===left.value),b=model.items.find(r=>r.id===right.value);
 for(const [r,s] of [[a,"A"],[b,"B"]]){
  byId("image"+s).src=r.image;byId("info"+s).textContent=r.verification+" | "+r.controls;
 }
 byId("delta").textContent=a.id===b.id?"Select distinct observations.":model.comparisons[a.id+"|"+b.id];
 byId("assessments").textContent=model.informed_assessments[a.id+"|"+b.id]||"No informed assessments recorded.";
 byId("selection").value="";
 byId("prepare").disabled=a.artifact===b.artifact;
}
byId("prepare").addEventListener("click",()=>{
 const a=model.items.find(r=>r.id===left.value),b=model.items.find(r=>r.id===right.value);
 const objective=byId("objective").value.trim();
 if(a.artifact===b.artifact||!objective){byId("selection").value="Select distinct images and enter an objective.";return;}
 const identity=r=>({evidence_id:r.id,artifact_id:r.artifact});
 byId("selection").value=JSON.stringify({schema:"superfluid.evaluation-selection.v1",left:identity(a),right:identity(b),objective},null,2);
});
byId("objective").addEventListener("input",()=>{byId("selection").value="";});
left.selectedIndex=0;right.selectedIndex=Math.min(1,model.items.length-1);
left.addEventListener("change",refresh);right.addEventListener("change",refresh);refresh();
</script></body></html>"""
