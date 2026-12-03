"""Run all three station scenarios and export their combined contract tables."""

import argparse
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from bubi.contracts.io import load_contract_table, save_contract_table
from bubi.routing.performance import default_workers
from bubi.scenarios import run_all_scenarios

REPO_ROOT = Path(__file__).resolve().parents[1]


def _progress_printer():
    last = None

    def show(stage: str, done: int, total: int) -> None:
        nonlocal last
        percent = round(100 * done / total)
        if (stage, percent) == last:
            return
        last = (stage, percent)
        print(
            f"\r{stage:<15} {percent:3d}%",
            end="\n" if done == total else "",
            file=sys.stderr,
            flush=True,
        )

    return show


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=REPO_ROOT / "config/default_config.yaml")
    parser.add_argument("--fixtures", action="store_true", help="use only the four sample inputs")
    parser.add_argument("--output-dir", type=Path, default=REPO_ROOT / "data/processed")
    args = parser.parse_args(argv)

    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    path_key = "fixtures_dir" if args.fixtures else "data_processed_dir"
    input_dir = REPO_ROOT / config["paths"][path_key]
    prefix = "sample_" if args.fixtures else ""
    inputs = {
        name: load_contract_table(name, input_dir / f"{prefix}{name}.parquet", validate=False)
        for name in ("stations", "station_candidates", "population", "edges")
    }
    tables = run_all_scenarios(
        config, **inputs, workers=default_workers(), progress=_progress_printer()
    )
    args.output_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output_dir) as scratch:
        staged = [
            save_contract_table(
                table,
                name,
                Path(scratch) / f"{name}.parquet",
                compression="zstd",
                compression_level=9,
            )
            for name, table in tables.items()
        ]
        for path in staged:
            path.replace(args.output_dir / path.name)
    for name, table in tables.items():
        print(f"{name}: {len(table)} rows")


if __name__ == "__main__":
    main()
