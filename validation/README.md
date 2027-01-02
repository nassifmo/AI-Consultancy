# Fall 2026 validation scripts

These scripts produced the ground-truth, runtime and local-reader results in Section 5.4.4 and Figure 5.4 of the Fall 2026 final report (`docs/reports/2026-12-08_FYP78_Final_Report_Fall_2026.pdf`). Run them from the repository root with the pinned environment (`requirements-lock.txt`), on datasets built by `datagen` from the configurations in `datagen/config/`.

| File | Purpose |
|---|---|
| `measure.py` | Compares one evaluator analysis (`python -m evaluator --exports <dataset>/exports --analyze`) with the generator's `ground_truth/true_outcome.csv`: state agreement, known verdicts against the true outcome, and each comparison's estimate, interval and bounds beside the true difference. |
| `run_bench.py` | Runs the local Ollama reader (Qwen2.5-7B-Instruct) on a labelled benchmark and logs GPU power while it runs. |
| `eta_bench.json` | The 48 synthetic question-reply pairs used for the local-reader benchmark, with their labels (`intent`, `response`). |
| `timed.py` | Runs a command and reports wall time and peak resident memory, including child processes (intake timing). |
| `inproc.py` | Times `analyze_exports` in-process and reports peak working set before and after JSON output (the 1.7 GiB output peak of iteration I7). |
| `icc.py` | One-way ANOVA intracustomer correlation of verified resolution in the demonstration analysis (design effect in TC2). |
| `fig_tests.py` | Draws Figure 5.4 (local-reader outcomes and seeded-defect recall). |
| `minimum_data.py` | Removes files and columns from the synthetic `tiny` exports to show which company data the evaluator needs (added 24 Dec 2026, after the report; see `docs/COMPANY_DATA_PROFILE.md`). Needs Ollama running. |
| `crm_conversion.py` | Scores the CRM conversion against the generator's truth: labels, references, reply purposes and outcomes (added 25 Dec 2026). `--reader` and `--outcomes` need Ollama. |
| `public_support_patterns.py` | Prints totals for the public UPS support conversations, which are kept outside the repository. |
| `label_sample.py` | Draws the 200 real conversations that two people will label: 60 to improve the reader, 140 kept aside. Writes IDs only (added 26 Dec 2026) |
| `label_sheet.py`, `label_page.html` | Make the offline pages on which two people label those conversations separately, then a page with only their differences. The pages hold real messages and stay outside the repository (added 26 Dec 2026). |
| `label_measure.py` | Compares the two people, the evaluator and the wording rules alone on the labels. The final test runs once. Needs Ollama (added 26 Dec 2026). |
| `public_conversations.py` | Turns the public Customer Support on Twitter set (airlines, UPS) into messages-only exports in a folder outside the repository (added 26 Dec 2026). |
| `unknown_format.py` | Writes the synthetic records in four formats that we did not design for and counts the right, wrong and open columns of the proposed mapping. Needs Ollama for `--ollama-model` (added 26 Dec 2026). |
| `price_sentences.json`, `price_links.py` | Invented price sentences and the measure of how the price reader handles them (added 27 Dec 2026). The 61 test sentences were used once; do not tune on them. Needs Ollama. |
| `cause_rules.py` | Plants many faults in a generated export and scores the cause rules against the generator's own state (added 27 Dec 2026). |
| `cause_texts.json`, `cause_texts.py` | Invented tool results and conversations, and the measure of how the cause reader handles them (added 27 Dec 2026). Both test sets were read once; do not tune on `test_2`. Needs Ollama. |
| `ranking_cases.json`, `ranking_cases.py` | Invented trials and priorities, and the measure of how the five ranking runs handle them (added 28 Dec 2026). The test part was read once; do not tune on it. Needs Ollama. |
| `recalculate.py` | Calculates the cost of every enquiry a second time, straight from the export files, and uses nothing of the evaluator (added 29 Dec 2026). Runs in the test suite. |
| `whole_system.py` | Makes many exports of seven invented companies whose answer we planted, and compares the evaluator's conclusions with it. People answer the open checks with and without mistakes. No language model (added 29 Dec 2026). |
| `company_files.py` | The same invented companies, but as files that look like a company's: CRM shape, varied replies in three languages, no helper columns, at each data level. The local AI reads the messages, and every answer is kept in a file so that nothing is asked twice. It also shows how much each group of our own checks keeps open for a reader without mistakes (added 30 Dec 2026). Needs Ollama, about 90 minutes for each company. Use `--replies second` only for the final test of stage 4. |
| `company_answers.py` | Takes one answer of the company away at a time, such as the meaning of its case words, and counts the enquiries that become unknown (added 2 Jan 2027). Uses the companies and the kept readings of `company_files.py`, and asks no model. |
| `reply_sentences.json`, `sentence_reading.py` | 104 invented sentences of replies in three languages, and the measure of how the short questions about one sentence are answered (added 30 Dec 2026). The test sentences were read once; do not tune on them. `develop` uses the first wording set of the data generator. Needs Ollama, about five minutes. |
| `compare_models.py` | Asks hosted models the same questions as the local one, on invented data only, and puts the results side by side (added 2 Jan 2027). Without `--spend-up-to` it only shows the expected cost and sends nothing. Guide: `docs/HOSTED_MODELS.md`. |
| `configs/scale10k.yaml` | Timing dataset: the default configuration enlarged to 2,100 customers and 10,500 shipments (10,656 enquiries). Copy it next to `datagen/config/default.yaml` before generating. |

Examples:

```
python -m datagen.generate --config datagen/config/scale10k.yaml --out <out>/scale10k
python validation/measure.py <analysis.json> <dataset>/ground_truth
python validation/run_bench.py validation/eta_bench.json <out.json>
```

All data here is synthetic. Company data is processed only on the team's machines and is never committed.
