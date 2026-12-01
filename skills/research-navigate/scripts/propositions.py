"""Check a proposition tree and turn it into a work agenda (see references/proposition-tree.md).

The tree (default research/propositions.json) splits the active thesis into
intermediate propositions, each a result on its own, until every leaf can be
settled by one locked protocol, one proof obligation or one implementation
task. A node's status is derived from analysis/claims.jsonl, never typed by
hand: supported when all its claims are supported, limited when some are
limited, refuted when one is contradicted, open otherwise. A parent does not
become supported because its children are; it needs its own composition claim.

Before a node is split or attacked, record whether earlier results of this
project, of earlier projects or of prior work can settle it (``reuse``):

  direct          a verified prior result settles the node; a claim citing it
                  and a condition-mapping record are required
  needs-argument  a prior result covers the node once a gap is closed; the
                  node gets a child with role "connection" for that gap
  model-change    reuse requires changing assumptions; needs a decision record
  analogy         a hint for routes or hypotheses; cannot support the node
  none            nothing reusable; ``coverage`` says what was searched, or
                  why searching cost more than settling the node directly

  propositions.py check  --project <dir>
  propositions.py agenda --project <dir> [--today YYYY-MM-DD] [--stale-days 14]

Structural checks only; they do not judge the science.
"""
import argparse
from datetime import date
import json
from pathlib import Path
import sys

KINDS = {"empirical", "theory", "engineering"}
RELATIONSHIPS = {"direct", "needs-argument", "model-change", "analogy", "none"}
ROUTE_STATUS = {"proposed", "active", "paused", "retired"}
STANDING = {"supported", "limited"}
READ_ENOUGH = {"full", "section"}


def _jsonl(path):
    if not path.is_file():
        return None
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def load(project, tree_path=None):
    """Read the tree, claims and literature, honouring STATE.json record_paths."""
    from check_records import record_paths
    project = Path(project)
    paths = record_paths(project)[0]
    tree = json.loads((Path(tree_path) if tree_path else paths["propositions"]).read_text(encoding="utf-8"))
    return tree, _jsonl(paths["claims"]), _jsonl(paths["literature"])


def node_status(node, claims_by_id):
    if node.get("retired"):
        return "retired"
    statuses = [claims_by_id.get(c, {}).get("status") for c in node.get("claim_ids") or []]
    if "contradicted" in statuses:
        return "refuted"
    if statuses and all(s == "supported" for s in statuses):
        return "supported"
    if statuses and all(s in STANDING for s in statuses):
        return "limited"
    return "open"


def _project_claim(project, ref):
    """Status of a claim in another project, from 'project:<dir>#<claim id>', or None."""
    from check_records import record_paths
    path, _, claim_id = ref.partition("#")
    base = Path(path) if Path(path).is_absolute() else Path(project) / path
    try:
        rows = _jsonl(record_paths(base)[0]["claims"]) or []
    except ValueError:
        return None
    return next((r.get("status") for r in rows if r.get("claim_id") == claim_id), None)


def _cycle(graph):
    state = {}

    def visit(node):
        state[node] = 1
        for nxt in graph.get(node, ()):
            if state.get(nxt) == 1 or (state.get(nxt) is None and visit(nxt)):
                return True
        state[node] = 2
        return False

    return any(state.get(n) is None and visit(n) for n in list(graph))


