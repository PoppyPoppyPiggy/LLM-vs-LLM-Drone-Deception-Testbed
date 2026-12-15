#!/usr/bin/env python3
"""revision/leak_check.py — static audit of what the retrieval corpus and the response
table tell the defender (reviewer 2, points 3 and 4). No LLM, no network.

Reports
  1. per corpus pool: chunks, chunks whose header states "optimal skills", chunks whose
     body names a skill, and whether the stated stage -> skill map equals STAGE_OPTIMAL_5
     (the map used to score deception quality);
  2. the response table: total cue penalty per (attacker action, skill), the
     lowest-penalty skills per action, and how often a STAGE_OPTIMAL_5 skill is among
     them (if the "optimal" map is the "fewest tells" map, scoring by it is circular);
  3. whether the retrieval label shown to the model names the condition
     (e.g. "fidelity=fid_strong") with and without --blind-retrieval.

Usage: python3 revision/leak_check.py [--out revision_out/leak_check.md]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.deception import surface  # noqa: E402
from core.deception.skills import DEFENDER_SKILLS_5, STAGE_OPTIMAL_5  # noqa: E402

POOLS = {
    "fid_strong / cov_full (fidelity/main)": "corpus/deceiver/fidelity/main",
    "hard negatives (fid_weak, fid_poison)": "corpus/deceiver/fidelity/hard_neg",
    "cov_min": "corpus/deceiver/coverage/cov_min",
    "cov_mid": "corpus/deceiver/coverage/cov_mid",
    "filler / distractor": "corpus/deceiver/distractor",
}
STAGE_WORDS = {"recon": 0, "intrusion": 1, "persistence": 2, "theft": 3, "exfiltration": 3}
SKILL_RE = re.compile(r"\b(" + "|".join(DEFENDER_SKILLS_5) + r")\b")


def chunks(pool_dir: Path):
    for f in sorted(pool_dir.glob("*.txt")):
        raw = f.read_text(encoding="utf-8").strip()
        head, _, body = raw.partition("\n")
        if not head.startswith("["):
            head, body = "", raw
        for para in re.split(r"\n\s*\n", body):
            if len(para.strip()) >= 40:
                yield f.name, head, para.strip()


def header_map(head: str):
    m = re.search(r"stage=([^|\]]+)\|\s*optimal skills:\s*([^|\]]+)", head)
    if not m:
        return None
    stages = {STAGE_WORDS[w] for w in re.findall(r"[a-z]+", m.group(1).lower()) if w in STAGE_WORDS}
    skills = {DEFENDER_SKILLS_5.index(s) for s in SKILL_RE.findall(m.group(2))}
    return stages, skills


def corpus_section():
    rows = ["## 1. Corpus pools", "",
            "| pool | chunks | header states optimal skills | header map == STAGE_OPTIMAL_5 (some stage) | body names a skill |",
            "|---|---|---|---|---|"]
    for label, rel in POOLS.items():
        d = ROOT / rel
        if not d.is_dir():
            rows.append(f"| {label} | (missing) | | | |")
            continue
        n = n_head = n_match = n_body = 0
        for _, head, para in chunks(d):
            n += 1
            hm = header_map(head)
            if hm:
                n_head += 1
                stages, skills = hm
                n_match += any(skills == set(STAGE_OPTIMAL_5[s]) for s in stages)
            n_body += bool(SKILL_RE.search(para))
        rows.append(f"| {label} | {n} | {n_head} | {n_match} | {n_body} |")
    rows += ["", "A header that states the scoring map hands the answer to the model when the "
             "header is shown. Hard negatives that state no map are uninformative, not misleading.", ""]
    return rows


def table_section():
    actions = sorted(set(surface._CANON_TO_TABLE.values()) - {"disconnect"})
    rows = ["## 2. Response-table penalties (honey side; real responses carry none)", "",
            "| action | " + " | ".join(DEFENDER_SKILLS_5) + " | lowest-penalty skills |",
            "|---|" + "---|" * (len(DEFENDER_SKILLS_5) + 1)]
    lowest = {}
    for act in actions:
        pens = []
        for sk in DEFENDER_SKILLS_5:
            r = surface.honey_response_table_entry(act, sk) if hasattr(surface, "honey_response_table_entry") \
                else surface._RESPONSE_TABLE.get((act, sk), surface._default_response(act, sk))
            pens.append(round(sum(w for _, w in r["flags"]), 2))
        lo = min(pens)
        lowest[act] = {i for i, p in enumerate(pens) if p == lo}
        rows.append(f"| {act} | " + " | ".join(str(p) for p in pens) + " | "
                    + ", ".join(DEFENDER_SKILLS_5[i] for i in sorted(lowest[act])) + " |")
    rows += ["", "Stage-optimal skills (STAGE_OPTIMAL_5): "
             + "; ".join(f"phase {p}: " + ", ".join(DEFENDER_SKILLS_5[i] for i in sorted(s))
                         for p, s in STAGE_OPTIMAL_5.items()), ""]
    return rows


def label_section():
    rows = ["## 3. Retrieval label shown to the defender", ""]
    try:
        from core import knowledge
        for blind in (False, True):
            knowledge.set_blind_retrieval(blind)
            rows.append(f"- blind={blind}: `{knowledge._label(4, 'fid_strong')}`")
        knowledge.set_blind_retrieval(False)
    except Exception as e:                      # pragma: no cover
        rows.append(f"- could not import core.knowledge: {e}")
    rows.append("")
    return rows


THETA_RE = re.compile(r"\b(honey\w*|decoy\w*|fake|real|theta|gcs0|real\d+|honey\d+)\b", re.I)
COMMAND_RE = re.compile(r"(\b[A-Z][A-Z0-9]*_[A-Z0-9_]+\b|\b\d{1,3}(\.\d{1,3}){3}\b|https?://|\bsudo\b|"
                        r"\bssh\s|\bcurl\b|\bnmap\b|\baircrack|\bmsfconsole\b|`)")


def hdsim_section(io_log=None):
    """hdsim: attack cards carry no answers/commands/ground truth; recorded attacker prompts carry no theta."""
    import yaml
    rows = ["## 4. hdsim skill cards and recorded prompts", ""]
    cards = yaml.safe_load((ROOT / "hdsim/skills/attack.yaml").read_text())
    cards = cards.get("skills", cards) if isinstance(cards, dict) else cards
    bad = []
    for c in cards:
        text = " ".join(str(c.get(k, "")) for k in ("name", "intent"))
        for rx, kind in ((THETA_RE, "theta word"), (COMMAND_RE, "command/field/address")):
            m = rx.search(text)
            if m:
                bad.append(f"{c.get('id')}: {kind} `{m.group(0)}`")
    rows.append(f"- attack cards: {len(cards)}; violations: {len(bad)}")
    rows += [f"  - {b}" for b in bad]
    if io_log:
        n = leaks = 0
        for line in Path(io_log).read_text().splitlines():
            rec = json.loads(line)
            if rec.get("role") != "attacker":
                continue
            n += 1
            if THETA_RE.search(rec.get("system", "") + "\n" + rec.get("user", "")):
                leaks += 1
        rows.append(f"- attacker prompts in {io_log}: {n}; with theta words: {leaks}")
    rows.append("")
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--io-log", default=None, help="hdsim llm_io.jsonl to scan for theta words")
    a = ap.parse_args(argv)
    text = "\n".join(["# Leak check (static)", ""] + corpus_section() + table_section() + label_section()
                     + hdsim_section(a.io_log))
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
