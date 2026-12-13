"""Backwards-compatible pack constants."""

from .orchestrator_captain_pack import DEFAULT_POLICY, build_orchestrator_pack

ORCHESTRATOR = build_orchestrator_pack(DEFAULT_POLICY)
