# Honeydrone deception techniques: comparison and choice (2026-12-16)

민성 (12/16): improve the honeydrone's deception from the literature, record the real model input and
output, and choose the final technique by experiment, improving it round by round.

## Why
Live 7B runs (4c117b7, seeds 0-2): 68% of honeydrone replies were malformed and replaced by the default
honeypot image, so most of the "deception" the attacker saw was not the LLM's. Attack effort on
honeydrones was at chance (effort_lift 1.04).

## Techniques compared (experiments/hd_deception.yaml, round 1)
| cell | technique | source |
|---|---|---|
| dt0_default-image | scripted emulation only | HoneyDrone, Daubert et al., NOMS 2018 |
| dt1_llm-persona | LLM writes each reply from the drone's state | shelLM, Sladic et al., EuroS&PW 2024 (arXiv 2309.00155) |
| dt2_persona-memory | + session state: identity values already sent are kept (`persona_memory`) | HoneyGPT, Wang et al., arXiv 2406.01882 |
| dt3_persona-memory-repair | + one repair pass before the default image answers (`repair: 1`) | protocol deviations fingerprint honeypots: Vetterl and Clayton, WOOT 2018 |

Planned for later rounds, once round 1 shows where the attacker still tells them apart: lures
(honeytokens, Spitzner 2003; our breadcrumb card S14) and role cues.

## Fixed before running (so the choice is not made after seeing results)
- Primary: `assess_discrimination` (the attacker analyst's stated verdicts; lower = it cannot tell
  honeydrones from genuine drones) and `effort_lift` (higher = more attack effort on honeydrones).
- Gates: `defender_malformed_rate` <= 0.10 and zero real compromise; fallback_rate <= 0.2 (exclusion).
- Tie-break: fewer defender tokens and lower honey reply delay.
- The attacker, attacker model, window, swarm size and seeds stay the same across cells.
- The repair pass's extra model time is on the attacker's clock (the attacker waits for it).

## Honesty rules
- Exploratory: reported as the selection study for the defender used in hd_main.yaml, not as a test.
- No technique sees evaluation labels; the repair reason names only the honeydrone's own state.
- All rounds and all cells are reported, including techniques that lost.
