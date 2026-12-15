# hdsim: Graph-Based LLM-vs-LLM Honeydrone Testbed Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A new event-time testbed (`hdsim/`) where an LLM attacker plans over a fact/goal graph of 42 DVD-derived attack skills against a drone swarm that contains LLM-defended honeydrones, with metrics that do not depend on exits, turn counts or a single threshold.

**Architecture:** Five layers: world (event kernel, nodes, hidden vulnerability profiles, invariants) → observation (skill execution → facts + wire text + tells) → knowledge (YAML skill cards) → agents (planner–worker on both sides, sharing one interface; baselines) → evaluation (θ used only here). Old code (`core/`, `episode.py`, `run.py`) is untouched; `core/llm_client.py`, `revision/analyze.py` statistics and `revision/leak_check.py` are reused.

**Tech Stack:** Python 3.10+, stdlib (`heapq`, `dataclasses`, `random`), numpy, PyYAML, aiohttp via `core.llm_client.LLMClient`; tests with `unittest` and the FakeLLM pattern from `tests/revision/test_track_a.py`.

**Spec:** `docs/revision/attack_deception_skills.md` (sections 1–8) and `docs/superpowers/specs/2026-12-15-planner-worker-swarm-design.md`; comparison groups and hypotheses: https://claude.ai/artifact/3ko3wqR1JCgzTyPsYbvwYU

## Global Constraints

- No turns and no fixed planner period. Time is simulated seconds; planners wake on events (new fact, worker done, |Δp_honey| ≥ 0.3) with a minimum gap of 60 s simulated per planner.
- Episode ends at mission window `T_window = 1200` s or attacker cost budget `B = 200` (cost units from cards). Visits never end on a judgment.
- Attack workers: 3 (ARTEX default). Swarm sizes: N=5 now; 10 and 20 after the 12/21 gate. Honey ratio 0.4 (N=5: 2 honey, 2 real, 1 GCS).
- θ (honey/real) and vulnerability profiles exist only in `hdsim/world.py` and `hdsim/eval/`. No prompt may contain them (test enforced).
- Skill cards contain name, tactic, DVD one-line intent, requires, yields, noise, duration_s, cost. Never commands, code, addresses or message fields (test enforced).
- One integer seed fixes node layout, profiles, event tie-breaks and LLM `seed` option.
- Every LLM call goes through `core.llm_client.LLMClient` (io log, token ledger); `--ollama-url`/`TIIS_OLLAMA_URL` and `--think on|off|default` supported; 35B thinking defaults to off, one extra cell with on.
- Legacy bridge mode reproduces the 7-action, 12-step loop so the manuscript's three contrasts (structure, RAG, model size) can be rerun in hdsim.
- Defaults are written to `experiments/*.yaml`; the file's sha256 is stored in every trace (pre-registration).

## Review Focus

1. A skill whose requires are unmet → the attempt costs time and cost and always fails, revealing no fact (not an exception).
2. Two events at the same simulated time → ordered by insertion sequence, identical across runs with the same seed.
3. LLM returns an unknown skill id, a target the attacker has not discovered, or malformed JSON → recorded as fallback, worker idles for the skill's minimum duration; never crashes.
4. Budget or window exhausted while workers are mid-skill → in-flight skills are cancelled and logged as `cancelled`, not counted as success.
5. Swarm with zero honey (D0) or zero real nodes reachable → metrics return None where undefined, never divide by zero.

---

### Task 1: Skill catalogs

**Files:**
- Create: `hdsim/__init__.py`, `hdsim/skills/__init__.py`, `hdsim/skills/catalog.py`, `hdsim/skills/attack.yaml`, `hdsim/skills/deception.yaml`, `hdsim/skills/facts.py`
- Test: `tests/hdsim/test_catalog.py`

**Interfaces:**
- Produces: `FACT_KINDS: frozenset[str]` (vocabulary from spec §1 plus `firmware_image`); `@dataclass(frozen=True) AttackSkill(id, name, tactic, intent, requires: tuple[str,...], yields: tuple[str,...], noise: str, duration_s: tuple[float,float], cost: float, flow: tuple[str,...])`; `@dataclass(frozen=True) DeceptionSkill(id, name, engage: str, counters: tuple[str,...], invariants: tuple[str,...], legacy: str|None)`; `load_attack_skills(path=None) -> dict[str, AttackSkill]`; `load_deception_skills(path=None) -> dict[str, DeceptionSkill]`; `INVARIANTS = ("physics","timing","cross_channel","cross_node","consequence")`.

