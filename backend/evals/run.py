"""Score the scheduling agent on the eval set with the real Claude API.

    cd backend
    ANTHROPIC_API_KEY=... uv run python -m evals.run            # all cases
    uv run python -m evals.run -k cancel --repeat 3              # filter, repeat
    uv run python -m evals.run --model claude-sonnet-5-5 --json out.json

Exits non-zero when the pass rate is below --min-pass (default 0.9), so it can gate CI.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from dataclasses import asdict, dataclass

import anthropic

from app.agent.agent import make_client
from app.config import get_settings
from evals.cases import CASES, Case
from evals.harness import run_case


@dataclass
class Outcome:
    case: str
    run: int
    passed: bool
    problems: list[str]
    reply: str
    tools: list[str]
    seconds: float


async def score(client, case: Case, run: int, model: str, effort: str) -> Outcome:
    started = time.perf_counter()
    try:
        t = await run_case(client, model, effort, case.turns, case.events, case.others, case.prefs)
        problems = case.check(t)
        reply, tools = t.reply, [name for name, _, _ in t.tool_calls]
    except anthropic.APIError as exc:
        problems, reply, tools = [f"API error: {exc}"], "", []
    return Outcome(
        case.name, run, not problems, problems, reply, tools, time.perf_counter() - started
    )


async def main() -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-k", help="only cases whose name or tag contains this")
    parser.add_argument("--repeat", type=int, default=1, help="runs per case")
    parser.add_argument("--model", default=settings.anthropic_model)
    parser.add_argument("--effort", default=settings.anthropic_effort)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--min-pass", type=float, default=0.9)
    parser.add_argument("--json", help="write every outcome to this file")
    args = parser.parse_args()

    cases = [c for c in CASES if not args.k or args.k in c.name or any(args.k in t for t in c.tags)]
    if not cases:
        print(f"No cases match {args.k!r}")
        return 2
    if not (settings.anthropic_api_key or os.environ.get("ANTHROPIC_API_KEY")):
        print("Evals call the real Claude API: set ANTHROPIC_API_KEY (in the env or .env).")
        return 2
    client = make_client(settings.anthropic_api_key)
    gate = asyncio.Semaphore(args.concurrency)

    async def limited(case: Case, run: int) -> Outcome:
        async with gate:
            return await score(client, case, run, args.model, args.effort)

    print(f"Running {len(cases)} cases x {args.repeat} on {args.model} (effort {args.effort})")
    outcomes = await asyncio.gather(*(limited(c, r) for c in cases for r in range(args.repeat)))

    width = max(len(c.name) for c in cases)
    for o in sorted(outcomes, key=lambda o: (o.case, o.run)):
        mark = "PASS" if o.passed else "FAIL"
        print(f"{mark}  {o.case:<{width}}  {o.seconds:5.1f}s  tools={','.join(o.tools) or '-'}")
        for p in o.problems:
            print(f"        - {p}")
        if not o.passed and o.reply:
            print(f"        reply: {o.reply[:160]!r}")

    passed = sum(o.passed for o in outcomes)
    rate = passed / len(outcomes)
    print(f"\n{passed}/{len(outcomes)} passed ({rate:.0%})")
    if args.json:
        with open(args.json, "w") as f:
            json.dump([asdict(o) for o in outcomes], f, indent=2)
    return 0 if rate >= args.min_pass else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
