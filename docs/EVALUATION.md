# RAG evaluation

## Status and observed baseline attempt

Run date: **2026-12-01**  
Code revision at attempt: **`51d8929`**  
Configured embedding model: **`gemini-embedding-001`**  
Baseline requested: **chunk size 600, overlap 100, similarity threshold 0.5**  
Dataset: **`eval/medical/test.jsonl` (20 questions; 15 answerable, 5 out of scope)**

The local PostgreSQL container was healthy. A read-only inventory found one
source PDF with 913 indexed chunks in `medical_db`. The database does not store
the chunk-size/overlap settings used when it was populated, so 600/100 is the
configured ingestion default, not independently verifiable index metadata.

The baseline command was attempted:

```powershell
python scripts/evaluate.py --split test --threshold 0.5
```

It stopped on the first question before completing any retrievals. Gemini
Embedding returned HTTP 429 `RESOURCE_EXHAUSTED`: the free-tier daily
`embed_content` request quota (1,000/day) was exhausted. **No baseline metrics
were produced.** No database rows were changed, and no experimental database
has been created or loaded. The threshold/chunk experiments and LLM review below
are therefore pending; values are intentionally not estimated or fabricated.

## Liturgy evaluation (2026-12-04)

The liturgy question sets contain 40 Dev and 20 hold-out Test questions. Their
answerable church sections are disjoint between splits. Each row has an
`expected_sections` value matching an extracted `h4`, plus a reference answer
and an evidence quote.

| Split | Questions | Aggregation | Out of scope: outside domain | Out of scope: missing church |
|---|---:|---:|---:|---:|
| Dev | 40 | 4 | 7 | 8 |
| Test | 20 | 4 | 3 | 2 |

Both evaluator commands were attempted with `DOMAIN_PROFILE=liturgy` and
threshold 0.5. They stopped on the first question with
`relation "liturgy_documents" does not exist` in `medical_db`. The local
PostgreSQL search failed after the query-embedding step returned. The local
instance has no separate liturgy database, so no complete retrievals or
metrics were produced. This is **not** a Gemini quota result; the failure was
the missing table, and no metrics are estimated.

Commands attempted from PowerShell:

```powershell
$env:DOMAIN_PROFILE = "liturgy"
python scripts/evaluate.py --split dev --threshold 0.5
python scripts/evaluate.py --split test --threshold 0.5
Remove-Item Env:\DOMAIN_PROFILE
```

| Split | Retrievals completed | Overall Hit@3 / MRR | Outside-domain refusal rate | Missing-church refusal rate | Aggregation Hit@3 / MRR | Status |
|---|---:|---|---|---|---|---|
| Dev | 0/40 | chưa chạy | chưa chạy (0/7) | chưa chạy (0/8) | chưa chạy (0/4) | Blocked: missing `liturgy_documents` table |
| Test | 0/20 | chưa chạy | chưa chạy (0/3) | chưa chạy (0/2) | chưa chạy (0/4) | Blocked: missing `liturgy_documents` table |

Create and populate the liturgy index in a PostgreSQL database before rerunning
these commands. The evaluator is read-only and does not ingest the PDF or
create the missing table.

## Reproducible runs

Run commands from the repository root with `.env` configured, the local
PostgreSQL/pgvector container running, and embedding quota available. The
evaluator reads `DOMAIN_PROFILE` from application settings and loads
`eval/<DOMAIN_PROFILE>/<split>.jsonl`; it always targets PostgreSQL on
`localhost`. Threshold tuning uses Dev;
keep the Hold-out Test split out of parameter selection.

### Baseline

The current index is read-only during evaluation. Run the final baseline once
the API quota is available:

```powershell
python scripts/evaluate.py --split test --threshold 0.5
```

Record the printed metrics and run metadata in the results table below.

### Threshold sweep (hold chunking at 600/100)

Run the Dev split at each threshold from 0.4 through 0.7 in 0.1 increments:

```powershell
python scripts/evaluate.py --split dev --threshold 0.4
python scripts/evaluate.py --split dev --threshold 0.5
python scripts/evaluate.py --split dev --threshold 0.6
python scripts/evaluate.py --split dev --threshold 0.7
```

This varies only the retrieval threshold. After selecting a value on Dev, run
the Hold-out Test once at that value; do not use Test metrics to retune it.

### Chunk-size sweep (hold overlap 100 and threshold 0.5)

Create a separate database once. Do not point ingestion at `medical_db` for
this sweep:

