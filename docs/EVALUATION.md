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

## Liturgy evaluation (2026-12-06)

The Dev and hold-out Test sets contain 40 and 20 questions, respectively. All
`expected_sections` now use the clean church titles from the source PDF. The
ingestion step also promotes standalone bold church-title lines to Markdown
h4 headings so all 43 church titles are represented in chunk metadata. Review
of all out-of-scope questions found none about solemn or obligatory feast days;
the new solemn-feast (`1.2`) and obligation-day (`1.3`) sections therefore did
not require any out-of-scope relabeling.

The liturgy PDF was re-ingested with `--strict` into `liturgy_documents` in
`medical_db`: 53 chunks were inserted and 49 old chunks replaced. No heading
pattern mismatch was found. Evaluation used the profile threshold **0.64**,
`gemini-embedding-001`, and the local working tree based on commit `6ccfff5`.

| Split | Run time (+07:00) | Questions | Hit@3 | MRR | Correct refusal | Outside-domain refusal | Missing-church refusal | Aggregation Hit@3 / MRR | False refusal | p50 / p95 |
|---|---|---:|---:|---:|---:|---:|---:|---|---:|---:|
| Dev | 2026-12-06 17:42:37 | 40 | 100.0% | 1.0000 | 46.7% (7/15) | 100.0% (7/7) | 0.0% (0/8) | 100.0% / 1.0000 (4) | 0.0% (0/25) | 372.1 / 452.6 ms |
| Test | 2026-12-06 17:44:33 | 20 | 93.3% | 0.9333 | 60.0% (3/5) | 100.0% (3/3) | 0.0% (0/2) | 75.0% / 0.7500 (4) | 0.0% (0/15) | 351.8 / 606.6 ms |

These are historical retrieval-only measurements from before the policy-specific
`listing`/`count` metrics; their overall Hit@3 includes examples now excluded
from the primary ordinary-retrieval Hit@3 and should not be compared directly
with newly generated reports.

Reproduce from the repository root with the local PostgreSQL container and
embedding quota available:

```powershell
$env:DOMAIN_PROFILE = "liturgy"
.\.venv\Scripts\python.exe scripts\ingest_pdfs.py --strict
.\.venv\Scripts\python.exe scripts\evaluate.py --split dev
.\.venv\Scripts\python.exe scripts\evaluate.py --split test
```

The first combined evaluation attempt hit Gemini's per-minute embedding quota
during Test; Test completed successfully on retry after the quota window reset.

### Multi-turn retrieval with query rewrite (2026-12-06)

Ran `eval/liturgy/multiturn.jsonl` against the local `medical_db` liturgy index
using `gemini-embedding-001`, the profile threshold **0.64**, and top-k **3**.
The dataset has 8 follow-up questions with history: 7 answerable and 1
missing-church case. Both runs used the working tree based on commit `5d76dd6`.

| Query rewrite | Run time (+07:00) | Hit@3 (answerable) | MRR | False refusal | Missing-church no-context | p50 / p95 |
|---|---|---:|---:|---:|---:|---:|
| Off | 2026-12-06 18:12:00 | 14.3% (1/7) | 0.0476 | 14.3% (1/7) | 0.0% (0/1) | 370.9 / 3287.4 ms |
| On | 2026-12-06 18:15:05 | 71.4% (5/7) | 0.6190 | 0.0% (0/7) | 0.0% (0/1) | 2491.9 / 5235.3 ms |

Observed Hit@3 increased by **57.1 percentage points** on this small pilot.
Three rewrite calls timed out at the 3-second limit and fell back to the
original question. Latency includes rewrite time when enabled; the rewrite
calls used `gemini-3.1-flash-lite`. The single missing-church query returned
retrieval context in both modes, so its no-context refusal rate was 0/1. This
is a retrieval-only evaluation and does not measure whether answer generation
follows the liturgy prompt's instruction not to substitute another church's
data. The 7-answerable-question sample is too small to establish a general
improvement; rerun with a larger multi-turn set before drawing that conclusion.

Reproduce from the repository root with `.env`, the local PostgreSQL container,
and Gemini embedding/generation quota available:

```powershell
$env:DOMAIN_PROFILE = "liturgy"
.\.venv\Scripts\python.exe scripts\evaluate.py --split multiturn --query-rewrite off
.\.venv\Scripts\python.exe scripts\evaluate.py --split multiturn --query-rewrite on
```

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

### Answer-policy evaluation for liturgy

The liturgy Dev and Test sets label policy-specific examples with
`question_type: "listing"` and `question_type: "count"`. To evaluate the
returned answers as well as retrieval, run:

```powershell
$env:DOMAIN_PROFILE = "liturgy"
python scripts/evaluate.py --split dev --evaluate-answers
python scripts/evaluate.py --split test --evaluate-answers
```

`--evaluate-answers` calls the full answer pipeline in addition to the retrieval
evaluation, so it performs another retrieval and can incur LLM costs. The
answer-policy table reports each group's sample count, listing answers
containing the configured limit notice, count answers containing the configured
count-refusal message, and count answers with no Arabic digits or Vietnamese
number words. Without this flag the report still shows group sample counts,
while answer-output rates are unavailable.

## Metrics

- **Hit@3**: share of ordinary retrieval questions (answerable rows not typed
  `listing` or `count`) with at least one top-three result whose
  `metadata.headers` contains an `expected_sections` title.
- **MRR**: mean reciprocal rank of the first matching section over those same
  ordinary retrieval questions; a miss contributes zero. Listing/count policy
  groups are assessed by answer-output rates instead of primary Hit@3.
- **Correct refusal rate**: out-of-scope questions returning no contexts divided
  by all out-of-scope questions.
- **False refusal rate**: ordinary retrieval questions returning no contexts
  divided by all ordinary retrieval questions.
- **p50/p95 latency**: query embedding plus PostgreSQL retrieval duration for
  retrieval-evaluated questions; when query rewrite is enabled, includes
  rewrite latency. With `--evaluate-answers`, includes the answer pipeline for
  policy-specific questions as well.
- **Out-of-scope subgroup refusal rates**: reported separately for
  `outside_domain` and `missing_church`, using each group's no-context ratio.
- **Listing notice rate** (with `--evaluate-answers`): listing answers
  containing the profile's configured limit notice divided by listing samples.
- **Count refusal rate** (with `--evaluate-answers`): count answers containing
  the profile's configured refusal message divided by count samples.
- **Count no-number rate** (with `--evaluate-answers`): count answers without
  Arabic digits or Vietnamese number words divided by count samples.

Correct-refusal metrics measure the retrieval stage's empty/non-empty context
outcome. The count refusal rate separately checks the generated answer against
the configured refusal message.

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