def _check_reuse(node, project, claims_by_id, literature, errors, warnings):
    nid, reuse = node["id"], node.get("reuse")
    if not isinstance(reuse, dict):
        return
    rel = reuse.get("relationship")
    if rel not in RELATIONSHIPS:
        errors.append(f"{nid}: reuse relationship must be one of {sorted(RELATIONSHIPS)}")
        return
    sources = reuse.get("sources") or []
    if rel == "none":
        if not str(reuse.get("coverage", "")).strip():
            errors.append(f"{nid}: reuse 'none' must say what was searched (coverage)")
        return
    if not sources:
        errors.append(f"{nid}: reuse '{rel}' needs sources")
    if rel in ("direct", "needs-argument") and not str(reuse.get("audit_ref", "")).strip():
        errors.append(f"{nid}: reuse '{rel}' needs audit_ref (the condition mapping)")
    lit = {row.get("id"): row for row in literature or []}
    for source in sources:
        kind, _, ref = str(source).partition(":")
        strict = rel in ("direct", "needs-argument")
        if kind == "lit":
            row = lit.get(ref)
            if row is None:
                errors.append(f"{nid}: source {source} is not in literature.jsonl")
            elif strict and (row.get("verified") != "resolved" or row.get("read_depth") not in READ_ENOUGH):
                errors.append(f"{nid}: {source} must be resolved and read at least at section depth")
        elif kind == "claim":
            status = claims_by_id.get(ref, {}).get("status")
            if status is None:
                errors.append(f"{nid}: source {source} is not in claims.jsonl")
            elif strict and status not in STANDING:
                errors.append(f"{nid}: source {source} is {status}")
        elif kind == "project":
            status = _project_claim(project, ref)
            if status is None:
                (errors if strict else warnings).append(f"{nid}: cannot read {source}; it can only be a hint")
            elif strict and status not in STANDING:
                errors.append(f"{nid}: source {source} is {status}")
        elif kind != "artifact" or not ref:
            errors.append(f"{nid}: source {source!r} must start with lit:, claim:, project: or artifact:")
    if rel == "direct":
        own = [claims_by_id.get(c, {}) for c in node.get("claim_ids") or []]
        cited = {s for c in own for s in c.get("source_ids") or []}
        missing = [s for s in sources if s.startswith("lit:") and s[4:] not in cited]
        if own and missing:
            errors.append(f"{nid}: its claims do not cite the reused sources {missing}")
    if rel == "analogy":
        for cid in node.get("claim_ids") or []:
            claim = claims_by_id.get(cid, {})
            if claim.get("status") in STANDING and not claim.get("run_ids"):
                errors.append(f"{nid}: an analogy cannot support the node (claim {cid} has no runs)")


