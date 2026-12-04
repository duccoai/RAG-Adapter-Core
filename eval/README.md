# Evaluation question sets

- Evaluation sets live under `eval/<DOMAIN_PROFILE>/`; the medical sets are in `eval/medical/`.
- `eval/medical/dev.jsonl` is the tuning/development set. Use it to adjust retrieval and prompt parameters.
- `eval/medical/test.jsonl` is the hold-out set. Keep it separate from tuning and use it only for final evaluation.
- The two sets contain 40 and 20 questions respectively (60 total), covering 15 examples per question type: `direct`, `paraphrase`, `no_diacritics_abbreviation`, and `out_of_scope`.
- Each JSONL line has `question`, `question_type`, `answerable`, and `expected_sections`. The latter is a list of document section titles; it is empty when `answerable` is `false`. Labels intentionally use section names, not chunk positions.

To validate the files with Python:

```powershell
python -c "import json,pathlib; files=[pathlib.Path('eval/medical/dev.jsonl'),pathlib.Path('eval/medical/test.jsonl')]; [json.loads(line) for f in files for line in f.read_text(encoding='utf-8').splitlines()]"
```

Run retrieval evaluation from the repository root with the local `.env` configured,
PostgreSQL/pgvector running on `localhost`, and the Gemini embedding API available:
the script reads the profile from `DOMAIN_PROFILE` and loads
`eval/<DOMAIN_PROFILE>/<split>.jsonl`.

```powershell
python scripts/evaluate.py --split dev --threshold 0.5
python scripts/evaluate.py --split test --threshold 0.5
```

The script defaults to the hold-out `test` split and calls
`retrieve_contexts` with `top_k=3`. Hit@3 and MRR are calculated over
answerable questions, with a retrieved chunk relevant when one of its `headers`
matches an `expected_sections` title. Correct-refusal rate is the share of
out-of-scope questions returning no contexts; false-refusal rate is the share
of answerable questions returning no contexts. Latency covers query embedding
and PostgreSQL retrieval, not LLM answer generation. `--threshold` accepts
cosine-similarity values from -1 to 1 and defaults to the production threshold
of 0.5.

For chunk-size experiments, create a separate local PostgreSQL database first,
then select it explicitly for both ingestion and evaluation:

```powershell
python scripts/ingest_pdfs.py --database medical_eval --chunk-size 400 --chunk-overlap 100
python scripts/evaluate.py --split dev --database medical_eval --threshold 0.5
```

Ingestion defaults remain 600/100. Supplying `--database` to the ingestion
script forces the connection host to `localhost`.
