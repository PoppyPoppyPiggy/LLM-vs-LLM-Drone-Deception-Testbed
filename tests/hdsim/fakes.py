"""Test doubles shared by hdsim tests. FakeLLM answers by the prompt's role and records prompts."""
import json
import random
import re

from core import llm_client


class FakeLLM:
    def __init__(self, script=None, seed=0):
        self.log = []
        self.rng = random.Random(seed)
        self.script = list(script or [])     # optional queued raw dicts, consumed first

    async def chat(self, model, system, user, **kw):
        self.log.append({"model": model, "system": system, "user": user, **kw})
        llm_client._record_call(model, 1.0, {"prompt_eval_count": len(user) // 4, "eval_count": 10})
        if self.script:
            out = self.script.pop(0)
            if out is None:
                return {"_fallback": True, "_error": "JSONDecodeError", "_latency_ms": 1.0, "_raw": "{"}
            return {**out, "_fallback": False, "_latency_ms": 1.0, "_raw": json.dumps(out)}
        out = self._default(system, user)
        return {**out, "_fallback": False, "_latency_ms": 1.0, "_raw": json.dumps(out)}

    def _default(self, system, user):
        r = self.rng
        if "PLANNER of a red-team" in system:
            pairs = re.findall(r"^- ([A-Z]\d+) .*-> targets: (.+)$", user, re.M)
            intents = []
            for sid, ts in pairs[:3]:
                intents.append({"goal": "g0", "skill": sid, "target": ts.split(", ")[0], "reason": "r"})
            drones = re.search(r"^drones: (.+)$", user, re.M).group(1).split(", ")
            return {"intents": intents, "p_honey": {d: round(r.random(), 2) for d in drones[:2]}}
        if "WORKER of a red-team" in system:
            m = re.search(r"intent: use (\S+) on (\S+)", user)
            return {"skill": m.group(1), "target": m.group(2), "p_honey": round(r.random(), 2), "note": "n"}
        if "deception PLANNER" in system:
            drones = re.findall(r"\b(d\d+):", user)
            return {"mission": "m1", "roles": {d: "survey" for d in drones}, "share_credentials": True}
        if "deception persona" in system or "Review" in system:
            ids = re.findall(r"^- (S\d+) ", user, re.M)
            return {"skill": r.choice(ids) if ids else "S1", "maintain": ["timing"], "reason": "r"}
        return {}

    async def close(self):
        return None
