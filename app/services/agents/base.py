from abc import ABC, abstractmethod
from typing import AsyncGenerator, Dict, Any, List, Optional

class BaseAgentRunner(ABC):
    """
    Abstract interface for all Agent Runners in Squad-Backend.
    Ensures that any implementation (Mock, LangGraph, AutoGen, CrewAI)
    can be swapped without changing API routes or frontend code.
    """

    @abstractmethod
    async def invoke(
        self,
        squad_id: str,
        user_id: str,
        prompt: str,
        agent_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        """
        Executes a one-shot deliberation or agent action.
        Returns a dictionary containing the final response, agent details, and any tool actions.
        """
        pass

    @abstractmethod
    async def stream_deliberation(
        self,
        squad_id: str,
        user_id: str,
        prompt: str,
        agent_id: Optional[str] = None,
        context: Optional[Dict[str, Any]] = None
    ) -> AsyncGenerator[Dict[str, Any], None]:
        """
        Streams deliberation events in real-time.
        Yields dictionaries with event types:
        - {"type": "thinking", "agent": "...", "content": "..."}
        - {"type": "tool_call", "agent": "...", "tool": "...", "params": {...}}
        - {"type": "token", "content": "..."}
        - {"type": "done", "final_message": "..."}
        """
        pass
