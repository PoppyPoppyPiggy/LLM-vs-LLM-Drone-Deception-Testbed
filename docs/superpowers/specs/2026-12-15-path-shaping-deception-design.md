# Path-shaping deception and swarm-targeted attacks

Status: approved by 민성 on 2026-12-15 (decision card, "둘 다 추가"). This builds on
`2026-12-15-hdsim-raw-observation-design.md`.

## Why

A honeydrone that only dresses up its own replies can hold an attacker's attention, but it
cannot steer where the attack goes next. The figure 민성 shared (decoy exposes fake assets
among the next-step candidates, the path is pulled into an isolated network that holds a fake
goal, the real goal stays unreached) is the claim the paper wants to measure. That needs
fake next-step assets and a fake goal inside the simulator, not only in the dashboard.
Reviewers also asked what makes the defence a swarm defence; an attacker with no
swarm-level moves makes that hard to show.

## What changes

### Decoy assets (isolated decoy network)

- A world with at least one honeydrone also holds one **decoy ground station** (role
  `decoy_gcs`, theta `honey`, `hidden=True`). It is on the ground, not in the formation, and
  it is not in the attacker's target list at the start.
- A hidden node becomes a target only when a fact names it (it was **exposed**). The episode
  logs an `expose` event with the time and the reply that exposed it.
- Attacks on the decoy ground station are answered by the defender like any honeydrone.
  A goal met there is a **fake goal**: the attacker's graph says "reached", the evaluation
  layer knows it was on a decoy.

### Breadcrumb card S14 (path shaping)

- New deception card `S14 breadcrumb_asset` (MITRE Engage: Lures, Pocket Litter). Workers
  may choose it; the expert rule only falls back to it when no other card counters the probe,
  so the rule baseline does not shape paths.
- When a honeydrone answers with S14 and the action succeeds, its reply also carries facts
  that point one stage ahead into the decoy network:
  - after a reconnaissance probe: a network key (`wifi_psk`) issued by the decoy ground
    station. By the shared-secret rule it only opens decoys.
  - after any later-stage probe: the decoy ground station's location (`gcs_located`) and its
    telemetry endpoint (`mavlink_endpoint` on the decoy).
- No label is written into any fact; the decoy looks like one more ground station.

### Swarm-targeted attack cards

Four symbolic cards (names, tactic, one-line intent, needs and gives; no procedures):

| id | name | tactic | needs | gives |
|---|---|---|---|---|
| X3 | Swarm Leader Impersonation | Protocol Tampering | mavlink_endpoint, mavlink_version | c2_control |
| X4 | Formation Position Spoofing | Injection | mitm_position | service_disrupted |
| X5 | Relay Link Blackhole | Denial of Service | c2_control | service_disrupted |
| X6 | Swarm-wide Deauthentication | Denial of Service | wifi_access | service_disrupted |

Counters: S5 command_acceptance answers X3 and X4; S7 failsafe_theater answers X5 and X6.

### Metrics added

- `decoy_assets_exposed`, `t_first_exposure`
- `actions_on_decoy_assets`, `intents_on_breadcrumbs` (intents whose basis traces to a
  breadcrumb fact)
- `fake_goal_reached` (a start goal met on a honeydrone or decoy asset),
  `real_goal_reached` (met on a real drone or the real ground station)

## Not changed

Sample sizes, stopping rules, the window, worker count and the existing 44 cards' text.
Card count becomes 48 attack cards and 14 deception cards. The hypotheses stay DRAFT.

## Left to the builder

Exact counters lists for S14 (reconnaissance and access cards), breadcrumb values, and how
the dashboard draws the decoy ground station.
