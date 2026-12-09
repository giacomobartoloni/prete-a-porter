# Retrieval evaluation

This offline baseline harness does not change serving behavior or ingest data.
Run in the Homily Agent's locked environment with a quiescent corpus snapshot
and the already extracted Chroma MiniLM CPU model cache. Never use a live
production volume. Stop ingestion before taking a consistent filesystem copy
(including SQLite sidecar files); keep that snapshot and the cache stable.
Both drivers open a disposable temporary copy, with schema migrations in
validate-only mode. Allow disk space for the copy; Chroma may still perform
internal housekeeping there. The input snapshot is never opened by Chroma.

From `packages/homily-agent`:

```sh
uv run --locked python scripts/evaluate_retrieval.py \
  --corpus-dir /path/to/offline-corpus-snapshot \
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


## Uniform full-corpus ablation (experimental)

The candidate-only script reuses the unchanged local CPU encoder from draft
PR #14 (blob `a93485384a684acd778f917ae4be3771aa13ce25`); the PostgreSQL
schema/runtime is not copied. Use a separate prepared local environment with
the locked Homily Agent dependencies, parser dependencies, ONNX Runtime and
compatible Transformers/tokenizers. No production dependency or model download
is introduced. The checked-in profile records the exact six artifact hashes
observed in the owner FP32 experiment; materialize those files into an isolated
directory (no symlinks or extra files). The encoder refuses a mismatched
manifest. Official encoder parity and dependency resolution still need review.

```sh
python scripts/evaluate_full_corpus.py \
  --corpus-dir /path/to/offline-corpus-snapshot \
  --bible-dir ../../support/bibbia2008/bcei2008 \
  --granite-dir /path/to/prepared-granite \
  --profile scripts/granite_fp32_profile.json \
  --dataset scripts/retrieval_pilot.json \
  --capture-only --output /tmp/rag-full-ablation.json
```

All Bible text must reproduce the existing stored legacy chunks exactly; CCC
parents come from the same existing collection. B/C/D share the same child
boundaries, conservative token count including canonical metadata and both
tokenizers, two-verse overlap, fixed-eight-verse parent groups split at gaps
and chapter boundaries. Long CCC paragraphs have multiple search children.
An oversized single verse is retained but encoding refuses any child above
an actual model limit. Parents are expanded in child rank order, deduplicated
and packed whole within the current context budget. No new index is written;
exact matrices are held in memory. Scores are not thresholded and are not
comparable as confidence across models. Report schema 2 separates child,
expanded-parent and packed-evidence coverage and reciprocal rank. Child CCC
coverage is a paragraph-identity hit, not evidence that the whole paragraph
was retrieved. Negative-return metrics are null because abstention cannot be
measured with unthresholded ranking. Query token counts include special
tokens; over-limit queries fail before encoding. The dataset hash identifies
the bytes actually parsed. A graded held-out dataset and the
owner's actual full run remain required. Do not activate a serving profile
or change database storage from this experiment.

The full comparison records three sampled stored MiniLM parity probes and a
fingerprint of the normalized stored matrix. For the new layout, actual parsed
verse identities (not legacy nominal ranges) define coverage; legitimate gaps
must not be filled by metadata inference. The exact pinned Granite profile is
required, including tokenizer artifact hashes. These preflights are not a
substitute for independent model parity or the full owner run.