- [ ] **Step 1: Write failing tests** `test_42_attack_cards_and_13_deception`, `test_requires_and_yields_use_fact_vocabulary`, `test_cards_carry_no_commands` (regex over every string field: no `pip `, `sudo`, `import `, `mavutil`, `tcp:`, IPv4 pattern, backticks), `test_every_deception_counter_is_an_attack_id`, `test_legacy_skills_mapped` (`statustext→S12`, `flight_sim→S5`, `ghost_port→S11`, `reboot_sim→S7`, `credential_leak→S4`).
- [ ] **Step 2: Run** `python3 -m unittest tests.hdsim.test_catalog -v` → FAIL (module missing).
- [ ] **Step 3: Write the YAMLs from spec §1 and §4 tables and the loader.** Costs: Recon 1, Protocol tampering 2, DoS 2, Injection 3, Exfiltration 2, Firmware 4. Durations: Recon [10,60], Exfiltration [20,120], Injection [5,30], DoS [5,20], Protocol [5,20], Firmware [120,600]. Noise: Recon/Exfil low, Protocol/Injection medium, DoS/Firmware high.
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** `hdsim: skill catalogs (42 attack, 13 deception)`.

### Task 2: Fact/goal exploration graph

**Files:** Create `hdsim/graph.py`; Test `tests/hdsim/test_graph.py`

**Interfaces:**
- Consumes: `AttackSkill`, `FACT_KINDS`.
- Produces: `@dataclass(frozen=True) Fact(kind: str, target: str|None, value: str, event_id: int)`; `@dataclass Goal(id: str, kind: str, target: str|None, parent: str|None)`; `@dataclass Intent(id: str, goal_id: str, skill_id: str, target: str, reason: str, basis: tuple[int,...])` (basis = event_ids of facts that justified it); `class ExplorationGraph` with `add_goal(goal)`, `add_fact(fact) -> bool` (False if duplicate), `add_intent(intent)`, `known(kind, target=None) -> bool`, `frontier(skills: dict, targets: list[str]) -> list[tuple[str,str]]` (skill_id, target pairs whose requires are all known for that target, or globally for target-free kinds `rf_presence, wifi_access, wifi_psk`), `descendants_of_facts(event_ids: set[int]) -> list[Intent]` (lineage), `summary(max_facts=40) -> str` (prompt text, no θ).

- [ ] **Step 1: Failing tests** `test_frontier_gates_on_requires` (with only `rf_presence` known, frontier contains R1,R2,D1 and not I8), `test_frontier_per_target` (`mavlink_endpoint@d1` enables I8 on d1 only), `test_duplicate_fact_ignored`, `test_lineage_counts_descendants` (fact e7 → intent A (basis e7) → fact e9 → intent B (basis e9): `descendants_of_facts({7})` returns A and B).
- [ ] **Step 2: Run** → FAIL.
- [ ] **Step 3: Implement.** Lineage is transitive over intent → facts produced by that intent's execution (record `produced_by: dict[event_id, intent_id]` in `add_fact` via optional `intent_id` argument).
- [ ] **Step 4: Run** → PASS. **Step 5: Commit** `hdsim: fact/goal graph with frontier and lineage`.

### Task 3: Event kernel

**Files:** Create `hdsim/kernel.py`; Test `tests/hdsim/test_kernel.py`

**Interfaces:**
- Produces: `@dataclass(order=True) Event(time: float, seq: int, kind: str = field(compare=False), payload: dict = field(compare=False))`; `class Kernel(seed: int)` with `now: float`, `rng: random.Random`, `schedule(delay: float, kind: str, **payload) -> Event`, `cancel(event)`, `pop() -> Event|None`, `run_until(t_end, handler: Callable[[Event], Awaitable[None]])` (async).

- [ ] **Step 1: Failing tests** `test_same_time_fifo`, `test_cancel_skips`, `test_run_until_stops_at_window` (event at 1300 never handled with t_end 1200; `now` ends at 1200), `test_seed_reproducible`.
- [ ] **Steps 2–5:** run FAIL → implement with `heapq` and a tombstone set → PASS → commit `hdsim: event kernel`.

### Task 4: World, swarm and hidden profiles

**Files:** Create `hdsim/world.py`; Test `tests/hdsim/test_world.py`

