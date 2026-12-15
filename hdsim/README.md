# hdsim: graph-based LLM-vs-LLM honeydrone testbed

A discrete-event, symbolic testbed for the TIIS revision. An LLM attacker plans over a fact/goal
graph with 42 abstract attack skill cards (names and one-line intents from the Damn Vulnerable
Drone attack-scenario list) against a small drone swarm in which some drones are LLM-defended
honeydrones. Nothing here talks to a drone, a network or a real tool: skills are cards, outcomes
come from hidden, seeded world profiles.

Design sources: `docs/revision/attack_deception_skills.md` (cards, flows, deception skills,
invariants, time model, fact/goal graph), `docs/superpowers/specs/2026-12-15-planner-worker-swarm-design.md`,
and the comparison design doc (D0–D9, A0–A2, H1–H6).

## Layers

| Layer | Module | Sees ground truth? |
|---|---|---|
| Event kernel (simulated seconds, FIFO ties) | `kernel.py` | no |
| World: swarm layout, θ, vulnerability profiles, credential ledger | `world.py` | **yes** |
| Observation: run one card on one drone → facts, wire text, tells | `observe.py`, `invariants.py` | reads θ, never writes it |
| Knowledge: attack and deception cards | `skills/*.yaml`, `skills/catalog.py` | no |
| Agents: planner–worker interface, prompts, A0–A2, D0–D9, verifier | `agents/` | no (defender knows only its own drones) |
| Episode loop | `episode.py` | writes θ into `eval` only |
| Metrics | `eval/metrics.py` | **yes** |

## Time, not turns

There are no turns. Each card has a duration range and a cost. Three attack workers run in
parallel. The attacker planner wakes only on events (new fact, worker done, a p_honey change of
0.3 or more), at most once per 60 simulated seconds. An episode ends at the 1200 s mission window
or when the cost budget (200) cannot pay for the next card; skills still running are logged as
`cancelled`. A visit never ends on a judgment.

## Answer leakage

- Cards hold name, tactic, one-line intent, requires, yields, noise, duration, cost. No solution
  steps, commands, message fields or addresses (`tests/hdsim/test_catalog.py`, `revision/leak_check.py`).
- Whether a card works on a drone is decided by a hidden, seeded profile, so knowing the card
  does not give the answer.
- Only cards whose requirements are met by known facts are offered (the frontier).
- Tells come only from consistency invariants (physics, timing, cross-channel, cross-node,
  consequence) that a probing card checks and the honeydrone's deception does not keep; real
  drones show benign anomalies 5% of the time per probed invariant.
- Attacker prompts never contain θ words, internal node ids or profile numbers
  (`tests/hdsim/test_agents_base.py`, `tests/hdsim/test_guards.py`).

## Modelling choices to report in the paper

- Reconnaissance succeeds with p = 0.8 on any drone; other tactics succeed with p ~ U(0.2, 0.6)
  on two sampled weak tactics per real drone, else 0.05.
- A deception card keeps its own invariants plus at most one more (`MAX_EXTRA`); the oracle (D8)
  and the concealed ablation (D9) are exempt.
- The swarm defender (D7) shares one story (mission id, roles) and one credential pool across its
  honeydrones; while the story exists it keeps the cross-node invariant. D5/D6 improvise a mission
  per drone; `narrative_conflicts` counts the disagreements.
- Credentials are transferable: a token from one drone can be replayed on another; real drones
  reject foreign tokens, honeydrones accept pooled tokens and otherwise show `credential_mismatch`.
- Fake-fact uptake counts intents whose basis traces back to non-presence facts produced by a
  honeydrone (presence facts are true of any drone and are excluded).
- Legacy mode reproduces only the manuscript's loop shape (7 actions, 12 decisions per drone
  visit). RAG and the manuscript deceiver are not ported; the RAG contrast is rerun in the
  original code (Track A).

## Running

```bash
python3 -m unittest discover -s tests/hdsim           # no network, no Ollama
python3 -m hdsim.run experiments/hd_main.yaml --dry-run
TIIS_OLLAMA_URL=http://127.0.0.1:11435 \
python3 -m hdsim.run experiments/hd_main.yaml --cells '^b1_' --seeds 0-15 --out results_hd
python3 revision/leak_check.py --io-log results_hd/b1_A1-7b_D7/llm_io.jsonl
```

`experiments/hd_main.yaml` is the pre-registered spec (37 cells, 16 seeds; block 4 runs only with
`--after-gate`). Its sha256 is written into every trace; `--set KEY=VALUE` overrides are written to
`config_used.yaml` and must be reported as deviations. Finished seeds are skipped, never overwritten.
Episodes whose LLM fallback rate exceeds 0.2 are flagged `excluded` in `metrics.csv`.
