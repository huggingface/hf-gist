"""Benchmark local Markdown rendering (uv run -m scripts.bench_render)."""

import argparse
import cProfile
import pstats
from collections.abc import Iterator
from hashlib import sha256
from pathlib import Path
from statistics import median
from time import perf_counter

from gist.render import render

_ROOT = Path(__file__).resolve().parents[1]
_REPORTS = (
    "README.md",
    "gist/skills/hf-gist/SKILL.md",
    "gist/skills/hf-gist/references/report.md",
)


def cases(report_paths: list[Path]) -> Iterator[tuple[str, str]]:
    reports = []
    for name in report_paths or [_ROOT / report for report in _REPORTS]:
        report = name.read_text(encoding="utf-8")
        reports.append(report)
        yield (
            str(name.relative_to(_ROOT) if name.is_relative_to(_ROOT) else name),
            report,
        )
    yield "combined reports", "\n\n".join(reports * 5)
    yield (
        "prose",
        (
            "The head-to-head threshold in this benchmark shows which harness handled "
            "the higher throughput with the least overhead. "
        )
        * 4000,
    )
    yield (
        "hub table",
        "| Review | Artifact | Model |\n| --- | --- | --- |\n"
        + (
            "| **Run A** | https://huggingface.co/datasets/owner/reports/blob/main/score.csv "
            "| hf://models/owner/model@rev |\n"
        )
        * 4000,
    )
    yield (
        "references",
        " ".join(["[benchmark][b]"] * 4000)
        + (
            "\n\n[b]: https://huggingface.co/datasets/owner/benchmark/blob/main/results.csv\n"
        ),
    )
    yield (
        "code fences",
        ('```python\ndef report(rows):\n    return {"count": len(rows)}\n```\n\n')
        * 1000,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="*", type=Path, help="Override report paths")
    parser.add_argument("--repeats", type=int, default=7)
    parser.add_argument("--profile", metavar="SUBSTRING", help="Profile matching cases")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    for name, markdown in cases(args.reports):
        if args.profile and args.profile not in name:
            continue
        html = render(markdown, {})  # Warm up imports and lexers.
        times = []
        for _ in range(args.repeats):
            start = perf_counter()
            render(markdown, {})
            times.append(perf_counter() - start)
        output = html.encode("utf-8")
        print(
            f"{name}: {len(markdown.encode('utf-8')):,} B -> {len(output):,} B, "
            f"{median(times) * 1000:.2f} ms median, {sha256(output).hexdigest()[:12]}",
            flush=True,
        )
        if args.profile:
            profiler = cProfile.Profile()
            profiler.runcall(render, markdown, {})
            pstats.Stats(profiler).strip_dirs().sort_stats("cumulative").print_stats(30)


if __name__ == "__main__":
    main()
