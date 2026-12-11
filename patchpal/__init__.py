"""PatchPal - A Python-native coding agent harness for regulated environments."""

__version__ = "1.0.5"

from patchpal.agent import create_agent, create_react_agent, create_tiny_agent
from patchpal.cli.autopilot import autopilot_loop
from patchpal.tools import (
    edit_file,
    read_file,
    run_shell,
    web_fetch,
    web_search,
    write_file,
)

__all__ = [
    "read_file",
    "edit_file",
    "write_file",
    "web_search",
    "web_fetch",
    "run_shell",
    "create_agent",
    "create_react_agent",
    "create_tiny_agent",
    "autopilot_loop",
]
