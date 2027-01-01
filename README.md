# Ghost Data Still Exists — deletion audit agent

A historical HackerRank Orchestrate (October 2026) project that reviews deletion-request evidence and produces a structured audit decision. It **does not delete or modify real customer records**. It reads the supplied challenge dataset and proposes remediation and verification steps.

## What it does

- Resolves request identities and examines available database snapshots, logs, documents and event records.
- Classifies requests as `COMPLETE`, `INCOMPLETE` or `NOT_APPLICABLE` under the competition's policy contract.
- Produces ordered, evidence-linked remediation and verification steps in the required CSV schema.
- Supports deterministic local/cache-based inference, with optional configured model providers.

## Quick start (isolated local copy)

Requires Python 3.10+ (the original submission records Python 3.12). Use a fresh virtual environment in a disposable working copy.

```sh
python -m venv .venv
# Activate .venv for your shell, then:
python -m pip install pandas pytest pymupdf pydantic Pillow
python code/main.py --dataset-dir dataset --output-csv local-output.csv --workers 1
python code/evaluation/validate_output.py local-output.csv
```

Run the original fixture and regression suite:

```sh
python -m pytest code/tests/test_audit.py
```

The evaluation script is `python code/evaluation/evaluate.py`. The packaging pipeline is `python package_and_verify.py`; it regenerates challenge artifacts, so use only a disposable copy when reproducing the historical submission.

## Read the code

| Location | Responsibility |
|---|---|
| `code/main.py` | CLI and batch processing |
| `code/evidence_loader.py` | Evidence parsing and indexing |
| `code/identity.py`, `code/policy_engine.py` | Identity resolution and policy logic |
| `code/auditor.py`, `code/emitter.py` | Audit decisions and output formatting |
| `code/tests/`, `code/evaluation/` | Fixture tests and challenge validation |

## Limits and evidence

The dataset and supplied sample labels are part of a contest, not independent production verification. Missing or malformed evidence may be skipped by the historical parser; a COMPLETE competition result is not a real-world compliance certification. Model/provider use depends on configuration and availability; don't transmit sensitive evidence to an external API without approval. Use only the included challenge data for reproducibility.

Historical competition contract: [problem_statement.md](problem_statement.md). Original participant-facing README: [CHALLENGE_README.md](CHALLENGE_README.md). Implementation-specific historical results and trade-offs: [code/README.md](code/README.md). Original contest outputs, dataset, code.zip, and evaluation records are preserved.

### Post-contest coverage preflight (separate from the submission)

Run `python code/post_contest_coverage.py --dataset-dir /path/to/synthetic-dataset` to inspect manifest coverage without changing the dataset, submitted CSV, cached outputs, logs or packaged code. Add `--include-cases` to examine each request's as-of window and the activity index separately. The report uses safe source and case identifiers, counts, and bounded diagnostic codes rather than raw data or paths. Missing, unsupported, malformed, duplicated, or empty evidence prevents a complete coverage report.

The independent preflight supports validated JSON snapshots, record lists and structured service exports; TXT observation rows; bounded in-memory SQLite snapshot imports with a restrictive authorizer; timestamped structured, key-value, bracket, syslog and pipe logs containing explicit results; and machine-readable PDFs with explicit observation rows. PNG containers are validated but image content remains unsupported; it never accesses AI/model caches to interpret images and never infers absence from a missing field or a resource merely mentioned in a PDF. Unsupported layouts are explicitly reported as gaps. The historical parser and its accepted input contract are unchanged.

Case coverage conservatively includes manifest sources captured at or before a request's audit time, requires an in-window observation source, and treats a missing activity index or one with no in-window events as a blocker. Per-case diagnostic source lists are capped, with a total gap count. Future observations cannot establish an earlier result. Coverage may be `PARSED_WINDOW`, `INCOMPLETE` or `UNKNOWN`; even with parsed coverage, the deletion conclusion remains UNKNOWN until individual identity linkage, policy and resource-state verification are independently validated. This is not a revised competition score or a legal/compliance determination.

The original competition pipeline and output contract are unchanged.
