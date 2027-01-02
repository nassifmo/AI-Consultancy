# Hosted models through OpenRouter

Stronger models may read better than our small local one. We measure this once, on invented data, before we rely on it. Everything is built and tested without a key. **Two things are still needed from a person: the key, and the amount that may be spent.**

## The rules, and how the code keeps them

| Rule | How |
|---|---|
| Only synthetic data leaves the computer | The connection refuses all data that is not one of our reviewed synthetic sets, and every criteria document that is not our example. A label in the files is not enough. Company data is read by the local model only |
| Never more than the limit | The most that a question can cost is reserved before it is sent. The sum counts all models and all earlier runs in the same folder. Near the limit, questions wait for the running ones. A question that costs more than its reservation stops the run |
| The key has its own limit | A key without one is refused. OpenRouter enforces it, whatever our code does |
| Nothing is paid twice | Every answer is kept in a file. A run that stops continues from there |
| One bad moment does not end a run | A busy service is asked up to eight times. A text that a provider's filter refuses counts as unanswered, and the others go on. A question that never left the computer costs nothing |
| No training on our texts | Only providers that do not keep the data for training may answer, at no more than twice the listed price |
| The same checks for every model | Each reader keeps its own checks: a verbatim quote, two equal answers, digits read by code |

Code: `evaluator/openrouter.py` (connection), `validation/compare_models.py` (comparison). Tests: `tests/test_openrouter.py`, `tests/test_compare_models.py`, `tests/test_hosted_recommendation.py`. They use a small copy of the service on the own computer.

## Set up once (by the person who holds the account)

1. Create the account at openrouter.ai and let the university buy the credits. Buying by card costs a fee on top. Keep automatic top-up off.
2. Create one key for this project and give it a **credit limit**, for example 20 dollars.
3. In the privacy settings, switch off every provider that trains on the data.
4. Put the key into your own PowerShell window before a run. A box asks for it, so it is not shown and not in the history:

```powershell
$env:OPENROUTER_API_KEY = (Get-Credential -UserName "key" -Message "Paste the OpenRouter key as the password").GetNetworkCredential().Password
```

Never write the key into a file, a chat or the repository. It is gone when you close the window.

## Run the comparison

First only the cost. This needs no key and sends nothing:

```powershell
python -m validation.compare_models --models openai/gpt-6-luna anthropic/claude-haiku-5.5 qwen/qwen4-35b-a3b google/gemma-4-31b-it --out ../frontier
```

The first real run should be the smallest one. It asks one small model 577 questions for 4 to 14 cents and shows whether everything works with the real service:

```powershell
python -m validation.compare_models --models openai/gpt-6-luna --parts sentences causes prices ranking --out ../frontier --spend-up-to 1
```

Then the first command again, with a limit. It asks the models and writes `comparison.md`. What the small run already asked is not asked again:

```powershell
python -m validation.compare_models --models openai/gpt-6-luna anthropic/claude-haiku-5.5 qwen/qwen4-35b-a3b google/gemma-4-31b-it --out ../frontier --spend-up-to 5
```

| Order | Models | Expected cost (prices of 2 Jan 2027) | Why |
|---|---|---|---|
| 1 | The four small ones above | about 4 dollars together | Two are open models. If one is good, a company could run it on its own server |
| 2 | One strong one: `anthropic/claude-sonnet-5.6` or `openai/gpt-6.2-sol` | 12 to 32 dollars each | Shows the best that we can expect from reading |
| 3 | `anthropic/claude-opus-5.6`, only with `--parts sentences causes prices ranking` | 1.50 to 6 dollars | Is the strongest model any better? The whole companies would cost 25 to 64 dollars |

Each model gets about 5,400 questions: the four short tests (`sentences`, `causes`, `prices`, `ranking`) and two whole companies. `--local-readings <file>` puts the local model and a reader without mistakes beside them. The answers of the local model for the same two companies were kept on 2 Jan 2027 (`readings_final.jsonl`, in the `stage4-work` folder beside this checkout on Bahaa's computer; not in the repository). If the file is missing, `python -m validation.company_files --replies second --seeds 1 --first-seed 40000 --readings <file> --out <folder>` makes it in about three hours.

## How we decide

We wrote the marks down on 1 Jan 2027, before any result (plan of stage 4, section 10). The command checks them on the new companies:

1. The model settles at least 85% of the enquiries that only a better reader can settle.
2. It reads no more statuses and times wrongly than the local model.
3. It removes at least 78% of the false alarms that come from the reading.

If a model meets them, we keep our questions as they are and work on what no model can do. If none does, the wording of our questions comes back on the list.

**A good hosted result does not allow company data.** That needs the written consent of the company and a decision with the advisor. An open model that meets the marks can run on our own or the company's server instead.

## The whole evaluation with a hosted model

The one-command run takes one too, for the demo data:

```powershell
python -m evaluator --exports datagen/datasets/release_1/demo/exports --criteria fields/shipping/criteria.example.yaml --recommend --today human_baseline --output-dir runs --hosted-model openai/gpt-6-luna --spend-up-to 2
```

The demo needs about 1,500 questions. The page says which model read the messages.