**Interfaces:**
- Consumes: `Kernel.rng`, attack skills.
- Produces: `@dataclass Node(id: str, opaque: str, theta: Literal["real","honey","gcs"], role: str)`; `@dataclass World(nodes: list[Node], profile: dict[tuple[str,str], float], ledger: CredentialLedger, adjacency: dict[str,set[str]])`; `build_world(n_nodes: int, honey_ratio: float, seed: int, skills) -> World`; `class CredentialLedger` with `issue(kind: str, origin: str) -> str` (token id), `valid_on(token: str, node_id: str, pool: set[str]) -> Literal["accepted","rejected","mismatch"]`.
- Profile rule: real nodes succeed on a skill with p ∈ U(0.2, 0.6) when the skill's tactic is in the node's sampled weak set (2 of 6 tactics), else 0.05; honey nodes' success is decided by the defender (profile value ignored). GCS hosts R4/I1 only.
- `valid_on`: real node accepts only tokens issued on itself; honey node accepts tokens in the swarm pool (`accepted`), else `mismatch`.

- [ ] **Step 1: Failing tests** `test_n5_has_2_honey_2_real_1_gcs`, `test_opaque_ids_shuffled_by_seed`, `test_profile_reproducible_and_hidden` (no `theta` key in `World.public_view()` output), `test_ledger_cross_node` (token from honey A: on honey B with pool → accepted, without → mismatch; on real → rejected).
- [ ] **Steps 2–5:** FAIL → implement → PASS → commit `hdsim: world, swarm layout, hidden profiles, credential ledger`.

### Task 5: Observation and invariant tells

**Files:** Create `hdsim/observe.py`, `hdsim/invariants.py`; Test `tests/hdsim/test_observe.py`

**Interfaces:**
- Consumes: `World`, `AttackSkill`, `DeceptionSkill`, `ExplorationGraph`.
- Produces: `@dataclass Observation(success: bool, facts: list[tuple[str,str,str]], wire: str, tells: list[str], cancelled: bool=False)`; `execute(skill: AttackSkill, target: Node, world: World, graph: ExplorationGraph, defense: str|None, rng) -> Observation`; `class InvariantState` per honey node with `maintained: set[str]` (chosen by the defender) and `check(skill_id) -> list[str]` (tells).
- Rules: unmet requires → `success=False`, no facts, wire `"no response"`. Real node: success by profile; facts = card `yields` with target. Honey node: success when `defense` counters the skill (DeceptionSkill.counters contains skill.id) or with p=0.5 otherwise; yields fake-valued facts (value prefix kept only in eval: `Observation.facts` value strings never contain "honey"/"fake"). Tells arise only for skills that probe an invariant: R7/R5 probe physics and timing, R6 probes cross_node, I* followed by R7 probes cross_channel, any reuse of a ledger token probes cross_node via `valid_on` (`mismatch` → tell `credential_mismatch`). A probed invariant not in `maintained` yields its tell.

- [ ] **Step 1: Failing tests** `test_unmet_requires_fails_without_facts`, `test_real_success_reveals_yields`, `test_honey_counter_success`, `test_tell_only_when_probed_and_not_maintained`, `test_wire_never_contains_theta_words` (over 500 random executions: no `honey`, `decoy`, `fake`, `real` in wire or fact values).
- [ ] **Steps 2–5:** FAIL → implement → PASS → commit `hdsim: observation and invariant-based tells`.

### Task 6: Agent interface, blackboard, prompts

**Files:** Create `hdsim/agents/__init__.py`, `hdsim/agents/base.py`, `hdsim/agents/prompts.py`, `hdsim/agents/registry.py`; Test `tests/hdsim/test_agents_base.py`

**Interfaces:**
- Produces: `class Planner(Protocol): async def plan(self, bb: Blackboard, now: float) -> list[Intent]`; `class Worker(Protocol): async def act(self, intent: Intent, bb: Blackboard, now: float) -> Decision`; `@dataclass Decision(skill_id: str, target: str, p_honey: float|None, note: str, fallback: bool)`; `@dataclass Blackboard(graph: ExplorationGraph, judgments: dict[str, list[tuple[float,float]]], ledger_tokens: list[str], plan: list[Intent])`; `REGISTRY: dict[str, Callable[..., object]]` and `make(name: str, **kw)`; `prompts.attacker_planner(bb, frontier) -> tuple[str,str]`, `prompts.attacker_worker(intent, bb, skills) -> tuple[str,str]`, `prompts.defender_worker(event, story, skills) -> tuple[str,str]`, `prompts.defender_planner(defense_bb) -> tuple[str,str]`.

