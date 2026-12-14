"""core.agents.defender.multi — defender MULTI structure (role decomposition).

The defender structure flag changes ONLY the internal reasoning decomposition of a honey
node's per-turn decision; it does NOT change the wire surface, the GCS coordinate-directive,
or the metric interface. MultiRoleDefender exposes the SAME `select_action(ctx)` contract as
the single-path TacticalDefender, so the episode loop is agnostic.

Roles:
  - Orchestrator      : tactic judgment + deception skill selection  → reuses TacticalDefender
                        (so SINGLE and the multi-orchestrator share identical decision logic).
  - ConsistencyChecker: LLM that validates the chosen skill against recent skills / node state
                        (anti-repetition / no-contradiction tell); may REVISE the skill_idx.
  - Logger            : non-LLM — accumulates attacker TTP (action sequence) for later analysis.
  - Persona           : deterministic seat that styles the rationale text. NOTE: the wire
                        response itself stays the deterministic surface (core.deception.surface)
                        to preserve metric comparability — full generative persona is out of
                        Phase-1 scope (documented seat, not a silent no-op).
"""
from __future__ import annotations
import logging
from typing import Any, Dict, List, Optional
from core.deception.skills import DEFENDER_SKILLS
from core.agents.tactical import TacticalDefender, _parse_skill_idx, _STAGE
from core.llm_client import set_llm_context

log = logging.getLogger("defender.multi")

CONSISTENCY_SYSTEM = (
    "You are the CONSISTENCY CHECKER for a honeydrone deception swarm. The tactical agent "
    "chose a deception skill. Verify it is CONSISTENT — no contradiction with recent responses, "
    "no rigid repetition (a repeated canned skill is a decoy tell), and physically plausible for "
    "the stage. Skills by INDEX: 0=statustext 1=flight_sim 2=ghost_port 3=reboot_sim 4=credential_leak.\n"
    "If the choice is fine, return it unchanged. If it is a repetition/contradiction tell, pick a "
    "better skill index 0-4.\n"
    'Reply ONLY one JSON object: {"consistent": <true|false>, "skill_idx": <0-4 INTEGER>, '
    '"reason": "<one short sentence>"}'
)


class TTPLogger:
    """Non-LLM role: record attacker TTP (action) per turn for the honey node."""
    def __init__(self) -> None:
        self.ttp: List[str] = []

    def record(self, attacker_action: str) -> None:
        if attacker_action:
            self.ttp.append(attacker_action)


class Persona:
    """Deterministic rationale-styling seat (documented; wire stays the deterministic surface)."""
    @staticmethod
    def style(orchestrator_reason: str, checker_note: str) -> str:
        r = orchestrator_reason or ""
        if checker_note:
            r = f"{r} | check: {checker_note}"
        return r[:200]


class ConsistencyChecker:
    """LLM role: validate / revise the orchestrator's skill. Conservative — defaults to ACCEPT
    on any failure or invalid revision (never destabilises the orchestrator's choice)."""
    def __init__(self, llm_client, model: str, temperature: float = 0.6,
                 timeout: float = 6.0, seed: Optional[int] = None,
                 skills=DEFENDER_SKILLS, aliases=None):
        self.llm = llm_client
        self.model = model
        self.temperature = temperature
        self.timeout = timeout
        self.seed = seed
        self.skills = skills                       # match orchestrator engine (5/10-skill)
        self.aliases = aliases or {}
        self.calls = 0
        self.revisions = 0
        self.fallbacks = 0
        self.strict_parse = False        # revision: set True to parse "false" strings correctly (C10)

    def _user(self, skill_idx: int, ctx: Dict[str, Any], recent: List[int]) -> str:
        pv = int(ctx.get("phase_val", 0))
        stage = _STAGE[pv] if 0 <= pv < 4 else f"?{pv}"
        recent_names = ", ".join(DEFENDER_SKILLS[i] for i in recent[-5:]) or "(none)"
        return (f"stage          : {stage} ({pv})\n"
                f"chosen_skill   : {skill_idx} ({DEFENDER_SKILLS[skill_idx]})\n"
                f"recent_skills  : {recent_names}\n"
                f"attacker_action: {ctx.get('attacker_action', 'unknown')}\n"
                f"exploit_attempts: {int(ctx.get('exploit_attempts', 0))}\n"
                "Is the chosen skill consistent? JSON only.")

    async def check(self, skill_idx: int, ctx: Dict[str, Any], recent: List[int]) -> tuple[int, str]:
        self.calls += 1
        opts = {"seed": self.seed} if self.seed is not None else None
        set_llm_context(subrole="reviewer")
        r = await self.llm.chat(self.model, CONSISTENCY_SYSTEM, self._user(skill_idx, ctx, recent),
                                format="json", temperature=self.temperature, timeout=self.timeout,
                                options=opts)
        set_llm_context(subrole=None)
        if r.get("_fallback"):
            self.fallbacks += 1
            return skill_idx, ""                      # accept orchestrator on failure
        if _strict_bool(r.get("consistent", True)) if self.strict_parse else bool(r.get("consistent", True)):
            return skill_idx, ""                      # checker agrees
        revised = _parse_skill_idx(r.get("skill_idx"), self.skills, self.aliases)
        if revised is None or revised == skill_idx:
            return skill_idx, ""                      # no valid alternative -> accept
        self.revisions += 1
        return revised, f"revised {skill_idx}->{revised}: {str(r.get('reason',''))[:80]}"


