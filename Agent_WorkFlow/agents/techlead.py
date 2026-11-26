"""Tech Lead agent implementation (id='tech-lead', display='Tech Lead')."""

from __future__ import annotations

from agents.base import BaseAgent, load_agent_profile, load_agent_prompt
from llm.client import LLMClient
from tools.registry import ToolRegistry


class TechLeadAgent(BaseAgent):
    """Architecture, backend systems, and production outage lead agent."""

    def __init__(
        self,
        *,
        llm_client: LLMClient | None = None,
        tools: ToolRegistry | None = None,
        profile_overrides: dict | None = None,
    ) -> None:
        profile = load_agent_profile("tech_lead.json")
        if profile_overrides:
            profile.update(profile_overrides)
        prompt = load_agent_prompt("tech_lead.md")
        super().__init__(profile=profile, system_prompt=prompt, llm_client=llm_client, tools=tools)
