r"""Write docs/reports/traceability_report.md: recompute top corridors and selected stations (#56).

Run from the repository root after `make install`:

    make traceability-report

Without make: `.venv/bin/python scripts/generate_traceability_report.py`
(Windows: `.venv\Scripts\python.exe scripts/generate_traceability_report.py`).

Inputs come from data/processed when it holds edge_scores, corridors, edges and
station_candidates; otherwise every table comes from tests/fixtures (synthetic demo
data, D5). N and the station spacing are read from the config file.
"""

import argparse
from pathlib import Path

import yaml

from bubi.profiling.profiler import generate_traceability_report, load_traceability_inputs
from bubi.scenarios.runner import DEFAULT_TOP_K


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--processed-dir", type=Path, default=Path("data/processed"))
    parser.add_argument("--fixtures-dir", type=Path, default=Path("tests/fixtures"))
    parser.add_argument("--config", type=Path, default=Path("config/default_config.yaml"))
    parser.add_argument("--top-k", type=int, default=DEFAULT_TOP_K)
    parser.add_argument("--out", type=Path, default=Path("docs/reports/traceability_report.md"))
    args = parser.parse_args()

    scoring = yaml.safe_load(args.config.read_text(encoding="utf-8"))["station_scoring"]
    inputs = load_traceability_inputs(args.processed_dir, args.fixtures_dir)
    report = generate_traceability_report(
        inputs,
        top_k=args.top_k,
        n_stations=int(scoring["candidate_n"]),
        min_spacing_m=float(scoring["min_spacing_m"]),
    )

    args.out.parent.mkdir(parents=True, exist_ok=True)
    # Fixed line endings keep the committed report byte-identical on every platform.
    args.out.write_text(report["markdown"], encoding="utf-8", newline="\n")
    print(
        f"Source: {inputs.source}; top corridors: {len(report['corridors'])}; "
        f"selected stations: {len(report['stations'])}; "
        f"mismatches: {len(report['mismatches'])}; gaps: {len(report['gaps'])}"
    )
    print(f"Saved to {args.out}")


if __name__ == "__main__":
    main()