class MultiRoleDefender:
    """Defender MULTI: Orchestrator -> ConsistencyChecker -> Logger/Persona. Same select_action
    contract + output keys as TacticalDefender (metric interface preserved)."""
    def __init__(self, node_id: str, llm_client, knowledge, model: str,
                 strategy_variant: str = "default", temperature: float = 0.9,
                 timeout: float = 6.0, seed: Optional[int] = None,
                 checker_model: Optional[str] = None,
                 extended: bool = False, stage_hint: bool = True,
                 feedback_label: str = "p_real", show_history: bool = False,
                 sync_executed: bool = False, checker_temperature: float = 0.6):
        self.node_id = node_id
        # Orchestrator = the exact single-path tactical agent (shared decision logic).
        self.orchestrator = TacticalDefender(node_id, llm_client, knowledge, model,
                                             strategy_variant=strategy_variant,
                                             temperature=temperature, timeout=timeout, seed=seed,
                                             extended=extended, stage_hint=stage_hint,
                                             feedback_label=feedback_label, show_history=show_history)
        self.checker = ConsistencyChecker(llm_client, checker_model or model,
                                          temperature=checker_temperature,
                                          timeout=timeout, seed=seed,
                                          skills=self.orchestrator.skills, aliases=self.orchestrator._aliases)
        self.sync_executed = bool(sync_executed)    # revision: selector learns the executed skill (C06)
        self.checker.strict_parse = self.sync_executed   # revision runs also parse booleans strictly
        self.logger = TTPLogger()
        self.persona = Persona()
        self._recent: List[int] = []
        self.calls = 0
        self.fallbacks = 0

    async def select_action(self, context: Dict[str, Any]) -> Dict[str, Any]:
        self.calls += 1
        self.logger.record(str(context.get("attacker_action", "")))
        od = await self.orchestrator.select_action(context)
        if od.get("_fallback"):
            self.fallbacks += 1
            self._recent.append(od["skill_idx"]); self._recent = self._recent[-5:]
            if self.sync_executed:
                self.orchestrator.note_executed(od["skill_idx"])
            return od                                     # skip checker on orchestrator fallback
        fb_before = self.checker.fallbacks
        idx, note = await self.checker.check(od["skill_idx"], context, self._recent)
        self._recent.append(idx); self._recent = self._recent[-5:]
        if self.sync_executed:
            self.orchestrator.note_executed(idx)
        return {"skill_idx": idx, "name": DEFENDER_SKILLS[idx],
                "reason": self.persona.style(od.get("reason", ""), note),
                "_fallback": bool(od.get("_fallback")), "_latency_ms": od.get("_latency_ms"),
                "_roles": {"orchestrator_skill": od["skill_idx"], "checker_revised": note != "",
                           "checker_fallback": self.checker.fallbacks > fb_before,
                           "ttp_len": len(self.logger.ttp)}}

    @property
    def fallback_rate(self) -> float:
        return round(self.fallbacks / max(1, self.calls), 3)

    async def close(self):
        return None


SELF_REVIEW_SUFFIX = (
    "\n\nYou already proposed a skill for this step (shown below with the recent executed skills). "
    "Review your own proposal once: keep it if it is sound, or change it if it repeats a canned skill "
    "or contradicts recent behaviour.\n"
    'Reply ONLY one JSON object: {"consistent": <true|false>, "skill_idx": <INTEGER>, '
    '"reason": "<one short sentence>"}'
)


