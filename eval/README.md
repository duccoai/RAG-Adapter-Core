# Evaluation question sets

- `dev.jsonl` is the tuning/development set. Use it to adjust retrieval and prompt parameters.
- `test.jsonl` is the hold-out set. Keep it separate from tuning and use it only for final evaluation.
- The two sets contain 40 and 20 questions respectively (60 total), covering 15 examples per question type: `direct`, `paraphrase`, `no_diacritics_abbreviation`, and `out_of_scope`.
- Each JSONL line has `question`, `question_type`, `answerable`, and `expected_sections`. The latter is a list of document section titles; it is empty when `answerable` is `false`. Labels intentionally use section names, not chunk positions.

To validate the files with Python:

```powershell
python -c "import json,pathlib; files=[pathlib.Path('eval/dev.jsonl'),pathlib.Path('eval/test.jsonl')]; [json.loads(line) for f in files for line in f.read_text(encoding='utf-8').splitlines()]"
```
