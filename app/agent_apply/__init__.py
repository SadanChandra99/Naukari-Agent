"""AI agent for company / ATS application sites: observe the page -> ask the LLM for the next action -> validate -> act -> repeat.

The LLM only decides WHAT TO DO (which button, which field, in what order). Anything that is a fact about the candidate is resolved in code
from the profile (see actions.Executor), and every safety rule is enforced in code (guards.py), never only in the prompt.
"""
from app.agent_apply.loop import AgentApplyLoop, AgentUnavailable

__all__ = ["AgentApplyLoop", "AgentUnavailable"]
