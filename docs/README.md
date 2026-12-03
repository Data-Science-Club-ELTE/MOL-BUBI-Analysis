# Documentation map

Where each kind of document lives.

| Folder | Contents |
| --- | --- |
| [decisions/](decisions/) | One file per choice: the decision, the alternatives, the evidence. |
| [specs/](specs/) | Rules and requirements the code implements today. |
| [plans/](plans/) | Intended work: things not built, or not yet delivered. |
| [reports/](reports/) | Outputs: generated reports, measurement reports, milestone reports. |
| [reports/evidence-evaluation-report/](reports/evidence-evaluation-report/) | Screenshots embedded by the evaluation report. |
| [reference/](reference/) | Lookup material tied to the current repository state: schemas, sources, operations, methodology. |
| [issues/](issues/) | Local issue plan files, kept as working notes. |

## Conventions

- Decisions record a choice once. If the choice changes, edit the file and say when and why.
- Generated reports are not edited by hand:
  - [technical_report.md](reports/technical_report.md) and [quality_report_final.md](reports/quality_report_final.md) come from `scripts/technical_report.py`.
  - [traceability_report.md](reports/traceability_report.md) comes from `scripts/generate_traceability_report.py`, or `make traceability-report`.
  - [quality_report_week2.md](reports/quality_report_week2.md) comes from `scripts/quality_report_week2.py`.
- [evaluation_report.md](reports/evaluation_report.md) is written by hand, but its tables must match `scripts/compute_evaluation_metrics.py`; a test enforces that.
- Paths in this repository are written relative to the repository root, so a moved file means a path update in code, scripts, tests and READMEs.
