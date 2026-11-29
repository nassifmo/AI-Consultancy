# Run the shipment agent test locally

The replay tools serve synthetic tracking history visible at the time of each enquiry and write test cases only to an isolated scratchpad. Both models get the same prompt, scenario, and tools. Each trial starts with a fresh world. The suite has five smoke cases, five development cases, and four checked-in challenge cases. The challenge cases are visible in the source and are **not** an independently held-out evaluation. None of these cases measures live shipping operations.

## Rehearse without credentials

From the shipment benchmark directory, in the same Python environment as the evaluator:

```powershell
.venv/Scripts/python.exe -m replay --preflight
.venv/Scripts/python.exe -m replay --output runs/replay-rehearsal-01
.venv/Scripts/python.exe -m pytest -q tests/test_replay_world.py tests/test_replay_openai.py tests/test_replay_anthropic.py tests/test_replay_specs.py tests/test_replay_runner.py
```

The scripted provider deliberately fails some cases. A successful rehearsal means the pipeline recorded all ten attempted trials with no real API requests and can trace executed actions. It is not a quality result for Luna or Terra.

## Test a local Ollama model

With Ollama running, use `ollama list` to find a local model and `ollama show <model>` to confirm it lists `tools` under capabilities. The model already installed for this project is `qwen2.5:7b-instruct`.

```powershell
.venv/Scripts/python.exe -m replay --ollama qwen2.5:7b-instruct --case-id R01 --case-id R02 --output runs/replay-ollama-01
```

