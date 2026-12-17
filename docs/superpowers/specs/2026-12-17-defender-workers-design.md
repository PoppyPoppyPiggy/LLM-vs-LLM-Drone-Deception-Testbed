# Defender planner and technique workers (design, 2026-12-17)

Status: direction chosen 12/17 (민성: multi-agent defence mirroring ARTEX, per drone and per swarm).
Full version with attack-surface tables and per-drone mapping: https://claude.ai/artifact/3MrgVQz8dN3o6TPAmEpzV3
Added since the first draft: an observer worker (commands a honeydrone received -> defence facts),
a hardening worker on genuine drones (signed link, revoke a decoy key once it is used; Optional Traps
arXiv 2611.19295), a defence lineage (attacker fact -> defence intent -> lure -> attacker uptake), and cell
e4 = e3 + hardening with link_auth signed.

민성 asked (12/17) to build the recent defender-LLM methods "as workers, one each".
A decision card asks whether that means (a) technique workers that cooperate on every reply
(recommended), (b) one technique per honeydrone with a mixed allocation, or (c) both.
This file describes (a); (b) is `2026-12-17-deception-allocation-design.md`, and (c) puts (b)'s
mixed allocation over the worker combinations below.

## Why

Rounds 7 to 10 made a single reply good: schema-bound messages, pinned identity and outcome fields,
persona memory, repair, a reply cache. Recent work improves the defender beyond one reply
(see the doc "Improving the honeydrone defender LLM", https://claude.ai/artifact/DbbiYd1H3Hwxcun9DNHLtf):

- state kept outside the model, the model only renders it (AgentSnare arXiv 2607.26998; Cantelli-Forti et al. arXiv 2611.34770);
- lures bundled as one scenario whose artifacts refer to each other (Beltrán-López et al. arXiv 2611.22589);
- feedback that deepens only when the attacker keeps probing (AgentTrap arXiv 2610.02869);
- credential and key shaped lures, which LLM attackers take far more often than people (Prinos et al. arXiv 2606.21037).

The attacker side is already planner, worker, operator and analyst. The defender side becomes the same
shape, so each method is one worker that can be switched on or off per cell.

## Roles

| Role | Model | When it runs | Reads | Writes |
| --- | --- | --- | --- | --- |
| Ledger worker | none (code) | before and after every honeydrone reply | swarm facts, each honeydrone's sent values | committed facts, one store for the whole swarm |
| Defense planner | LLM | event-driven, minimum gap (as `SwarmPlannerWorker._plan`): when the attacker's observed stage changes | stage of each honeydrone's exchanges, ledger, deception skill cards (S1 to S14, MITRE Engage based) | one scenario: 2 to 4 artifacts and which honeydrone carries each |
| Escalation worker | none (code) | per reply | probes by this attacker on this drone | depth 0, 1 or 2: which committed artifacts may appear |
| Reply worker (renderer) | LLM | per reply (today's `write_response`) | command, drone state, ledger slice, artifacts allowed at this depth | the protocol reply; schema, repair, cache unchanged |

Stage = the coarse kind of the attacker's recent commands on that drone: reconnaissance (heartbeat,
version, params, scan), control (arm, mode, takeoff, land) or mission (mission and waypoint commands).
It is read from commands the honeydrone itself received, never from evaluation labels.

Artifacts are protocol-level only: a parameter (for example a backup ground-station address), a
STATUSTEXT or log line, a radio peer entry, a mission item. Every artifact that names an asset points
at the existing isolated decoy ground station (S14 path); none names a genuine drone or the genuine GCS.

## Rules that keep it honest

- The ledger holds only the honeydrone's own configuration, values it already sent, and planner
  artifacts. Ground-truth labels (`eval.theta`) never enter it or any prompt.
- The reply worker may only state a ledger fact as committed; a value outside the ledger is checked
  by the existing `state_mismatch` and `contradicts` before it is committed.
- All defender model time stays on the attacker's clock (planner calls included), as today.
- Cells, metrics and gates are fixed before the run; the attacker code is not changed.

## Cells (round 11 proposal)

| Cell | Workers on | Note |
| --- | --- | --- |
| e0 | r10 best cell | baseline |
| e1 | + ledger worker (swarm-shared) | tests cross-drone consistency |
| e2 | + defense planner scenario lures | tests lure bundling |
| e3 | + escalation worker | tests staged feedback |
| e3h | e3 with the existing `deception_hint` framing on the attacker | attacker told decoys may exist; no new attacker code |

Seeds 0 to 9, n_nodes 10, link_auth open. Gates unchanged (malformed at most 0.10, real compromise 0).

## New measures

- cross-drone contradiction rate: one swarm fact (leader sysid, mission count, peer list) reported
  differently by two honeydrones, from the trace, honey vs genuine;
- lure uptake: attacker commands that name or target a planner artifact, and time to first uptake;
- depth reached per honeydrone; effort on honeydrones and decoy assets; takeovers (unchanged);
- defender cost: planner and reply calls, tokens, model time per honeydrone reply.

## Not in scope

Defensive prompt injection and taking the attacker's credentials (Mantis, AgentTrap counterattack):
offensive capability, left out. Fine-tuning a small constructor model (AgentSnare): later, if cost matters.
