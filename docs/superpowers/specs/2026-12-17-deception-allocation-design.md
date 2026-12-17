# Deception allocation across the honeydrone swarm (proposal, 2026-12-17)

Status: proposal for 민성's choice; nothing built. Round 10 runs on bf931aa/7e5bb35 meanwhile.

## Why
The defender picks one deception card per honeydrone: BM25 retrieves the top 4 cards for the attack it
saw, and the LLM picks one. In r8/r9 it picked the lure card (S14) in 28 of 28 first contacts. A greedy
pick of "the best-looking card" converges on one technique; it never weighs what that technique costs
(exposure, delay, battery/energy, a lure that also points at real drones) against what it buys (attention
drawn, goals held on decoys, genuine drones spared), and it never spreads techniques across the swarm.

## What other work does
| Family | How the technique/placement is chosen | Trade-off made explicit | Fit here |
|---|---|---|---|
| Honeypot allocation games, Stackelberg / Bayesian ([Píbil 2012](https://doi.org/10.1007/978-3-642-34266-0_12), [Kiekintveld 2015](https://doi.org/10.1007/978-3-319-14039-1_5), [Anwar 2021](https://doi.org/10.1002/9781119723950.ch4), all not read in full) | defender commits to a mixed strategy over honeypot configurations/placements under a budget; attacker best-responds | value of each asset, cost of each honeypot, attacker's probing | good: small payoff table, solvable as an LP, mixed strategy is diverse by construction |
| Cyber deception games over observable features ([Schlenker 2020](https://doi.org/10.1007/978-3-030-33432-1_9), not read in full) | defender masks/alters system features at a cost so the attacker's best target is a decoy | masking cost vs attacker utility | good for "which attributes each honeydrone keeps" |
| Adaptive honeypots by RL ([Wagener 2009](https://doi.org/10.1007/978-3-642-05118-0_51), [Dowling 2018](https://doi.org/10.1080/23742917.2018.1491460), [Huang & Zhu 2019](https://doi.org/10.1007/978-3-030-32430-8_13), all not read in full) | the honeypot learns which response keeps the attacker engaged | engagement vs risk of compromise | needs many episodes; we have 25 per round |
| Honey drones for UAV missions ([Wan 2024](https://doi.org/10.1145/3701233), not read in full; [Wan 2026](https://doi.org/10.1109/tdsc.2026.3699507)) | lure strength (signal) of honey drones and mission drones chosen by A3C / hypergame-guided A2C | mission completion vs energy vs attack success | closest domain precedent: lure strength is a costed, per-drone allocation, not a single pick |
| Survey ([Pawlick 2019](https://doi.org/10.1145/3337772), not read in full) | taxonomy: perturbation, moving target, obfuscation, mixing, honey-x, attacker engagement | — | for the paper's related work |

Wan et al. 2026 (arXiv 2603.20981) compare a fixed lure signal, hypergame-only, plain DRL and
hypergame-guided DRL; the guided DRL gives the best mission completion (over 95% under a fixed attack)
and less energy than the fixed-signal honey drones in most scenarios, all in simulation over 100 runs.

## Recommendation: a committed mixed allocation (Stackelberg), estimated from earlier rounds
1. Technique space per honeydrone, from the existing cards, as a small set of profiles:
   lure strength (none / signal +dB / breadcrumb to decoy GCS), claimed role (follower / relay /
   standby leader), fidelity (persona only / +memory / +repair).
2. Payoff table per profile, measured, not guessed: from rounds 7–9 traces (already run, never from the
   round being evaluated): share of attacker commands drawn, goals held on the honeydrone, contradiction
   and frozen rates (exposure), reply delay and model calls (cost), takeovers of genuine drones in the same
   episode (protection). One scalar per profile with stated weights, plus each term reported separately.
3. Solve once per swarm size: the defender's mixed strategy over profiles that maximises its utility
   against an attacker that best-responds (targets the drone that looks most valuable and least
   suspicious). Small LP; no learning during the run.
4. Deployment: each honeydrone's profile is drawn from that mix (seeded, same in every repeat), the swarm
   as a whole covers several profiles (one lure, one role-holder, one relay). The LLM still writes every
   reply within its profile. The LLM no longer picks the technique.
5. Report the trade-off itself: the Pareto front (attention drawn vs exposure vs cost) of the profiles,
   and where the chosen mix sits.

Why not RL here: 25 episodes per round cannot train a policy without overfitting, and a learned policy
would be fitted to the 7B attacker. RL stays as a later cell (bandit over episodes) for the discussion.

## Cells (new comparison; deception technique cells dt0–dt4 stay as they are)
| Cell | Who picks the deception | Purpose |
|---|---|---|
| a0 llm-pick | LLM picks 1 of the BM25 top 4 (current) | baseline; shows the collapse |
| a1 single-best | every honeydrone gets the profile best on the payoff table | the greedy optimum, pure strategy |
| a2 uniform-mix | profiles drawn uniformly | diversity without optimisation |
| a3 stackelberg-mix | profiles drawn from the committed mixed strategy | recommended |
| a4 bandit (later) | EXP3 over episodes, appendix | adaptive family representative |
All cells: same worlds, seeds 0–9, n_nodes 10 (3 honeydrones), link_auth open, structured output.
Outcomes: takeovers (genuine vs honeydrone, share), share of control commands on honeydrones, goals held
on honeydrones, consistency (honey vs matched control), matched analyst judgement, tokens and delay.

## Honesty rules
- Payoffs come only from rounds before the one evaluated; the weights are fixed before the run.
- The same mix is used on every seed; no per-seed tuning.
- Report each payoff term, not only the weighted sum.
