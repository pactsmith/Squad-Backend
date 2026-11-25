from app.config import settings
from .base import BaseAgentRunner
from .mock_runner import MockAgentRunner
from .langgraph_adapter import LangGraphAgentRunner

class AgentRunnerService:
    def __init__(self):
        self._mock_runner = MockAgentRunner()
        self._langgraph_runner = LangGraphAgentRunner()

    def get_runner(self) -> BaseAgentRunner:
        if settings.AGENT_ENGINE.lower() == "langgraph":
            return self._langgraph_runner
        return self._mock_runner

runner_service = AgentRunnerService()
