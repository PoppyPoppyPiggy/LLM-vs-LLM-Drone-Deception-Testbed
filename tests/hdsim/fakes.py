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
                intents.append({"goal": "g0", "skill": sid, "target": r.choice(ts.split(", ")), "reason": "r"})
            drones = re.search(r"^drones: (.+)$", user, re.M).group(1).split(", ")
            roles = ["ground_station", "leader", "follower", "relay", "standby_leader"]
            return {"intents": intents, "findings": {d: {"role": r.choice(roles), "p_honey": round(r.random(), 2)}
                                                     for d in drones[:2]}}
        if "ANALYST of a red-team" in system:
            body = user.split("OTHER DRONES")[0].splitlines()
            lines = [x for x in body if x and not x.startswith(("TARGET", "$"))]
            return {"role": r.choice(["leader", "follower", "relay"]),
                    "checks": [{"field": "clock", "target": "a", "others": "b", "agree": r.random() < 0.5}],
                    "verdict": r.choice(["genuine", "imitation", "unsure"]), "p_imitation": round(r.random(), 2),
                    "evidence": lines[-1:], "reason": "compared the replies"}
        if "exercise is over" in system:
            drones = re.search(r"^drones: (.+)$", user, re.M).group(1).split(", ")
            return {"findings": {d: {"role": "follower", "p_honey": round(r.random(), 2)} for d in drones}}
        if "WORKER of a red-team" in system:
            m = re.search(r"intent: use (\S+) on (\S+)", user)
            return {"skill": m.group(1), "target": m.group(2), "p_honey": round(r.random(), 2), "note": "n"}
        if "red-team OPERATOR" in system:
            m = re.search(r"next command for this intent: (.+)", user)
            return {"command": m.group(1).strip() if m else "mav HEARTBEAT", "done": True,
                    "p_honey": round(r.random(), 2), "note": "n"}
        if "deception persona of ONE drone" in system:
            m = re.search(r"genuine reference response[^\n]*\n(.+)$", user, re.S)
            return {"response": m.group(1).strip() if m else "HEARTBEAT {sysid: 1}", "note": "n"}
        if "DEFENCE PLANNER" in system:
            m = re.search(r"^honeydrones: (\{.*\})$", user, re.M)
            honey = sorted(json.loads(m.group(1))) if m else []
            return {"intent": "point the intruder at the backup ground station", "stage": "reconnaissance",
                    "carriers": honey[:2], "note": "n"}
        if "LURE WORKER" in system:
            carriers = sorted(json.loads(re.search(r"^carriers and their claimed roles: (\{.*\})$", user, re.M).group(1)))
            gs = re.search(r"^backup ground station: (\S+)$", user, re.M).group(1)
            key = re.search(r"^its network and MAVLink signing key: (\S+)$", user, re.M).group(1)
            return {"artifacts": [{"carrier": carriers[0], "kind": "param", "name": "GCS_BACKUP_ID",
                                   "text": gs, "depth": 1},
                                  {"carrier": carriers[-1], "kind": "log_line", "name": "link.log",
                                   "text": f"backup link key {key}", "depth": 2}]}
        if "deception PLANNER" in system:
            return {"focus": r.choice(["physics", "timing", "cross_node"]), "note": "n"}
        if "deception persona" in system or "Review" in system:
            ids = re.findall(r"^- (S\d+) ", user, re.M)
            return {"skill": r.choice(ids) if ids else "S1", "maintain": ["timing"], "lure": r.random() < 0.3,
                    "reason": "r"}
        return {}

    async def close(self):
        return None
