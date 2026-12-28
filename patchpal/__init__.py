"""PatchPal - A Python-native coding agent harness for regulated environments."""

__version__ = "1.2.1"

import logging


class _ModelCostMapFetchFilter(logging.Filter):
    """Hide LiteLLM's background model cost map download warnings.

    LiteLLM fetches the latest cost map from GitHub in a background thread at import and
    logs each failed attempt, which prints over the interactive prompt. The bundled map is
    used if every attempt fails, so the warnings are harmless. Installed before LiteLLM is
    imported so the first attempt is covered too.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        return "model cost map" not in record.getMessage()


logging.getLogger("LiteLLM").addFilter(_ModelCostMapFetchFilter())

from patchpal.agent import create_agent, create_react_agent, create_tiny_agent  # noqa: E402
from patchpal.cli.autopilot import autopilot_loop  # noqa: E402
from patchpal.tools import (  # noqa: E402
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