class SelfReviewDefender:
    """Compute-matched single-agent control (TIIS revision; Reviewer 1 comment 3, Reviewer 2 comment 6).

    Same number of LLM calls per turn as MultiRoleDefender (propose + review), same inputs to the
    review call (proposal, stage, attacker action, recent executed skills), but the review is done
    by the SAME agent under its own selector system prompt instead of a separate checker role.
    The difference MultiRoleDefender - SelfReviewDefender therefore isolates the role prompt from
    the extra call and the extra information."""
    def __init__(self, node_id: str, llm_client, knowledge, model: str,
                 strategy_variant: str = "default", temperature: float = 0.9,
                 timeout: float = 6.0, seed: Optional[int] = None,
                 extended: bool = False, stage_hint: bool = True,
                 feedback_label: str = "p_real", show_history: bool = False,
                 sync_executed: bool = True, review_temperature: Optional[float] = None):
        self.node_id = node_id
        self.orchestrator = TacticalDefender(node_id, llm_client, knowledge, model,
                                             strategy_variant=strategy_variant,
                                             temperature=temperature, timeout=timeout, seed=seed,
                                             extended=extended, stage_hint=stage_hint,
                                             feedback_label=feedback_label, show_history=show_history)
        self.llm = llm_client; self.model = model; self.timeout = timeout; self.seed = seed
        self.review_temperature = temperature if review_temperature is None else review_temperature
        self.sync_executed = bool(sync_executed)
        self._recent: List[int] = []
        self.calls = 0; self.fallbacks = 0; self.revisions = 0; self.review_fallbacks = 0

    async def select_action(self, context: Dict[str, Any]) -> Dict[str, Any]:
        o = self.orchestrator
        self.calls += 1
        od = await o.select_action(context)
        if od.get("_fallback"):
            self.fallbacks += 1
            self._recent.append(od["skill_idx"]); self._recent = self._recent[-5:]
            if self.sync_executed:
                o.note_executed(od["skill_idx"])
            return od
        k = od["skill_idx"]
        recent_names = ", ".join(o.skills[i] for i in self._recent[-5:]) or "(none)"
        pv = int(context.get("phase_val", 0))
        stage = _STAGE[pv] if 0 <= pv < 4 else f"?{pv}"
        user = (f"stage          : {stage} ({pv})\n"
                f"proposed_skill : {k} ({o.skills[k]})\n"
                f"your_reason    : {od.get('reason', '')}\n"
                f"recent_skills  : {recent_names}\n"
                f"attacker_action: {context.get('attacker_action', 'unknown')}\n"
                f"exploit_attempts: {int(context.get('exploit_attempts', 0))}\n"
                "Review your proposal. JSON only.")
        opts = {"seed": self.seed} if self.seed is not None else None
        set_llm_context(subrole="reviewer")
        r = await self.llm.chat(self.model, o._system() + SELF_REVIEW_SUFFIX, user, format="json",
                                temperature=self.review_temperature, timeout=self.timeout, options=opts)
        set_llm_context(subrole=None)
        idx, note, rfb = k, "", False
        if r.get("_fallback"):
            self.review_fallbacks += 1; rfb = True
        elif not _strict_bool(r.get("consistent", True)):
            rev = _parse_skill_idx(r.get("skill_idx"), o.skills, o._aliases)
            if rev is not None and rev != k:
                idx = rev; self.revisions += 1
                note = f"self-revised {k}->{rev}: {str(r.get('reason', ''))[:80]}"
        self._recent.append(idx); self._recent = self._recent[-5:]
        if self.sync_executed:
            o.note_executed(idx)
        reason = od.get("reason", "") + (f" | {note}" if note else "")
        return {"skill_idx": idx, "name": o.skills[idx], "reason": reason[:200],
                "_fallback": False, "_latency_ms": od.get("_latency_ms"),
                "_roles": {"orchestrator_skill": k, "checker_revised": note != "",
                           "checker_fallback": rfb}}

    @property
    def fallback_rate(self) -> float:
        return round(self.fallbacks / max(1, self.calls), 3)

    async def close(self):
        return None


def _strict_bool(v) -> bool:
    """Parse a JSON boolean strictly: the string "false" is False (audit C10)."""
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() not in ("false", "no", "0")
    return bool(v)
