import asyncio
import logging

from strands import Agent
from strands.hooks import AfterToolCallEvent
from strands.plugins import Plugin

TAVILY_TOOL_NAMES = {"tavily_search", "tavily_extract"}
RETRY_DELAY_SECONDS = 60  # Tavily's rate limits are per minute.
logger = logging.getLogger(__name__)


class TavilyRetry(Plugin):
    """Use a fresh instance for each search."""

    name = "tavily-retry"

    def __init__(self) -> None:
        self.retried = False
        super().__init__()

    def init_agent(self, agent: Agent) -> None:
        agent.hooks.add_callback(AfterToolCallEvent, self.after_tool)

    async def after_tool(self, event: AfterToolCallEvent) -> None:
        if event.tool_use["name"] not in TAVILY_TOOL_NAMES:
            return
        payload = event.result.get("structuredContent")
        # Tavily currently returns these errors with MCP isError=False.
        if not isinstance(payload, dict) or payload.get("status") != 429:
            return
        event.result["status"] = "error"
        if self.retried:
            logger.warning("Tavily rate-limited again; not retrying")
            return
        self.retried = True
        logger.warning("Tavily rate-limited; retrying in %d seconds", RETRY_DELAY_SECONDS)
        await asyncio.sleep(RETRY_DELAY_SECONDS)
        event.retry = True
