"""Choose a representative sample of Tableau models and write it to ``.input/models.txt``.

The ontology is grown from this sample only, the way hive_ontology was grown
from a sample of the Hive models. The choice is deterministic and makes no LLM call:

1. Drop noise: test/dev/copy/temp/deprecated/wip datasources, models with fewer than
   ``--min-metrics`` business metrics (``Number of Records`` and ratio
   ``_numerator``/``_denominator`` helpers do not count), and exact copies (the
   same ``view.sql``; the copy with the most metrics is kept).
2. Keep at most one model per set of Hive tables read (the one with the most metrics).
3. Score each metric by its signature (type, agg, expression, filter; or the
   ratio's numerator, denominator, filter). A metric is novel when hive_ontology
   has not seen it: the model reads no Hive table hive_ontology was built from,
   or that Hive model has no metric of the same name. Novel signatures weigh
   1.0, the rest ``--known-weight``.
4. Pick one model per Tableau project first (the one that adds the most), then
   fill up to ``--budget`` greedily with the model that adds the most unseen
   signature weight, at most ``--per-project`` models per project.

Usage:
    uv run python examples/data-governance/tableau_ontology/select_models.py
    uv run python examples/data-governance/tableau_ontology/select_models.py --budget 80
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml
from job import JOB_ROOT, _hive_ontology_dir, _repo

HELPER = re.compile(r"(^number_of_records$)|(_numerator$)|(_denominator$)")
NOISE = re.compile(
    r"(^|[_/])(test|dev|sandbox|copy|temp|tmp|backup|old|deprecated|wip|archive)\d*($|[_/])"
)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Choose a representative Tableau sample.")
    parser.add_argument("--budget", type=int, default=60, help="Models to choose.")
    parser.add_argument("--per-project", type=int, default=6, help="Most models per project.")
    parser.add_argument("--min-metrics", type=int, default=2, help="Fewest business metrics.")
    parser.add_argument("--known-weight", type=float, default=0.3, help="Weight of seen metrics.")
    parser.add_argument("--output", default=str(JOB_ROOT / ".input" / "models.txt"))
    args = parser.parse_args(argv)

    repo = _repo()
    models = _load(repo, _hive_metrics(_hive_ontology_dir() / "root_member_assign.json"))
    pool, dropped = _filter(models, args.min_metrics)
    chosen = _choose(pool, args.budget, args.per_project, args.known_weight)
    _write(Path(args.output), chosen, models, pool, dropped, args)
    print(f"{len(models)} models, {len(pool)} candidates, {len(chosen)} chosen -> {args.output}")


def _hive_metrics(path: Path) -> dict[str, set[str]]:
    """hive_ontology model name -> its metric names."""
    payload = json.loads(path.read_text(encoding="utf-8"))
    return {
        str(m["model"]): {str(x.get("metric", "")) for x in m.get("metrics") or []}
        for m in payload.get("models") or []
    }


def _load(repo: Path, hive: dict[str, set[str]]) -> dict[str, dict[str, Any]]:
    root = repo / "semantic_layer" / "models" / "tableau"
    catalogs = repo / "semantic_layer" / "prompts" / "src" / "tableau"
    models = {}
    for yml in sorted(root.rglob("*.yml")):
        if not yml.with_suffix(".sql").is_file():
            continue
        rel = str(yml.relative_to(root))[: -len(".yml")]
        model = (yaml.safe_load(yml.read_text(encoding="utf-8")) or {})["models"][0]
        tables = [
            str(t).removeprefix("hive.")
            for t in ((model.get("config") or {}).get("meta") or {})
            .get("tableau", {})
            .get("physical_tables")
            or []
        ]
        seen = set()
        for table in tables:
            schema, _, base = table.partition(".")
            seen |= hive.get(base, set()) | hive.get(f"{schema}__{base}", set())
        metrics = [m for m in model.get("metrics") or [] if not HELPER.search(str(m.get("name")))]
        catalog = catalogs / f"{rel}.json"
        view = ""
        if catalog.is_file():
            view = (json.loads(catalog.read_text(encoding="utf-8")).get("view") or {}).get(
                "sql"
            ) or ""
        reads_known = any(
            t.partition(".")[2] in hive or t.replace(".", "__") in hive for t in tables
        )
        models[rel] = {
            "project": rel.split("/")[0],
            "tables": tuple(sorted(tables)),
            "view": hashlib.sha256(view.encode()).hexdigest() if view.strip() else rel,
            "signatures": {
                _signature(m): (not reads_known or str(m["name"]) not in seen) for m in metrics
            },
            "metrics": len(metrics),
        }
    return models


def _signature(metric: dict) -> tuple:
    def norm(value: Any) -> str:
        return " ".join(str(value or "").lower().split())

    kind = metric.get("type", "simple")
    if kind == "ratio":
        return (
            "ratio",
            norm(metric.get("numerator")),
            norm(metric.get("denominator")),
            norm(metric.get("filter")),
        )
    if kind == "simple":
        return (
            "simple",
            norm(metric.get("agg")),
            norm(metric.get("expr")),
            norm(metric.get("filter")),
        )
    return (kind, norm(metric.get("expr") or metric.get("type_params") or metric.get("metrics")))


def _filter(models: dict, min_metrics: int) -> tuple[dict, dict[str, list[str]]]:
    dropped: dict[str, list[str]] = defaultdict(list)
    alive = {}
    for rel, m in models.items():
        if NOISE.search(rel):
            dropped["test/dev/copy/temp/deprecated/wip"].append(rel)
        elif m["metrics"] < min_metrics:
            dropped[f"fewer than {min_metrics} business metrics"].append(rel)
        else:
            alive[rel] = m
    for key, label in (
        ("view", "same view.sql as a kept model"),
        ("tables", "same Hive tables as a kept model"),
    ):
        best: dict[Any, str] = {}
        for rel, m in alive.items():
            current = best.get(m[key])
            if current is None or (m["metrics"], current) > (alive[current]["metrics"], rel):
                best[m[key]] = rel
        keep = set(best.values())
        for rel in sorted(set(alive) - keep):
            dropped[label].append(rel)
        alive = {rel: alive[rel] for rel in alive if rel in keep}
    return alive, dropped


def _choose(pool: dict, budget: int, per_project: int, known_weight: float) -> list[dict[str, Any]]:
    covered: set[tuple] = set()
    counts: dict[str, int] = defaultdict(int)
    chosen: list[dict[str, Any]] = []

    def gain(rel: str) -> tuple[float, int, int]:
        new = {s: novel for s, novel in pool[rel]["signatures"].items() if s not in covered}
        novel = sum(new.values())
        return novel + known_weight * (len(new) - novel), len(new), novel

    def take(rel: str, reason: str) -> None:
        score, added, novel = gain(rel)
        chosen.append({"rel": rel, "reason": reason, "added": added, "novel": novel})
        covered.update(pool[rel]["signatures"])
        counts[pool[rel]["project"]] += 1

    projects = sorted({m["project"] for m in pool.values()})
    while len(chosen) < budget:
        missing = [p for p in projects if counts[p] == 0]
        if missing:
            options = [
                r
                for r in pool
                if pool[r]["project"] in missing and r not in {c["rel"] for c in chosen}
            ]
            reason = "first of its project"
        else:
            options = [
                r
                for r in pool
                if counts[pool[r]["project"]] < per_project and r not in {c["rel"] for c in chosen}
            ]
            reason = "adds the most unseen metrics"
        if not options:
            break
        best = max(options, key=lambda r: (gain(r)[0], r))
        if gain(best)[0] == 0 and not missing:
            break
        take(best, reason)
    return chosen


def _write(path: Path, chosen: list, models: dict, pool: dict, dropped: dict, args) -> None:
    signatures = set().union(*(m["signatures"] for m in models.values()))
    covered = set().union(*(pool[c["rel"]]["signatures"] for c in chosen)) if chosen else set()
    lines = [
        "# Tableau models to place in the metric ontology.",
        "# One <project>/<workbook>/<stem> per line, relative to",
        '# <repo>/semantic_layer/models/tableau. "*" alone selects every model.',
        "#",
        f"# Representative sample written by select_models.py (budget {args.budget},",
        f"# at most {args.per_project} per project, min {args.min_metrics} business metrics,",
        f"# known-metric weight {args.known_weight}). {len(chosen)} of {len(models)} models;",
        f"# they cover {len(covered)} of {len(signatures)} distinct metric signatures.",
        "# Dropped before choosing: "
        + "; ".join(f"{len(v)} {k}" for k, v in sorted(dropped.items()))
        + ".",
        "#",
        "# <model>  # project | why chosen | signatures added (novel to hive_ontology)",
    ]
    for c in chosen:
        project = pool[c["rel"]]["project"]
        lines.append(f"{c['rel']}  # {project} | {c['reason']} | {c['added']} ({c['novel']})")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
