"""Swarm twin: ArduPilot SITL drones over an OMNeT++/INET mesh (docs/superpowers/specs/2026-12-17-swarm-twin-sitl-inet-design.md).

hdsim talks to the twin only through the gateway protocol in protocol.py. A probe carries sizes, never
command content: the attacker's commands never reach a flight stack (AGENTS.md; spec section 2).
"""