def check(tree, claims, literature, project="."):
    """Return (errors, warnings, index) for a tree; index carries derived structure for the agenda."""
    errors, warnings = [], []
    if tree.get("schema_version") != 1:
        errors.append("schema_version must be 1")
    nodes, routes = {}, {}
    for node in tree.get("nodes") or []:
        nid = node.get("id")
        if not isinstance(nid, str) or not nid or nid in nodes:
            errors.append(f"missing or duplicate node id {nid!r}")
            continue
        nodes[nid] = node
    for route in tree.get("routes") or []:
        rid = route.get("id")
        if not isinstance(rid, str) or not rid or rid in routes:
            errors.append(f"missing or duplicate route id {rid!r}")
            continue
        routes[rid] = route
    claims_by_id = {c.get("claim_id"): c for c in claims or []}
    root = tree.get("root")
    if root not in nodes:
        errors.append("root must name a node")
    elif nodes[root].get("parent"):
        errors.append("the root has no parent")
    children = {nid: [] for nid in nodes}
    for nid, node in nodes.items():
        if not str(node.get("statement", "")).strip():
            errors.append(f"{nid}: statement missing")
        if node.get("kind") not in KINDS:
            errors.append(f"{nid}: kind must be one of {sorted(KINDS)}")
        if node.get("retired") and not str(node["retired"].get("reason", "") if isinstance(node["retired"], dict)
                                           else "").strip():
            errors.append(f"{nid}: a retired node needs a reason")
        parent = node.get("parent")
        if nid != root:
            if parent not in nodes:
                errors.append(f"{nid}: parent {parent!r} is not a node")
            else:
                children[parent].append(nid)
                route = routes.get(node.get("route"))
                if route is None or route.get("node") != parent:
                    errors.append(f"{nid}: route must be a route on its parent {parent}")
        for field in ("depends_on", "claim_ids"):
            if not isinstance(node.get(field, []), list):
                errors.append(f"{nid}: {field} must be a list")
                node[field] = []
        for dep in node.get("depends_on") or []:
            if dep not in nodes:
                errors.append(f"{nid}: depends on unknown node {dep}")
        if node.get("claim_ids") and claims is None:
            errors.append(f"{nid}: cites claims but analysis/claims.jsonl is missing")
        for cid in node.get("claim_ids") or []:
            if claims is not None and cid not in claims_by_id:
                errors.append(f"{nid}: unknown claim {cid}")
        _check_reuse(node, project, claims_by_id, literature, errors, warnings)
    if _cycle({n: [d for d in (nodes[n].get("depends_on") or []) if d in nodes] +
               ([nodes[n]["parent"]] if nodes[n].get("parent") in nodes else []) for n in nodes}):
        errors.append("parent and depends_on links contain a cycle")
    for rid, route in routes.items():
        status = route.get("status")
        if route.get("node") not in nodes:
            errors.append(f"{rid}: route node {route.get('node')!r} is not a node")
        if status not in ROUTE_STATUS:
            errors.append(f"{rid}: status must be one of {sorted(ROUTE_STATUS)}")
        if status == "active" and not (str(route.get("falsifier", "")).strip()
                                       and (route.get("budget") or route.get("deadline"))):
            errors.append(f"{rid}: an active route needs a falsifier and a budget or deadline")
        if status == "retired" and not str(route.get("retired_reason", "")).strip():
            errors.append(f"{rid}: a retired route needs retired_reason")
    status = {nid: node_status(node, claims_by_id) for nid, node in nodes.items()}
    for nid, node in nodes.items():
        live_kids = [k for k in children[nid] if status[k] != "retired"]
        if node.get("tractable") and live_kids:
            errors.append(f"{nid}: a tractable node may not be split")
        if live_kids and not node.get("reuse"):
            errors.append(f"{nid}: split before checking reuse")
        rel = (node.get("reuse") or {}).get("relationship")
        if rel == "needs-argument" and status[nid] != "retired" and not any(
                nodes[k].get("role") == "connection" for k in live_kids):
            errors.append(f"{nid}: reuse 'needs-argument' needs a child with role 'connection'")
        if status[nid] in STANDING and not node.get("reuse"):
            warnings.append(f"{nid}: settled without a recorded reuse check")
    return errors, warnings, {"nodes": nodes, "routes": routes, "children": children, "status": status}


def _active(nid, nodes, routes, memo):
    if nid not in memo:
        node = nodes[nid]
        if node.get("retired"):
            memo[nid] = False
        elif not node.get("parent"):
            memo[nid] = True
        else:
            route = routes.get(node.get("route"), {})
            memo[nid] = route.get("status") == "active" and _active(node["parent"], nodes, routes, memo)
    return memo[nid]


