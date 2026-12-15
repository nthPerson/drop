"""The tools listener M serves, in the order `tools/list` shows them."""

from drop.server import mcp_read, mcp_write
from drop.server.mcp_tools import Tool

TOOLS: tuple[Tool, ...] = mcp_read.TOOLS + mcp_write.TOOLS
