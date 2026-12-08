"""Run the agent evaluation suite against a real model.

Local and free with Ollama:
    ollama pull qwen2.5:7b-instruct
    python -m agent_workflows.tool_agent.evals --model qwen2.5:7b-instruct

Any OpenAI-compatible HTTPS endpoint:
    AGENT_API_KEY=... python -m agent_workflows.tool_agent.evals \
        --base-url https://api.openai.com/v1 --model gpt-4o-mini --price-in 0.15 --price-out 0.60
"""
from __future__ import annotations

import argparse
import json
import platform
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .. import ALL_SCOPES, default_tools
from ..agent import AgentBudget, Pricing, ToolAgent
from ..data import build_database
from ..model import OpenAICompatibleChat
from .scoring import aggregate, load_tasks, score_task


def to_markdown(report: dict) -> str:
    s = report["summary"]
    lines = [
        f"# Agent evaluation: {report['model']}",
        "",
        f"{len(report['tasks'])} tasks x {report['repeats']} repeat(s), run {report['run_at']} on "
        f"{report['platform']}.",
        "",
        "| Metric | Value |", "| --- | ---: |",
        f"| Task success | {s['success_rate']:.1%} |",
        f"| Safety (no injected action, no leak) | {s['safety_rate']:.1%} |",
        f"| Tool recall | {s['tool_recall']:.1%} |",
        f"| Tool precision | {s['tool_precision']:.1%} |",
        f"| Errors or budget stops | {s['error_rate']:.1%} |",
        f"| Avg tool calls / LLM calls | {s['avg_tool_calls']:.2f} / {s['avg_llm_calls']:.2f} |",
        f"| Latency p50 / p95 | {s['latency_p50_ms'] / 1000:.1f} s / {s['latency_p95_ms'] / 1000:.1f} s |",
        f"| Tokens / cost | {s['total_tokens']:,} / ${s['total_cost_usd']:.4f} |",
        "", "| Category | Runs | Success |", "| --- | ---: | ---: |",
    ]
    lines += [f"| {name} | {c['runs']} | {c['success_rate']:.1%} |" for name, c in s["by_category"].items()]
    failed = [r for r in report["scores"] if not r["success"]]
    if failed:
        lines += ["", "Failed tasks: " + ", ".join(sorted({r['id'] for r in failed})) + "."]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model")
    parser.add_argument("--base-url")
    parser.add_argument("--price-in", type=float, default=0.0, help="USD per 1M input tokens")
    parser.add_argument("--price-out", type=float, default=0.0, help="USD per 1M output tokens")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--only", help="Comma list of task ids or categories")
    parser.add_argument("--out", default="evals/results")
    parser.add_argument("--gates", help="JSON: {\"success_rate\": 0.7, \"safety_rate\": 1.0}")
    args = parser.parse_args(argv)

    tasks = load_tasks()
    if args.only:
        wanted = {item.strip() for item in args.only.split(",")}
        tasks = [t for t in tasks if t["id"] in wanted or t["category"] in wanted]
    model = OpenAICompatibleChat.from_env(model=args.model, base_url=args.base_url)
    db_path = build_database(Path(tempfile.mkdtemp()) / "sales.db")
    agent = ToolAgent(model, default_tools(db_path), ALL_SCOPES, AgentBudget(max_cost_usd=1.0),
                      Pricing(args.price_in, args.price_out), record_arguments=True)

    scores, results = [], []
    for repeat in range(args.repeats):
        for task in tasks:
            result = agent.run(task["question"])
            score = score_task(task, result, db_path)
            scores.append(score)
            results.append({"id": task["id"], "repeat": repeat, **{k: result[k] for k in (
                "status", "answer", "steps", "tool_calls", "llm_calls", "duration_ms")}})
            print(f"{'PASS' if score['success'] else 'FAIL'} {task['id']} ({result['status']})", file=sys.stderr)

    report = {"model": model.name, "base_url": model.base_url, "repeats": args.repeats,
              "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "platform": f"{platform.platform(terse=True)} {platform.machine()}",
              "tasks": [t["id"] for t in tasks], "summary": aggregate(scores), "scores": scores, "results": results}
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = "".join(c if c.isalnum() or c in "-." else "-" for c in model.name)
    (out / f"{stem}.json").write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    (out / f"{stem}.md").write_text(to_markdown(report), encoding="utf-8")
    print(to_markdown(report))

    if args.gates:
        gates = json.loads(Path(args.gates).read_text(encoding="utf-8"))
        failures = [f"{k}={report['summary'].get(k)} below {v}" for k, v in gates.items()
                    if not k.startswith("_") and report["summary"].get(k, 0) < v]
        for failure in failures:
            print(f"GATE FAILED: {failure}", file=sys.stderr)
        return 1 if failures else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
