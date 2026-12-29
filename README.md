# Incident Detective

An AI support agent starts giving wrong answers. Was it the prompt, the model, the
documents, a changed API or a slow service? This project finds out by **undoing one
change at a time and measuring the result**, instead of asking an AI to guess from logs.

**Status: part 1 of 4.** The support agent, the failure lab, the replay engine and the
Grafana monitoring work. The AI investigator itself is not built yet.

## Run it

You need Docker.

```bash
docker compose up -d --build
docker compose run --rm lab traffic --seconds 120     # healthy traffic
docker compose run --rm lab inject random             # plant a hidden failure
docker compose run --rm lab traffic --seconds 240     # watch quality drop in Grafana
docker compose run --rm lab replay                    # test each possible cause
docker compose run --rm lab reveal                    # check the answer
docker compose run --rm lab reset
```

`inject` draws a new seed every time, which decides which harmless changes hide the failure
(and which failure `random` picks). `reveal` shows the seed, so
`lab inject <failure> --seed <number>` repeats an incident. `reveal` prints "Nothing planted."
once the planted release is no longer active.

Grafana: <http://localhost:3000>, dashboard "Support agent". The alert "Support agent
quality dropped" fires when fewer than 80% of answers are correct for a minute.

## How it works

```mermaid
flowchart LR
  L[Failure lab] -->|customer requests| P[Support agent]
  L -->|plants a failure| P & O
  P -->|get_order, issue_refund| O[Orders service]
  P & O -->|OpenTelemetry| G[Grafana, Prometheus, Loki, Tempo]
  L -->|replay with one change undone| P
```

| Failure | What goes wrong | Typical symptom |
|---|---|---|
| `prompt` | The step "check the policy" is gone | Refunds that should be denied |
| `model` | A smaller model misses the exceptions | Damaged and final sale items handled wrongly |
| `policy_index` | An outdated policy is indexed | Valid refunds denied |
| `orders_api` | The price field changes name and unit | Refunds 100 times too high |
| `backend`, `backend_errors` | Slow or failing orders service | Everything is escalated |
| `message_filter` | Customer messages are lower-cased | The order number is not found, so everything is escalated |
| `search_window` | Policy search results are cut short | Damaged and final sale items handled wrongly |
| `amount_format` | Refund amounts are sent as text with a comma | The orders service rejects refunds |
| `history` | Only the last 2 messages are kept | The agent forgets the order and loops |
| `step_limit` | At most 3 turns per answer | Refunds stop; denials still work |

To plant two at once: `lab inject orders_api backend` (`random` cannot be combined). The last
five need `--changes 10`, which changes all ten components (`log_format` too, which never
breaks) instead of three of the first four.

Every failure is hidden among harmless changes with the same description. Which harmless
changes appear depends on the seed. The true cause is stored only in the lab.

## Design decisions

- **The control group is rerun.** Failed cases are chosen because they failed, so some pass
  on a second try by luck. A repair must beat a fresh control, not the original failures.
- **Enough runs to mean something.** Each group gets at least 60 runs (`MIN_RUNS`), and each
  failed case is run at least 4 times, so the fewer cases failed, the more often each is
  repeated. `replay --trials` overrides this. Even 3 of 3 against 0 of 3 is not accepted. A
  cause is confirmed at p < 0.01 (one-sided Fisher test, Holm correction) with an improvement
  of at least 50 points.
- **The same seeds for every group.** Each investigation draws new seeds and uses them for the
  control and for every repair. A real model API gets no seed.
- **"Contributes" is only a hint.** It means a small but measurable improvement. Up to 1 in 100
  investigations can flag a harmless change this way by chance; only "confirmed" names a cause.
- **Experiments are restricted.** `/replay` accepts only known versions of known components
  and never creates a refund.
- **A retried refund is paid once.** Every refund carries a key made of the run and the order,
  and the orders service returns the stored refund when a key repeats. A refund that timed out
  is reported as unconfirmed, because it may still have gone through.
- **An outage is not a wrong answer.** If the model API fails, that run is left out. If more
  than 20% of any group is lost, the experiment stops instead of reporting a biased result.
- **The investigator sees what an engineer would see.** It can read recent changes
  (`/changes`), what each version contains (`/versions`), reviewed wrong answers
  (`/failures`) and reviewed correct answers (`/passes`), but never the planted cause.
- **The fake model cannot see the failure.** It reads the same messages as a real model, so
  each failure has to travel through the system to cause a wrong answer.

## Known limits

- "Confirmed" means strong evidence in this test setup, not absolute proof.
- Repeated runs of one case are treated as independent, which makes p-values look somewhat
  better than they are.
- Two failures at once are not solved yet, because undoing only one may not help.
- There is one version of each failure, always with the same version name, so an investigator
  could learn the answers. The benchmark needs 25 or more, with some held back.
- The fake model is far more predictable than a real one.
- **`replay` already finds single failures without any AI**, by testing everything. The
  investigator has to beat it, for example by needing fewer runs, handling combined
  failures or finding the exact line that broke. It belongs in the benchmark as a baseline.

## Develop

```bash
uv venv && uv pip install -e '.[dev]'
uv run pytest            # in parallel; -n 0 runs in one process
```