R01 checks shipment status and ETA. R02 also checks the required case-opening path. Remove the case selectors to run all five smoke cases. The runner uses the same prompt, test tools, rubric and verifier as the hosted run. It saves the local tool calls, replies, timings, usage when available, and verifier output. This single-model development run uses the Ollama service on this laptop and needs no API key. Local compute costs are unmeasured. The single-model result provides no paired model comparison. [Ollama tool calling](https://docs.ollama.com/capabilities/tool-calling)

## First live run

Set up the funded provider project and give each collaborator their own authorized key. Set `OPENAI_API_KEY` in each local session using your institution-approved secret handling. Keep keys and results private. Set an appropriate provider limit before the run. Without model specs, `--live` keeps the original comparison: OpenAI GPT-6 Luna and GPT-6.1 Terra with low reasoning effort and standard processing.

```powershell
.venv/Scripts/python.exe -m replay --live --output runs/replay-live-01
```

Defaults: 10 trials, at most four model turns each, up to 800 output tokens per call, no automatic network retries, and an approximate USD 2 local spend stop. The call cap is 50; the default smoke schedule can use at most 40. Before each call the stop adds the run's settled spend, the current trial's observed usage, and an allowance for the pending call (12,000 input tokens plus the output cap). It is not a guarantee of the invoice. Provider billing remains authoritative. If output caps lead to incomplete answers, review usage and change the same limit for both models before a new run. Existing run folders are never overwritten. A provider error, a call or spend stop, or a billable response without usage stops the batch without reporting missing charges as zero. `summary.json` lists `incomplete_trials` with their status and `not_run_trials` with the `stopped_reason`.

## Paired OpenAI and Anthropic run

Repeat `--model-spec provider:model` to choose the configurations explicitly. Each spec uses the same cases, schedule, prompt, synthetic tools, world, exports and verifier. Trials record the label, for example `anthropic:claude-haiku-5-5`, and the adapter receives the exact model ID with no substitution. With two specs the summary reports paired differences, with the first spec as the baseline. Set `ANTHROPIC_API_KEY` for Anthropic specs. Every needed key and a dated rate for every model are checked before any request.

Check the plan first. Preflight reads no credentials and makes no requests. It prints the selected cases, model IDs, turn and call limits, output cap, the per-call estimate at the allowance, and the worst-case estimate:

```powershell
.venv/Scripts/python.exe -m replay --preflight --model-spec openai:gpt-6-luna --model-spec anthropic:claude-haiku-5-5 --case-id R01 --case-id R02
```

First paired smoke, once both keys and billable execution are authorized. Status: **pending**, not yet run.

```powershell
.venv/Scripts/python.exe -m replay --live --model-spec openai:gpt-6-luna --model-spec anthropic:claude-haiku-5-5 --case-id R01 --case-id R02 --output runs/replay-paired-smoke-01
```

The Anthropic adapter calls the Messages API (`anthropic-version: 2023-06-01`) with `tool_choice` set to `auto` and `disable_parallel_tool_use: true`, matching the OpenAI run's `parallel_tool_calls: false`. It translates `tool_use` blocks to the runner's tool calls and returns results as `tool_result` blocks, keeping the provider's call IDs and order. If a provider still returns several calls in one turn, the runner executes them in order and returns every result. A duplicate, empty or reused call ID stops the trial before any tool runs. An unregistered tool or invalid arguments returns an error result without changing the world. `refusal`, `max_tokens`, `pause_turn` and `model_context_window_exceeded` record an incomplete, ungraded trial with that reason. Usage counts cache reads and writes as input, so the estimate never undercounts. Claude Haiku 5.5 uses USD 0.10/0.50 per million input and output tokens up to 100K input tokens, and 0.50/2.50 beyond. For another model, supply `--rate anthropic:<model>=IN,OUT`; the manifest records it as user supplied. [Anthropic tool use](https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview) · [Stop reasons](https://platform.claude.com/docs/en/build-with-claude/handling-stop-reasons) · [Claude Haiku 5.5 pricing](https://www.anthropic.com/claude/haiku)

The scripted rehearsal also accepts `--model-spec` without keys, to check the paired output layout.

Check the first pairs before increasing volume: each received a fully metered trace, the public reply agrees with the structured fields, the right container and as-of records were used, and the operations case exists where required. Review the paired failure and latency counts, including ungraded trials. Check the provider invoice and adjust spend expectations using actual token usage. Expand only after the developer cases behave as expected.

For an independent test, have Mohamad maintain an unseen batch and freeze prompts, models, graders, dates, scope and metrics before evaluation. He can create a JSON file with `{"origin":"synthetic","cases":[...]}` using the row shape in [cases.py](../replay/cases.py). Mark each row `challenge`, with synthetic `TEST-` references and independently written `expected` fields. Keep the file outside the public repo. Run `python -m replay --live --suite <reviewer-file> --output runs/replay-heldout-01`, with call and spend limits sized to that run. The runner sends the enquiry and necessary tool records; answer labels are not included in API requests. Repeated runs of one case are not independent new shipment cases.

## Results and evidence boundaries

- `manifest.json` records configuration, suite/source hash, and trial list. `trials.jsonl` records answers, tool results, case events, usage and elapsed wall time. `summary.json` shows completed pairs, graded and ungraded trials, and descriptive paired differences. Cost is a standard-rate estimate, before cache adjustments and tax. Measured wall time is not the total time a real customer waited.
- Each trial writes an `exports/` folder that the existing verifier reads, plus `verification.json`. Observations stop at the frozen enquiry clock. The adapter does not manufacture delivery after the synthetic exchange, human follow-up, completed escalations beyond the scratchpad, labour, finance or randomized cohort assignments. Precise sandbox checks and the existing operational verifier have different scopes, including intermediate ports and time tolerance. Inspect disagreements rather than treating one output as the other’s reference.
- Share `reviewer_cases.jsonl` by itself for independent checks of customer-facing wording and actions. The model identity and automatic grades are absent. Reviewers can request the matching time-stamped source rows, especially for claims involving records the agent did not request. This file does not establish independent ownership of the checked-in test scenarios.
- A passing replay tests behavior of model-generated replies and sandbox actions. It cannot produce verified carrier revenue, margin, customer savings or operational ROI. For those, use the [pilot economics data contract](PILOT_ECONOMICS_CONTRACT.md) when company records are authorized and reconciled.

[OpenAI function calls](https://developers.openai.com/api/docs/guides/function-calling) · [Anthropic agent evaluation guidance](https://www.anthropic.com/research/demystifying-evals-for-ai-agents) · [OpenAI project access and spend limits](https://help.openai.com/en/articles/9186755-managing-projects-in-the-api-platform)