```powershell
docker exec rag-adapter-core-db psql -U postgres -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE medical_eval;"
```

Ingest each chunk-size variant into `medical_eval`, then evaluate on Dev before
replacing it with the next variant. `replace_document_source` replaces the
source only inside the selected database.

```powershell
python scripts/ingest_pdfs.py --database medical_eval --chunk-size 400 --chunk-overlap 100
python scripts/evaluate.py --split dev --database medical_eval --threshold 0.5

python scripts/ingest_pdfs.py --database medical_eval --chunk-size 600 --chunk-overlap 100
python scripts/evaluate.py --split dev --database medical_eval --threshold 0.5

python scripts/ingest_pdfs.py --database medical_eval --chunk-size 800 --chunk-overlap 100
python scripts/evaluate.py --split dev --database medical_eval --threshold 0.5
```

The ingestion command initializes pgvector and the table in the selected
database. It does not create the PostgreSQL database itself. The evaluation
script prints the selected database so results cannot be confused with the
main index. The ingestion command rejects `--database` when it matches the
database configured in `.env`. After choosing a chunk size on Dev, evaluate the
selected configuration on Test once.

## Metrics

- **Hit@3**: share of answerable questions with at least one top-three result
  whose `metadata.headers` contains an `expected_sections` title.
- **MRR**: mean reciprocal rank of the first matching section, over answerable
  questions; a miss contributes zero.
- **Correct refusal rate**: out-of-scope questions returning no contexts divided
  by all out-of-scope questions.
- **False refusal rate**: answerable questions returning no contexts divided by
  all answerable questions.
- **p50/p95 latency**: query embedding plus PostgreSQL retrieval duration for
  all questions; excludes LLM generation.
- **Out-of-scope subgroup refusal rates**: reported separately for
  `outside_domain` and `missing_church`, using each group's no-context ratio.
- **Aggregation subgroup Hit@3/MRR**: uses the same relevance rule as overall
  metrics (any expected section matched in the top three); it does not measure
  completeness across every expected section.

Refusal metrics measure the retrieval stage's empty/non-empty context outcome,
not whether the generated LLM answer actually refused.

## Run-results ledger

`NOT RUN` means no measurements are available. Fill in the results from the
evaluator's printed table; do not substitute local estimates.

| Run | Split | Chunk/overlap | Threshold | Hit@3 | MRR | Correct refusal | False refusal | p50/p95 | Status |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| Current-index baseline | Test | 600/100 (configured default; index metadata unverified) | 0.5 | — | — | — | — | — | **Blocked: embedding quota; 0/20 completed** |
| Threshold sweep | Dev | 600/100 | 0.4 | — | — | — | — | — | NOT RUN |
| Threshold sweep | Dev | 600/100 | 0.5 | — | — | — | — | — | NOT RUN |
| Threshold sweep | Dev | 600/100 | 0.6 | — | — | — | — | — | NOT RUN |
| Threshold sweep | Dev | 600/100 | 0.7 | — | — | — | — | — | NOT RUN |
| Chunk sweep | Dev | 400/100 | 0.5 | — | — | — | — | — | NOT RUN |
| Chunk sweep | Dev | 600/100 | 0.5 | — | — | — | — | — | NOT RUN |
| Chunk sweep | Dev | 800/100 | 0.5 | — | — | — | — | — | NOT RUN |

## Manual review of full LLM answers

**Status: NOT RUN.** The retrieval baseline failed before producing contexts,
so no complete LLM answers were generated to grade. Once embedding is available,
review 30 Dev questions (for example, 8 from each answerable type and 6
out-of-scope questions) to avoid using Hold-out Test for tuning. Record the
actual generation model/fallback used for each answer.

Score each answer on the following 0–2 scales:

| Dimension | 0 | 1 | 2 |
|---|---|---|---|
| Faithfulness to retrieved document | Contains unsupported or contradicted claims | Mostly supported, with a notable omission or imprecise claim | Claims are supported by retrieved context and answer the question |
| Citation/section match | Citation is absent, fabricated, or unrelated | Source is relevant but section attribution is vague/incomplete | Cited source and section support the answer |

For each reviewed answer, record question ID, answer text, retrieved context,
model, both scores, and a short rationale. Classify failures as retrieval miss,
wrong section, unsupported claim, missing/incorrect citation, incomplete answer,
or incorrect refusal. No qualitative failure analysis can be reported until
these answers have been collected and reviewed.
