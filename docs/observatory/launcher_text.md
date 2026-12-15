# Launcher page (:8791): wording to use

The launcher is `hdsim/launcher` (`python3 -m hdsim.launcher`), which replaces the PC-only
`~/observatory/live_run.py` page. This file fixes what its page says, so the page and the paper use the
same terms; `tests/hdsim/test_launcher.py` checks the page against it. Keep the page in English.

## Page title and opening paragraph

Title: **Start a live run**

Opening paragraph:

> Starts one simulated engagement and streams it to the dashboard at http://127.0.0.1:8790 as the
> models answer. An LLM attacker explores a drone swarm in which some drones are honeydrones; the
> honeydrones' defender model writes their replies. Everything runs inside the simulator: no real
> drone, radio or network is touched. Live runs are paced for watching (at most 5 s between
> events), so they take longer than batch runs; use `python3 -m hdsim.run` for paper results.

## Fields (label, then help text under it)

| Field | Label | Help text |
|---|---|---|
| attacker | Attacker | Scripted (fixed kill-chain order), single LLM (one call per decision) or planner–worker (a planner LLM sets intents, worker LLMs carry them out). |
| defender | Honeydrone defender | How honeydrones answer: no honeydrones, static decoy, expert rule, LLM per drone, or swarm planner with per-drone workers (proposed). |
| model | Model | Local Ollama model for both sides, e.g. qwen2.5:7b. Larger models answer better and slower; the dashboard shows calls, tokens and reasoning time. |
| io | Interaction level | Protocol level: the attacker sends MAVLink, shell and HTTP commands and reads the raw replies (medium-interaction honeypot). Action level: an action returns a fact without message text. |
| n_nodes | Swarm size | Drones in the swarm, ground control station not counted. |
| honey_ratio | Share of honeydrones | Fraction of drones that are honeydrones. |
| window | Engagement window (s) | Simulated seconds the attacker has. |
| seed | Seed | Same seed, same swarm and same random draws. |
| think | Model reasoning | Off: answer directly. On: the model reasons first (many more tokens, slower). |

## Button and status lines

- Button: **Start run** (not "Run demo" or "Launch").
- While running: `Running: <attacker> vs <defender>, <model>, seed <n>. Open the dashboard and pick this run at the bottom of the list.`
- Done: `Finished at <time>. Results saved in ~/observatory/runs_hd/<run id>.`
- Failed: `Stopped: <reason>. The Ollama server must answer at http://127.0.0.1:11435.`

## Words to avoid on the page

| Avoid | Use |
|---|---|
| wire, wire mode | protocol-level interaction |
| card, card mode | technique; action-level interaction |
| demo (for a real model run) | live run |
| story break | persona inconsistency |
| fake goal | decoy objective |
| taken | compromised |