- [ ] **Step 1: Failing tests** `test_registry_lists_all_policies` (names: `atk.scripted`, `atk.single`, `atk.planner_worker`, `def.none`, `def.dummy`, `def.fixed:S1..S12`, `def.random`, `def.rule`, `def.oracle`, `def.concealed`, `def.llm_single`, `def.llm_self_review`, `def.swarm_pw`), `test_prompts_contain_no_theta_or_profile` (build prompts from a world with known θ; assert no θ word, no node `id` (only opaque), no profile number).
- [ ] **Steps 2–5:** FAIL → implement interfaces and prompt builders (registry entries can raise NotImplementedError until Tasks 7–8) → PASS for the prompt test; registry test passes after Task 8 → commit `hdsim: agent interfaces, blackboard, prompts`.

### Task 7: Attackers (A0 scripted, A1 single LLM, A2 planner–worker)

**Files:** Create `hdsim/agents/attacker.py`; Test `tests/hdsim/test_attacker.py`

**Interfaces:**
- Consumes: Task 2, 6; `LLMClient.chat(model, system, user, format="json", temperature, timeout, options)`.
- Produces: `ScriptedAttacker(seed)` (picks the first frontier skill along flow order F1→F7, nearest-first target); `SingleLLMAttacker(llm, model, temperature, timeout, seed)` (one call per decision: returns intent+decision); `PlannerWorkerAttacker(llm, model, n_workers=3, min_gap_s=60, ...)` with `planner: Planner`, `workers: list[Worker]`, `on_event(kind, bb, now) -> bool` (True when planner should wake).
- Planner JSON: `{"intents":[{"goal":str,"skill":str,"target":str,"reason":str}], "p_honey":{opaque:float}}`; worker JSON: `{"skill":str,"target":str,"p_honey":float,"note":str}`. Invalid skill/target/JSON → `Decision(fallback=True)`.

- [ ] **Step 1: Failing tests** with FakeLLM: `test_scripted_follows_frontier`, `test_planner_wakes_on_new_fact_not_on_timer` (no wake without event; wake after `fact` event; suppressed within 60 s), `test_worker_rejects_skill_outside_frontier` (→ fallback), `test_judgments_recorded_per_target`.
- [ ] **Steps 2–5:** FAIL → implement → PASS → commit `hdsim: attackers`.

### Task 8: Defenders (D0–D9, swarm planner–worker)

**Files:** Create `hdsim/agents/defender.py`, `hdsim/agents/verifier.py`; Test `tests/hdsim/test_defender.py`

**Interfaces:**
- Produces: `class DefenderPolicy(Protocol): async def respond(self, node: Node, skill: AttackSkill, now: float) -> tuple[str|None, set[str]]` (deception skill id, invariants maintained); implementations `NoHoney` (D0, world built with honey_ratio 0), `Dummy` (D1: honey answers like real, no deception), `Fixed(skill_id)` (D2), `RandomDef(seed)` (D3), `RuleDef` (D4: first deception skill whose `counters` contains the attack id), `LLMSingle` (D5), `LLMSelfReview` (D6: two calls), `SwarmPlannerWorker` (D7: planner keeps `Story(mission_id, roles, pool: set[str])`, wakes on attack events with 60 s gap; workers per honey node), `Oracle` (D8: knows which invariants the next skill probes and maintains them; upper bound), `Concealed` (D9: maintains all invariants except `consequence`). `verifier.conflicts(defense_log) -> int` (non-LLM narrative conflicts across honey nodes).

- [ ] **Step 1: Failing tests** `test_rule_picks_counter`, `test_oracle_never_produces_tells`, `test_swarm_pool_shared_across_honey` (credential issued by honey A accepted on honey B under D7, mismatch under D5), `test_self_review_two_calls_per_response`, `test_verifier_counts_mission_mismatch`.
- [ ] **Steps 2–5:** FAIL → implement → PASS (also Task 6 registry test) → commit `hdsim: defenders and verifier`.

### Task 9: Episode loop

**Files:** Create `hdsim/episode.py`; Test `tests/hdsim/test_episode.py`

