# Evaluation question sets

- Evaluation sets live under `eval/<DOMAIN_PROFILE>/`; the medical sets are in `eval/medical/`.
- `eval/medical/dev.jsonl` is the tuning/development set. Use it to adjust retrieval and prompt parameters.
- `eval/medical/test.jsonl` is the hold-out set. Keep it separate from tuning and use it only for final evaluation.
- The dev set has 40 questions (10 per type) and the test set has 32 (8 per type), covering `direct`, `paraphrase`, `no_diacritics_abbreviation`, and `out_of_scope`.
- Each JSONL line has `question`, `question_type`, `expected_scope` (`lookup`, `listing`, or `count`), `answerable`, `expected_sections`, `reference_answer`, and `evidence_quote`. `out_of_scope` rows also carry `out_of_scope_reason`. `expected_sections` is a list of document section titles; it is empty when `answerable` is `false`. Labels intentionally use section names, not chunk positions. `reference_answer` and `evidence_quote` were checked against `data/raw_pdfs/medical/Triệu-chứng-bệnh-ở-nhà-thuốc.pdf`.
- `eval/medical/multiturn.jsonl` holds 10 follow-up questions (8 answerable, 2 out of scope). Each row has a `history` list of `user`/`assistant` turns.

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
`retrieve_contexts` with `top_k=3`. Hit@3 and MRR are calculated only for
ordinary retrieval questions; liturgy scope groups use `expected_scope` values
`lookup`, `listing`, and `count`. To measure generated answer notices, pass
`--evaluate-answers`; it reports sample counts and notice rates per group. The
count rule accepts answers mentioning “một số”, “các kết quả tìm được”, or the
configured notice; all other count answers are shown for manual review. This
mode runs the answer pipeline in addition to retrieval, so it adds retrieval
and LLM work.

To compare the notice heuristic against Dev retrieval scores, run
`python scripts/sweep_threshold.py --margin-sweep` with the liturgy profile.
It tests margins `0.02`, `0.03`, `0.05`, `0.08`, and `0.10` using the active
similarity threshold and top-k. A recommendation requires lookup notice rate
at or below 12.5%, listing/count rates at or above 75%, and at least eight
answerable examples in each policy group. The current Dev run at threshold
`0.64` has no value meeting all targets, so `0.05` remains an initial default,
not a measured selection.
`--threshold` accepts cosine-similarity values from -1 to 1 and defaults to the
active profile's threshold.

For chunk-size experiments, create a separate local PostgreSQL database first,
then select it explicitly for both ingestion and evaluation:

```powershell
python scripts/ingest_pdfs.py --database medical_eval --chunk-size 400 --chunk-overlap 100
python scripts/evaluate.py --split dev --database medical_eval --threshold 0.5
```

Ingestion defaults remain 600/100. Supplying `--database` to the ingestion
script forces the connection host to `localhost`.