def agenda(tree, index, today=None, stale_days=14):
    nodes, routes, children, status = index["nodes"], index["routes"], index["children"], index["status"]
    memo = {}
    live = [n for n in nodes if _active(n, nodes, routes, memo)]
    dependents = {n: set() for n in nodes}
    for n in nodes:
        for dep in nodes[n].get("depends_on") or []:
            if dep in dependents:
                dependents[dep].add(n)

    def unblocks(nid):
        seen, stack = set(), [nid]
        while stack:
            cur = stack.pop()
            nxt = set(dependents.get(cur, ())) | ({nodes[cur]["parent"]} if nodes[cur].get("parent") else set())
            for item in nxt - seen:
                if status.get(item) == "open":
                    seen.add(item)
                    stack.append(item)
        return len(seen)

    def entry(nid, **extra):
        return dict(node=nid, statement=nodes[nid].get("statement"), unblocks=unblocks(nid), **extra)

    items = {k: [] for k in ("resplit", "decision_needed", "reuse_unchecked", "ready_to_compose", "reuse_to_record",
                             "ready_leaves", "too_big", "blocked", "routes_proposed", "reusable_from_retired",
                             "route_health", "contribution_check", "reanchor")}
    current = tree.get("thesis_version")
    root = tree.get("root")
    for nid in live:
        node, reuse = nodes[nid], nodes[nid].get("reuse") or {}
        rel = reuse.get("relationship")
        node_routes = [r for r in routes.values() if r.get("node") == nid]
        if current and node.get("anchored", current) != current:
            items["reanchor"].append(entry(nid, anchored=node.get("anchored")))
        if rel == "direct" and (nid == root or nodes[nid].get("parent") == root):
            items["contribution_check"].append(entry(nid, sources=reuse.get("sources")))
        for route in node_routes:
            kids = [k for k in children[nid] if nodes[k].get("route") == route["id"]]
            if route.get("status") == "active" and any(status[k] == "refuted" for k in kids):
                items["resplit"].append(entry(nid, route=route["id"],
                                              refuted=[k for k in kids if status[k] == "refuted"]))
            if route.get("status") == "proposed":
                items["routes_proposed"].append(entry(nid, route=route["id"], falsifier=route.get("falsifier")))
            if route.get("status") == "retired":
                kept = [k for k in kids if status[k] in STANDING]
                if kept and status[nid] == "open":
                    items["reusable_from_retired"].append(entry(nid, route=route["id"], settled=kept))
            if route.get("status") == "active" and today:
                deadline, progress = route.get("deadline"), route.get("last_progress")
                if deadline and date.fromisoformat(deadline) < today:
                    items["route_health"].append(entry(nid, route=route["id"], issue="past deadline"))
                elif progress and (today - date.fromisoformat(progress)).days > stale_days:
                    items["route_health"].append(entry(nid, route=route["id"], issue=f"no progress since {progress}"))
        if status[nid] != "open":
            continue
        if rel == "model-change" and not reuse.get("decision_ref"):
            items["decision_needed"].append(entry(nid))
        if not reuse:
            items["reuse_unchecked"].append(entry(nid))
            continue
        waiting = [d for d in node.get("depends_on") or [] if status.get(d) not in STANDING]
        active_kids = [k for k in children[nid] if _active(k, nodes, routes, memo)]
        if active_kids and not all(status[k] in STANDING for k in active_kids):
            continue
        if waiting:
            items["blocked"].append(entry(nid, waiting_for=waiting))
        elif active_kids:
            items["ready_to_compose"].append(entry(nid, children=active_kids))
        elif rel == "direct":
            items["reuse_to_record"].append(entry(nid, sources=reuse.get("sources")))
        elif node.get("tractable"):
            items["ready_leaves"].append(entry(nid, kind=node.get("kind")))
        elif not any(r.get("status") == "proposed" for r in node_routes):
            items["too_big"].append(entry(nid))
    for key in items:
        items[key].sort(key=lambda e: (-e["unblocks"], e["node"]))
    order = ("resplit", "decision_needed", "reuse_unchecked", "ready_to_compose", "reuse_to_record",
             "ready_leaves", "too_big")
    first = next(((k, items[k][0]) for k in order if items[k]), None)
    root_status = status.get(root)
    return {"thesis_version": current, "root_status": root_status,
            "next": {"item": first[0], **first[1]} if first else None, "agenda": items,
            "note": ("A refuted root means the thesis failed as stated: route to research-focus and "
                     "research-analyze to stop or reframe." if root_status == "refuted" else None)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "agenda"):
        p = sub.add_parser(name)
        p.add_argument("--project", type=Path, required=True)
        p.add_argument("--tree", type=Path, help="default: STATE.json record_paths, else research/propositions.json")
        if name == "agenda":
            p.add_argument("--today", type=date.fromisoformat)
            p.add_argument("--stale-days", type=int, default=14)
    args = parser.parse_args(argv)
    try:
        tree, claims, literature = load(args.project, args.tree)
        errors, warnings, index = check(tree, claims, literature, args.project)
        result = {"passed": not errors, "errors": errors, "warnings": warnings}
        if args.command == "agenda" and not errors:
            result.update(agenda(tree, index, args.today, args.stale_days))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(json.dumps({"error": str(exc)}))
        return 2
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
