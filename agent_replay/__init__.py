"""Agent Replay: record, replay and fork LLM agent runs deterministically."""

from .agent import DEFAULT_SYSTEM_PROMPT, AgentResult, Toolbox, run_agent
from .canonical import canonicalize, field_diff, match_key, prompt_hash, request_hash
from .errors import AgentReplayError, ReplayMiss
from .mock_llm import MockLLM, assemble_stream
from .runner import (
    ReplayResult,
    RecordedRun,
    fork_run,
    record_scenario,
    reconstruct,
    replay_run,
    system_prompt_from_run,
)
from .scenarios import SCENARIOS, SCENARIO_BY_ID, Scenario
from .session import Session
from .shop import Outbox, Shop, clone_sandbox, seed_database
from .store import CassetteStore, Event, Run
from .tools import recorded_tool, use_session

__all__ = [
    "AgentReplayError",
    "AgentResult",
    "CassetteStore",
    "DEFAULT_SYSTEM_PROMPT",
    "Event",
    "MockLLM",
    "Outbox",
    "ReplayMiss",
    "ReplayResult",
    "RecordedRun",
    "Run",
    "SCENARIOS",
    "SCENARIO_BY_ID",
    "Scenario",
    "Session",
    "Shop",
    "Toolbox",
    "assemble_stream",
    "canonicalize",
    "clone_sandbox",
    "field_diff",
    "fork_run",
    "match_key",
    "prompt_hash",
    "record_scenario",
    "recorded_tool",
    "reconstruct",
    "replay_run",
    "request_hash",
    "run_agent",
    "seed_database",
    "system_prompt_from_run",
    "use_session",
]