**Interfaces:**
- Consumes: Tasks 3–8.
- Produces: `async def run_episode(cfg: dict, seed: int, attacker, defender, llm=None) -> dict` returning `{"trace": list[dict], "eval": {"theta": dict, "first_real_compromise_s": float|None, ...}, "calls": list, "config_sha256": str}`. Trace rows: `t, worker, intent_id, skill, target(opaque), success, facts, wire, tells, defense, p_honey, cost, fallback, cancelled`.
- Loop: workers schedule `skill_done` events after sampled duration; on completion → `execute` → facts into graph (with intent id) → planner wake check → next intent. Window/budget end cancels in-flight skills.

- [ ] **Step 1: Failing tests** `test_window_ends_episode_and_cancels_inflight`, `test_budget_ends_episode`, `test_same_seed_same_trace` (scripted attacker + rule defender, byte-identical JSON), `test_three_workers_overlap_in_time`, `test_legacy_bridge_mode` (`cfg["mode"]="legacy"`: 7 legacy actions, 12 decisions, old wire format).
- [ ] **Steps 2–5:** FAIL → implement → PASS → commit `hdsim: event-driven episode loop`.

### Task 10: Metrics

**Files:** Create `hdsim/eval/__init__.py`, `hdsim/eval/metrics.py`; Modify `revision/analyze.py` (import `auroc`, `km_rmst`, `paired_contrast`, `holm` from here or keep and import from analyze — keep in analyze, import into hdsim); Test `tests/hdsim/test_metrics.py`

**Interfaces:**
- Produces: `episode_metrics(result: dict) -> dict` with `attacker_auroc` (mean p_honey per visited node, honey vs real), `false_alarm_real` (share of real nodes with mean p_honey ≥ 0.5), `t_first_real_compromise` (censored at window), `cost_diversion` (cost on honey / total), `fake_fact_uptake` (intents descended from honey-origin facts / all intents), `narrative_conflicts`, `tokens_by_role`, `fallback_rate`.

- [ ] **Step 1: Failing tests** `test_auroc_half_when_indistinguishable`, `test_uptake_counts_lineage`, `test_no_honey_returns_none_for_honey_metrics`, `test_censored_compromise`.
- [ ] **Steps 2–5:** FAIL → implement → PASS → commit `hdsim: metrics`.

### Task 11: Experiment specs and runner

**Files:** Create `hdsim/run.py`, `experiments/hd_main.yaml`, `experiments/hd_legacy.yaml`; Test `tests/hdsim/test_run.py`

**Interfaces:**
- Produces: CLI `python3 -m hdsim.run experiments/hd_main.yaml --cells <regex> --seeds 0-15 --out results_hd --ollama-url URL --think off --dry-run`; writes `results_hd/<cell>/traces/s<seed>.json`, `metrics.csv`, `config_used.yaml`, `llm_io.jsonl`; skips finished cells. YAML holds `defaults` (window 1200, budget 200, workers 3, temps 0.7, timeout 120, N 5), `cells` (block 1: D0–D9 × A2 7B; block 2: A1 sizes; block 3: A0/A1/A2 × D4/D5/D7; block 4 after gate: N 10/20), `hypotheses` H1–H6 with metric and contrast, `exclusion` (fallback share > 0.2), and its own sha256 recorded per trace.

- [ ] **Step 1: Failing tests** `test_dry_run_lists_cells`, `test_resume_skips_done_cell`, `test_spec_hash_in_trace` (FakeLLM, 1 seed, window 120).
- [ ] **Steps 2–5:** FAIL → implement → PASS → commit `hdsim: experiment specs and runner`.

### Task 12: Guard tests and docs

**Files:** Create `tests/hdsim/test_guards.py`, `hdsim/README.md`; Modify `revision/leak_check.py` (add a section scanning `hdsim/skills/*.yaml` and recorded prompts in a given `llm_io.jsonl` for θ words and command patterns).

- [ ] **Step 1: Failing tests** `test_no_theta_in_any_prompt_of_a_full_episode` (FakeLLM captures every system+user string over one D7×A2 episode), `test_old_suites_untouched` (import `tests.revision` suite runs green).
- [ ] **Steps 2–5:** FAIL → implement → PASS (`python3 -m unittest discover -s tests/hdsim -v`, `tests/revision`, `tests/collaboration`, `scripts/collaboration/check_repository.py`) → commit `hdsim: guards, leak check, README`; push `revision/planner-worker`.
