# Retrieval evaluation

This offline baseline harness does not change serving behavior or ingest data.
Run in the Homily Agent's locked environment, with the existing corpus and
already extracted Chroma MiniLM CPU model cache. Stop ingestion/cache changes
for the duration. Use a disposable copy if filesystem immutability matters:
Chroma may perform internal housekeeping even when only read APIs are used.

From `packages/homily-agent`:

```sh
uv run --locked python scripts/evaluate_retrieval.py \
  --corpus-dir data/chroma_db \
  --dataset scripts/retrieval_pilot.json \
  --capture-only --top-k 10 --output /tmp/rag-baseline.json
```

Specify the actual local corpus directory and configured candidate depth and
threshold. The supplied 24-case pilot is **draft**, not a reviewed holdout.
Copy it locally, verify targets and negative judgments against the actual
edition before freezing `reviewed: true`, then omit `--capture-only` for
scoring. Missing target metadata fails the run. The old 13-case exploratory
suite is separate regression evidence, not an independent test.

Reports include raw and accepted ANN candidates, canonical target-span
coverage, labeled reciprocal rank and negative returns where judged. Missing
labels are not evidence of irrelevance; target-span coverage is not graded
nDCG or generation grounding. No source body or embedding is exported.
Output paths must not exist. One warm observation per query is diagnostic,
not production latency qualification. The script refuses an unprepared cache
rather than downloading a model, and checks corpus/model fingerprints at
both ends. This is not an atomic snapshot.

Full-corpus alternative profiles, independently adjudicated graded relevance,
threshold calibration and Linux resource qualification remain separate gates.
