import argparse
import os
import sys
import warnings
from pathlib import Path

from prompt_toolkit import prompt as pt_prompt
from prompt_toolkit.application import get_app
from prompt_toolkit.completion import Completer, Completion, PathCompleter, merge_completers
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.key_binding import KeyBindings
from rich.console import Console
from rich.markdown import Markdown

from patchpal.agent import PatchPalAgent, create_agent, create_react_agent
from patchpal.config import DEFAULT_MODEL, config
from patchpal.tools import audit_logger, set_require_permission_for_all
from patchpal.tools.common import reset_operation_counter


def _sanitize_for_logging(text: str) -> str:
    """Sanitize text for logging by removing problematic Unicode characters.

    This prevents UnicodeEncodeError on Windows when logging text with
    emojis or other characters that use surrogate pairs.

    Args:
        text: Input text that may contain problematic Unicode

    Returns:
        Sanitized text safe for logging
    """
    # On Windows, emojis can be represented as surrogate pairs which can't be encoded in UTF-8
    # Strategy: encode to bytes using 'surrogatepass' to preserve surrogates,
    # then decode back using 'replace' to convert them to replacement characters
    try:
        # This handles surrogate pairs on Windows by replacing them with �
        encoded = text.encode("utf-8", errors="surrogatepass")
        return encoded.decode("utf-8", errors="replace")
    except (UnicodeEncodeError, UnicodeDecodeError):
        # Fallback: just remove problematic characters entirely
        return text.encode("utf-8", errors="ignore").decode("utf-8", errors="ignore")


def _format_cost(value: float) -> str:
    """Format cost with smart precision.

    Args:
        value: Cost in dollars

    Returns:
        Formatted cost string (e.g., "0.0234" or "0.00145")
    """
    if value == 0:
        return "0.00"
    magnitude = abs(value)
    if magnitude >= 0.01:
        return f"{value:.2f}"
    else:
        # For very small costs, show more decimal places
        import math

        return f"{value:.{max(2, 2 - int(math.log10(magnitude)))}f}"


def _print_cost_statistics(
    agent, total_tokens: int, show_header: bool = False, show_disclaimer: bool = False
):
    """Print cost statistics section.

    Args:
        agent: PatchPalAgent instance
        total_tokens: Total token count for calculating averages
        show_header: If True, print a section header
        show_disclaimer: If True, show disclaimer about checking provider bills
    """
    if agent.cumulative_cost > 0:
        if show_header:
            print("\n  \033[1;36mCost Statistics\033[0m")
        print(f"  Session cost: ${_format_cost(agent.cumulative_cost)} (estimated)")

        # Check if using GovCloud pricing
        from patchpal.agent.function_calling import _is_govcloud_bedrock

        if agent.model_id.startswith("bedrock/") and _is_govcloud_bedrock(agent.model_id):
            print("  \033[2m(Using AWS GovCloud pricing: ~1.2x commercial rates)\033[0m")

        if show_disclaimer:
            print(
                "  \033[2m(Calculated from token counts - check provider bill for exact cost)\033[0m"
            )

        # Show cost breakdown if we have token data
        if total_tokens > 0:
            cost_per_1k = (agent.cumulative_cost / total_tokens) * 1000
            print(f"  Average: ${_format_cost(cost_per_1k)} per 1K tokens")
    elif agent.total_llm_calls > 0:
        # Model might not have pricing data (e.g., local Ollama)
        if show_header:
            print()
        print("  \033[2mCost tracking unavailable (no pricing data for this model)\033[0m")


def _print_session_summary(agent, show_detailed: bool = False):
    """Print session statistics summary.

    Args:
        agent: PatchPalAgent instance
        show_detailed: If True, show detailed breakdown; if False, show compact summary
    """
    # Guard against missing attributes (e.g., in tests with mock agents)
    if (
        not hasattr(agent, "total_llm_calls")
        or not isinstance(agent.total_llm_calls, int)
        or agent.total_llm_calls == 0
    ):
        return

    print("\n" + "=" * 70)
    print("\033[1;36mSession Summary\033[0m")
    print("=" * 70)
    print(f"  LLM calls: {agent.total_llm_calls}")

    # Show token usage if available
    has_usage_info = (
        hasattr(agent, "cumulative_input_tokens")
        and hasattr(agent, "cumulative_output_tokens")
        and (agent.cumulative_input_tokens > 0 or agent.cumulative_output_tokens > 0)
    )
    if has_usage_info:
        total_tokens = agent.cumulative_input_tokens + agent.cumulative_output_tokens
        print(f"  Total tokens: {total_tokens:,}")

        # Show cache hit rate if caching was used (Anthropic/Bedrock)
        if (
            hasattr(agent, "cumulative_cache_read_tokens")
            and hasattr(agent, "cumulative_input_tokens")
            and agent.cumulative_cache_read_tokens > 0
        ):
            cache_hit_rate = (
                agent.cumulative_cache_read_tokens / agent.cumulative_input_tokens
            ) * 100
            print(f"  Cache hit rate (Anthropic): {cache_hit_rate:.1f}%")

        # Show OpenAI cache hit rate if caching was used
        if (
            hasattr(agent, "cumulative_openai_cached_tokens")
            and hasattr(agent, "cumulative_input_tokens")
            and agent.cumulative_openai_cached_tokens > 0
        ):
            cache_hit_rate = (
                agent.cumulative_openai_cached_tokens / agent.cumulative_input_tokens
            ) * 100
            print(f"  Cache hit rate (OpenAI): {cache_hit_rate:.1f}%")

    # Show cost statistics
    if has_usage_info:
        total_tokens = agent.cumulative_input_tokens + agent.cumulative_output_tokens
    else:
        total_tokens = 0

    if show_detailed:
        _print_cost_statistics(agent, total_tokens, show_header=False, show_disclaimer=False)
    else:
        # Show cost if available (compact version)
        if hasattr(agent, "cumulative_cost") and agent.cumulative_cost > 0:
            print(f"  Session cost: ${_format_cost(agent.cumulative_cost)} (estimated)")

    print("=" * 70)


class SkillCompleter(Completer):
    """Completer for skill names when input starts with /"""

    def __init__(self):
        self.repo_root = Path(".").resolve()

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor

        # Only complete if line starts with /
        if not text.startswith("/"):
            return

        # Get the text after the /
        word = text[1:]

        # Import here to avoid circular imports
        from patchpal.skills import discover_skills

        try:
            # Get all available skills
            skills = discover_skills(repo_root=self.repo_root)

            # Filter skills that match the current word
            for skill_name in sorted(skills.keys()):
                if skill_name.startswith(word):
                    # Calculate how much we need to complete
                    yield Completion(
                        skill_name,
                        start_position=-len(word),
                        display=skill_name,
                        display_meta=skills[skill_name].description[:60] + "..."
                        if len(skills[skill_name].description) > 60
                        else skills[skill_name].description,
                    )
        except Exception:
            # Silently fail if skills discovery fails
            pass


class SmartPathCompleter(Completer):
    """Path completer that works anywhere in the text, not just at the start."""

    def __init__(self):
        self.path_completer = PathCompleter(expanduser=True)

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor

        # Find the start of the current path-like token
        # Look for common path prefixes: ./ ../ / ~/
        import re

        # Find all potential path starts
        path_pattern = r"(?:^|[\s])([.~/][\S]*?)$"
        match = re.search(path_pattern, text)

        if match:
            # Extract the path portion
            path_start = match.group(1)

            # Create a fake document with just the path for PathCompleter
            fake_doc = Document(path_start, len(path_start))

            # Get completions from PathCompleter
            for completion in self.path_completer.get_completions(fake_doc, complete_event):
                # Use the PathCompleter's start_position directly
                # It's already calculated correctly relative to the cursor
                yield Completion(
                    completion.text,
                    start_position=completion.start_position,
                    display=completion.display,
                    display_meta=completion.display_meta,
                )


def _get_version() -> str:
    """Get the PatchPal version string."""
    from patchpal import __version__

    return __version__


def _get_patchpal_dir() -> Path:
    """Get the patchpal directory for this repository.

    Returns the directory ~/.patchpal/repos/<repo-name>/ where repo-specific
    data like history and logs are stored.
    """
    repo_root = Path(".").resolve()
    home = Path.home()
    patchpal_root = home / ".patchpal" / "repos"

    # Use repo name (last part of path) to create unique directory
    repo_name = repo_root.name
    repo_dir = patchpal_root / repo_name

    # Create directory if it doesn't exist
    repo_dir.mkdir(parents=True, exist_ok=True)

    return repo_dir


def _create_prompt_bindings() -> KeyBindings:
    """Key bindings for inserting line breaks in the prompt (Enter still submits).

    - Backslash then Enter: works in every terminal with no setup. The backslash is
      replaced by the line break.
    - Escape then Enter: terminals can be configured to send this for Shift+Enter
      (most terminals send the same code for Shift+Enter as for Enter).
    """
    bindings = KeyBindings()

    @Condition
    def _after_backslash():
        return get_app().current_buffer.document.text_before_cursor.endswith("\\")

    @bindings.add("enter", filter=_after_backslash)
    def _backslash_newline(event):
        buffer = event.current_buffer
        buffer.delete_before_cursor(1)
        buffer.insert_text("\n")

    @bindings.add("escape", "enter")
    def _escape_newline(event):
        event.current_buffer.insert_text("\n")

    return bindings


def _save_to_history_file(command: str, history_file: Path, max_entries: int = 8000):
    """Append a command to the persistent history file.

    This allows users to manually review their command history,
    while keeping InMemoryHistory for session-only terminal scrolling.

    Keeps only the last max_entries commands to prevent unbounded growth.
    """
    try:
        from datetime import datetime

        # Read existing entries
        entries = []
        if history_file.exists():
            with open(history_file, "r", encoding="utf-8") as f:
                lines = f.readlines()
                # Each entry is 2 lines (timestamp + command)
                for i in range(0, len(lines), 2):
                    if i + 1 < len(lines):
                        entries.append((lines[i], lines[i + 1]))

        # Add new entry
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        entries.append((f"# {timestamp}\n", f"+{command}\n"))

        # Keep only last N entries
        entries = entries[-max_entries:]

        # Write back
        with open(history_file, "w", encoding="utf-8") as f:
            for ts, cmd in entries:
                f.write(ts)
                f.write(cmd)
    except Exception:
        # Silently fail if history can't be written
        pass


def main():
    """Main CLI entry point for PatchPal."""
    # Suppress warnings to keep CLI clean (e.g., Pydantic, deprecation warnings from dependencies)
    warnings.simplefilter("ignore")

    # Parse command-line arguments
    parser = argparse.ArgumentParser(
        description="PatchPal - Claude Code Clone",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"""
Examples:
  patchpal                                    # Use default model
  patchpal --model openai/gpt-4o              # Use GPT-4o
  patchpal --model anthropic/claude-opus-4    # Use Claude Opus
  patchpal --model ollama_chat/llama3.1            # Use Ollama (local, no API key!)
  PATCHPAL_MODEL=openai/gpt-4o patchpal       # Use environment variable

Supported models: Any LiteLLM-supported model
  - Anthropic: {DEFAULT_MODEL} (default), anthropic/claude-opus-4-5, etc.
  - OpenAI: openai/gpt-4o, openai/gpt-3.5-turbo, etc.
  - Ollama (local): ollama_chat/llama3.1, ollama_chat/codellama, ollama_chat/deepseek-coder, etc.
  - Others: See https://docs.litellm.ai/docs/providers
        """,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {_get_version()}",
        help="Show program's version number and exit",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="LiteLLM model identifier (e.g., openai/gpt-4o, anthropic/claude-opus-4, ollama_chat/llama3.1). "
        "Can also be set via PATCHPAL_MODEL environment variable.",
    )
    parser.add_argument(
        "--require-permission-for-all",
        action="store_true",
        help="Require permission for ALL operations including read operations (read_file, find, etc.). "
        "Use this for maximum security when you want to review every operation the agent performs.",
    )
    parser.add_argument(
        "--maximum-security",
        action="store_true",
        help="Enable maximum security mode: requires permission for ALL operations (including reads), "
        "restricts file access to repository only (PATCHPAL_RESTRICT_TO_REPO=true), "
        "and disables web access (PATCHPAL_ENABLE_WEB=false). "
        "This is a convenience flag that combines all security restrictions.",
    )
    args = parser.parse_args()

    # Set environment variables for maximum security mode
    # With dynamic config, these take effect immediately
    if args.maximum_security:
        os.environ["PATCHPAL_RESTRICT_TO_REPO"] = "true"
        os.environ["PATCHPAL_ENABLE_WEB"] = "false"

    # Set the require-permission-for-all flag if specified
    if args.require_permission_for_all or args.maximum_security:
        set_require_permission_for_all(True)

    # Determine model to use (priority: CLI arg > env var > default)
    model_id = args.model or config.MODEL

    # Parse litellm_kwargs from environment variable if set
    # Format: PATCHPAL_LITELLM_KWARGS='{"reasoning_effort": "high", "temperature": 0.7}'
    litellm_kwargs = None
    litellm_kwargs_env = config.LITELLM_KWARGS
    if litellm_kwargs_env:
        try:
            import json

            litellm_kwargs = json.loads(litellm_kwargs_env)
        except json.JSONDecodeError as e:
            print(f"\033[1;31m⚠️  Warning: Invalid PATCHPAL_LITELLM_KWARGS JSON: {e}\033[0m")
            litellm_kwargs = None

    # Discover custom tools from ~/.patchpal/tools/ and <repo>/.patchpal/tools/
    from patchpal.tools.tool_schema import discover_tools, list_custom_tools

    repo_root = Path(".").resolve()
    custom_tools = discover_tools(repo_root=repo_root)

    # Show custom tools info if any were loaded
    custom_tool_info = list_custom_tools(repo_root=repo_root)
    if custom_tool_info:
        tool_names = [name for name, _, _ in custom_tool_info]
        tools_str = ", ".join(tool_names)
        # Store for later display (after model info)
        custom_tools_message = (
            f"\033[1;36m🔧 Loaded {len(custom_tool_info)} custom tool(s): {tools_str}\033[0m"
        )
    else:
        custom_tools_message = None

    # Check if ReAct mode is enabled (for models without native function calling)
    use_react_mode = os.getenv("PATCHPAL_REACT_MODE", "false").lower() == "true"

    # Get enabled tools from environment variable (comma-separated list)
    enabled_tools_env = os.getenv("PATCHPAL_ENABLED_TOOLS")
    enabled_tools = None
    if enabled_tools_env:
        enabled_tools = [t.strip() for t in enabled_tools_env.split(",")]

    # Create the agent with the specified model and custom tools
    # LiteLLM will handle API key validation and provide appropriate error messages
    if use_react_mode:
        agent = create_react_agent(
            model_id=model_id,
            custom_tools=custom_tools,
            enabled_tools=enabled_tools,
            litellm_kwargs=litellm_kwargs,
        )
    else:
        agent = create_agent(
            model_id=model_id,
            custom_tools=custom_tools,
            enabled_tools=enabled_tools,
            litellm_kwargs=litellm_kwargs,
        )

        # Use TinyAgent for small context windows (PATCHPAL_TINY_MODE forces on/off).
        # Checked after creation so the limit reflects model detection (e.g., Bedrock ARNs).
        from patchpal.agent.tiny import TinyAgent, should_use_tiny_agent

        context_limit = getattr(getattr(agent, "context_manager", None), "context_limit", None)
        if (
            isinstance(agent, PatchPalAgent)
            and isinstance(context_limit, int)
            and should_use_tiny_agent(context_limit)
        ):
            agent = TinyAgent.from_agent(agent)

    # Get max iterations from environment variable or use default
    max_iterations = config.MAX_ITERATIONS

    # Create Rich console for markdown rendering
    console = Console()

    # Create completers for paths and skills
    path_completer = SmartPathCompleter()
    skill_completer = SkillCompleter()
    # Merge completers - skill completer takes precedence for / commands
    completer = merge_completers([skill_completer, path_completer])

    # Create in-memory history (within session only, no persistence)
    history = InMemoryHistory()

    # Get history file path for manual logging
    history_file = _get_patchpal_dir() / "history.txt"

    prompt_bindings = _create_prompt_bindings()

    print(" ╔═══════════════════════════════════════════════════════════╗")
    print(" ║  PatchPal - AI Coding and Automation Assistant  🤖        ║")
    print(" ╚═══════════════════════════════════════════════════════════╝")
    print(f"\nUsing model: {model_id}")

    # Show tiny agent indicator if active
    from patchpal.agent.tiny import TinyAgent

    if isinstance(agent, TinyAgent):
        reason = (
            "PATCHPAL_TINY_MODE=true"
            if config.TINY_MODE
            else f"context window {agent.context_manager.context_limit:,} ≤ {config.SMALL_CONTEXT_THRESHOLD:,}"
        )
        tool_names = ", ".join(t["function"]["name"] for t in agent._build_tools())
        print(f"\033[1;36m🔧 Tiny agent ({reason}): handoff compaction, selective reading\033[0m")
        print(f"\033[2m   Tools: {tool_names}\033[0m")

    # Show custom tools info if any were loaded
    if custom_tools_message:
        print(custom_tools_message)

    # Show litellm_kwargs info if set
    if litellm_kwargs:
        kwargs_str = ", ".join(litellm_kwargs.keys())
        print(f"\033[1;36m⚙️  LiteLLM parameters: {kwargs_str}\033[0m")

    # Show security mode indicators
    if args.maximum_security:
        print("\033[1;33m🔒 Maximum security mode enabled:\033[0m")
        print("   • Permission required for ALL operations (including reads)")
        print("   • File access restricted to repository only")
        print("   • Web access disabled")
    elif args.require_permission_for_all:
        print("\033[1;33m🔒 Permission required for ALL operations (including reads)\033[0m")

    # Show custom prompt indicator if set
    custom_prompt_path = config.SYSTEM_PROMPT

    if custom_prompt_path:
        print(f"\033[1;36m🔧 Using custom system prompt: {custom_prompt_path}\033[0m")

    # Show minimal tools mode indicator if active
    if config.MINIMAL_TOOLS:
        web_enabled = config.ENABLE_WEB
        if web_enabled:
            print(
                "\033[1;36m🔧 Minimal tools mode: 7 tools (read_file, read_lines, edit_file, write_file, run_shell, web_search, web_fetch)\033[0m"
            )
        else:
            print(
                "\033[1;36m🔧 Minimal tools mode: 5 tools (read_file, read_lines, edit_file, write_file, run_shell)\033[0m"
            )

    print(
        "\nType \033[1;33m'exit'\033[0m to quit or \033[1;33m'/help'\033[0m to see available commands.\n"
    )

    while True:
        try:
            # Flush any pending output to ensure clean prompt
            sys.stdout.flush()
            sys.stderr.flush()

            # Print separator and prompt on fresh line to ensure visibility
            # even if warnings/logs appear above
            print()  # Blank line for separation

            # Use prompt_toolkit for input with autocompletion
            # FormattedText: (style, text) tuples
            prompt_text = FormattedText([("ansibrightcyan bold", "You:"), ("", " ")])
            user_input = pt_prompt(
                prompt_text,
                completer=completer,
                complete_while_typing=False,  # Only show completions on Tab
                history=history,  # In-memory history for this session only
                key_bindings=prompt_bindings,
                prompt_continuation="     ",  # Align continuation lines with "You: "
            ).strip()

            # Normalize line endings; line breaks are kept in the prompt sent to the agent
            user_input = user_input.replace("\r\n", "\n").replace("\r", "\n")

            # Save command to history file for manual review. The file stores one line
            # per command, so line breaks are flattened to spaces here only.
            _save_to_history_file(user_input.replace("\n", " "), history_file)

            # Check for exit commands
            if user_input.lower() in ["exit", "quit", "q"]:
                # Show session statistics before exiting
                _print_session_summary(agent, show_detailed=False)

                # Log session statistics to audit log
                # Guard against missing/invalid attributes (e.g., in tests with mock agents)
                if (
                    hasattr(agent, "total_llm_calls")
                    and isinstance(agent.total_llm_calls, int)
                    and agent.total_llm_calls > 0
                ):
                    log_parts = [f"SESSION_END: {agent.total_llm_calls} LLM calls"]

                    if hasattr(agent, "cumulative_input_tokens") and hasattr(
                        agent, "cumulative_output_tokens"
                    ):
                        log_parts.append(
                            f"{agent.cumulative_input_tokens} input tokens, "
                            f"{agent.cumulative_output_tokens} output tokens"
                        )

                    if (
                        hasattr(agent, "cumulative_cache_read_tokens")
                        and agent.cumulative_cache_read_tokens > 0
                    ):
                        cache_hit_rate = (
                            (
                                agent.cumulative_cache_read_tokens
                                / agent.cumulative_input_tokens
                                * 100
                            )
                            if agent.cumulative_input_tokens > 0
                            else 0
                        )
                        log_parts.append(f"cache hit rate: {cache_hit_rate:.1f}%")

                    if hasattr(agent, "cumulative_cost") and agent.cumulative_cost > 0:
                        log_parts.append(f"cost: ${agent.cumulative_cost:.4f}")

                    audit_logger.info(", ".join(log_parts))

                # Log structured session end
                try:
                    from patchpal.tools.audit import log_session_end
                    from patchpal.tools.common import get_operation_count

                    log_session_end(total_operations=get_operation_count(), success=True)
                except Exception:
                    pass  # Don't fail if audit logging fails

                print("\nGoodbye!")

                # Clean up the browser if it was opened during the session.
                # An open Playwright browser keeps its own asyncio machinery
                # alive; closing it here releases the browser process/loop so
                # they don't linger into interpreter shutdown.
                try:
                    from patchpal.tools.browser_tools import _BrowserState

                    if _BrowserState.is_open():
                        _BrowserState.close(silent=True)
                except Exception:
                    pass  # Browser tools optional / already closed

                # Suppress the benign "Task exception was never retrieved"
                # warning that asyncio emits at shutdown: prompt_toolkit's
                # pending Application.run_async() task gets cancelled with a
                # KeyboardInterrupt during teardown, and nobody retrieves it.
                # This is cosmetic and happens AFTER all work is done.
                try:
                    import asyncio

                    _loop = asyncio.get_event_loop()
                    _loop.set_exception_handler(lambda loop, context: None)
                except Exception:
                    pass

                break

            # Handle /help command - show available commands
            if user_input.lower() in ["help", "/help"]:
                print("\n" + "=" * 70)
                print("\033[1;36mAvailable Commands\033[0m")
                print("=" * 70)
                print()
                print("  \033[1;33mBasic Commands:\033[0m")
                print("    exit, quit, q               Exit the session")
                print("    /help                       Show this help message")
                print()
                print("  \033[1;33mContext Management:\033[0m")
                print(
                    "    /status                     Show context window usage and token statistics"
                )
                print("    /context                    View all messages in conversation history")
                print(
                    "    /context <number>           View specific message by number (0=base system prompt)"
                )
                print("    /clear                      Clear conversation history (start fresh)")
                print("    /compact                    Manually trigger context compaction")
                print("    /prune                      Prune old tool outputs (keeps last 2 turns)")
                print()
                print("  \033[1;33mMCP (Model Context Protocol):\033[0m")
                print("    /mcp servers                List configured MCP servers")
                print(
                    "    /mcp tools [server]         List loaded MCP tools (optionally filter by server)"
                )
                print(
                    "    /mcp resources [server]     List available MCP resources (optionally filter by server)"
                )
                print(
                    "    /mcp prompts [server]       List available MCP prompts (optionally filter by server)"
                )
                print("    /mcp help                   Show MCP command help")
                print()
                print("  \033[1;33mSkills:\033[0m")
                print("    /skillname [args]           Invoke a skill (e.g., /commit)")
                print("    /list-skills                List available skills")
                print()
                print("  \033[1;33mTips:\033[0m")
                print("    • Use UP/DOWN arrows to navigate command history")
                print("    • Press TAB for path and skill name completion")
                print(
                    "    • End a line with \\ and press Enter (or press Esc, then Enter) for a line break"
                )
                print("    • Type your questions or requests naturally to the AI agent")
                print("    • Use Ctrl+C to cancel current input (not the entire session)")
                print()
                print("=" * 70 + "\n")
                continue

            # Handle /list-skills command - list available skills without LLM call
            if user_input.lower() in ["list-skills", "/list-skills"]:
                from patchpal.skills import list_skills as discover_all_skills

                skills = discover_all_skills(repo_root=Path(".").resolve())

                print("\n" + "=" * 84)
                print("Agent:")
                print("=" * 84)

                if not skills:
                    print()
                    print("No skills found.")
                    print()
                    print("To get started:")
                    print(
                        "  1. View examples: https://github.com/amaiya/patchpal/tree/main/examples/skills"
                    )
                    print("  2. Copy examples to your personal skills directory:")
                    print("     mkdir -p ~/.patchpal/skills")
                    print("     # Download and copy skills from the examples folder")
                    print(
                        "  3. Or create your own skill in ~/.patchpal/skills/<skill-name>/SKILL.md"
                    )
                    print()
                    print("=" * 84 + "\n")
                    continue

                print()
                print(f"Here are the {len(skills)} available skills:")
                print()
                for i, skill in enumerate(skills, 1):
                    desc = skill.description
                    # Yellow number, bold cyan /skillname
                    print(f"  \033[1;33m{i}\033[0m \033[1;36m/{skill.name}\033[0m - {desc}")
                print()
                print(
                    "You can invoke these skills by typing \033[1;36m/skillname\033[0m (e.g., \033[1;36m/commit\033[0m) or just ask"
                )
                print("naturally and I'll use the appropriate skill.")
                print()
                print("=" * 84 + "\n")
                continue

            # Handle /status command - show context window usage
            if user_input.lower() in ["status", "/status"]:
                stats = agent.context_manager.get_usage_stats(
                    agent.messages, actual_prompt_tokens=agent.last_prompt_tokens
                )

                print("\n" + "=" * 70)
                print("\033[1;36mContext Window Status\033[0m")
                print("=" * 70)
                print(f"  Model: {model_id}")

                # Show context limit info
                override = config.CONTEXT_LIMIT
                if override:
                    print(
                        f"  \033[1;33m⚠️  Context limit overridden: {stats['context_limit']:,} tokens (PATCHPAL_CONTEXT_LIMIT={override})\033[0m"
                    )
                else:
                    print(f"  Context limit: {stats['context_limit']:,} tokens (model default)")

                print(f"  Messages in history: {len(agent.messages)}")
                print(f"  System prompt: {stats['system_tokens']:,} tokens")
                print(f"  Tools: {stats.get('tool_tokens', 0):,} tokens (estimated)")
                print(f"  Conversation: {stats['message_tokens']:,} tokens")
                print(f"  Output reserve: {stats['output_reserve']:,} tokens")
                print(f"  Total: {stats['total_tokens']:,} tokens")
                print(f"  Usage: {stats['usage_percent']}%")

                # Visual progress bar (cap at 100% for display)
                bar_width = 50
                display_ratio = min(stats["usage_ratio"], 1.0)  # Cap at 100% for visual
                filled = int(bar_width * display_ratio)
                empty = bar_width - filled
                bar = "█" * filled + "░" * empty

                # Color based on usage
                if stats["usage_ratio"] < 0.7:
                    color = "\033[32m"  # Green
                elif stats["usage_ratio"] < 0.85:
                    color = "\033[33m"  # Yellow
                else:
                    color = "\033[31m"  # Red

                print(f"  {color}[{bar}]\033[0m")

                # Show warning if over capacity
                if stats["usage_ratio"] > 1.0:
                    print(
                        f"\n  \033[1;31m⚠️  Context is {stats['usage_percent']}% over capacity!\033[0m"
                    )
                    if not agent.enable_auto_compact:
                        print(
                            "  \033[1;33m   Enable auto-compaction or start a new session.\033[0m"
                        )
                    else:
                        print(
                            "  \033[1;33m   Compaction may have failed. Consider starting a new session.\033[0m"
                        )

                    # Also check if context limit is artificially low
                    if override and int(override) < 50000:
                        print(
                            f"  \033[1;33m   Note: Context limit is overridden to a very low value ({override})\033[0m"
                        )
                        print(
                            "  \033[1;33m   Run 'unset PATCHPAL_CONTEXT_LIMIT' to use model's actual capacity.\033[0m"
                        )

                # Show auto-compaction status
                if agent.enable_auto_compact:
                    threshold_pct = int(agent.context_manager.COMPACT_THRESHOLD * 100)
                    print(
                        f"\n  Auto-compaction: \033[32mEnabled\033[0m (triggers at {threshold_pct}%)"
                    )
                else:
                    print(
                        "\n  Auto-compaction: \033[33mDisabled\033[0m (set PATCHPAL_DISABLE_AUTOCOMPACT=false to enable)"
                    )

                # Show cumulative token usage
                print("\n\033[1;36mSession Statistics\033[0m")
                print(f"  LLM calls: {agent.total_llm_calls}")

                # Check if usage info is available (if we have LLM calls but no token counts)
                has_usage_info = (
                    agent.cumulative_input_tokens > 0 or agent.cumulative_output_tokens > 0
                )
                if agent.total_llm_calls > 0 and not has_usage_info:
                    print(
                        "  \033[2mToken usage unavailable (model doesn't report usage info)\033[0m"
                    )
                else:
                    print(f"  Cumulative input tokens: {agent.cumulative_input_tokens:,}")
                    print(f"  Cumulative output tokens: {agent.cumulative_output_tokens:,}")
                    total_tokens = agent.cumulative_input_tokens + agent.cumulative_output_tokens
                    print(f"  Total tokens: {total_tokens:,}")

                    # Show cache statistics if available (Anthropic/Bedrock/OpenAI prompt caching)
                    has_anthropic_cache = (
                        agent.cumulative_cache_creation_tokens > 0
                        or agent.cumulative_cache_read_tokens > 0
                    )
                    has_openai_cache = agent.cumulative_openai_cached_tokens > 0

                    if has_anthropic_cache:
                        print("\n  \033[1;36mPrompt Caching Statistics (Anthropic/Bedrock)\033[0m")
                        print(f"  Cache write tokens: {agent.cumulative_cache_creation_tokens:,}")
                        print(f"  Cache read tokens: {agent.cumulative_cache_read_tokens:,}")

                        # Calculate cache hit rate
                        if agent.cumulative_input_tokens > 0:
                            cache_hit_rate = (
                                agent.cumulative_cache_read_tokens / agent.cumulative_input_tokens
                            ) * 100
                            print(f"  Cache hit rate: {cache_hit_rate:.1f}%")

                        # Show cost-adjusted input tokens (cache reads cost less)
                        # For Anthropic: cache writes = 1.25x, cache reads = 0.1x, regular = 1x
                        if "anthropic" in model_id.lower() or "claude" in model_id.lower():
                            # Break down: cumulative_input = non_cached + cache_read + cache_write
                            non_cached_tokens = (
                                agent.cumulative_input_tokens
                                - agent.cumulative_cache_read_tokens
                                - agent.cumulative_cache_creation_tokens
                            )
                            # Approximate cost-equivalent tokens (cache reads cost 10%, cache writes cost 125%)
                            cost_adjusted = (
                                non_cached_tokens
                                + (agent.cumulative_cache_read_tokens * 0.1)
                                + (agent.cumulative_cache_creation_tokens * 1.25)
                            )
                            savings_pct = (
                                (
                                    (agent.cumulative_input_tokens - cost_adjusted)
                                    / agent.cumulative_input_tokens
                                    * 100
                                )
                                if agent.cumulative_input_tokens > 0
                                else 0
                            )
                            print(
                                f"  Cost-adjusted input tokens: {cost_adjusted:,.0f} (~{savings_pct:.0f}% savings)"
                            )
                            print(
                                "  \033[2m(Cache reads cost 10% of base price, writes cost 125% of base price)\033[0m"
                            )

                    if has_openai_cache:
                        print("\n  \033[1;36mPrompt Caching Statistics (OpenAI)\033[0m")
                        print(f"  Cached tokens: {agent.cumulative_openai_cached_tokens:,}")

                        # Calculate cache hit rate
                        if agent.cumulative_input_tokens > 0:
                            cache_hit_rate = (
                                agent.cumulative_openai_cached_tokens
                                / agent.cumulative_input_tokens
                            ) * 100
                            print(f"  Cache hit rate: {cache_hit_rate:.1f}%")

                        # Show cost-adjusted input tokens
                        # For OpenAI: cached tokens have model-specific discounts (from LiteLLM database)
                        if (
                            "openai" in model_id.lower()
                            or "gpt" in model_id.lower()
                            or model_id.startswith("openai/")
                        ):
                            non_cached_tokens = (
                                agent.cumulative_input_tokens
                                - agent.cumulative_openai_cached_tokens
                            )
                            # Calculate actual discount based on model pricing
                            # We use the same pricing data that _compute_cost_from_tokens uses
                            try:
                                import litellm

                                model_info = litellm.get_model_info(agent.model_id)
                                input_cost = model_info.get("input_cost_per_token", 0)
                                cached_cost = model_info.get("cache_read_input_token_cost", 0)

                                if cached_cost > 0 and input_cost > 0:
                                    # Use actual pricing ratio
                                    cache_multiplier = cached_cost / input_cost
                                    discount_pct = (1 - cache_multiplier) * 100
                                else:
                                    # Fallback to 0.5x if no pricing data
                                    cache_multiplier = 0.5
                                    discount_pct = 50
                            except Exception:
                                # Fallback on error
                                cache_multiplier = 0.5
                                discount_pct = 50

                            cost_adjusted = non_cached_tokens + (
                                agent.cumulative_openai_cached_tokens * cache_multiplier
                            )
                            savings_pct = (
                                (
                                    (agent.cumulative_input_tokens - cost_adjusted)
                                    / agent.cumulative_input_tokens
                                    * 100
                                )
                                if agent.cumulative_input_tokens > 0
                                else 0
                            )
                            print(
                                f"  Cost-adjusted input tokens: {cost_adjusted:,.0f} (~{savings_pct:.0f}% savings)"
                            )
                            print(
                                f"  \033[2m(Cached tokens cost {cache_multiplier * 100:.0f}% of base input price = {discount_pct:.0f}% discount)\033[0m"
                            )

                    # Show cost statistics if available
                    _print_cost_statistics(
                        agent, total_tokens, show_header=True, show_disclaimer=True
                    )

                print("=" * 70 + "\n")
                continue

            # Handle /clear command - clear conversation history
            if user_input.lower() in ["clear", "/clear"]:
                print("\n" + "=" * 70)
                print("\033[1;36mClear Context\033[0m")
                print("=" * 70)

                if not agent.messages:
                    print("\033[1;33m  Context is already empty.\033[0m")
                    print("=" * 70 + "\n")
                    continue

                # Show current status
                stats = agent.context_manager.get_usage_stats(agent.messages)
                print(
                    f"  Current: {len(agent.messages)} messages, {stats['total_tokens']:,} tokens"
                )

                # Confirm before clearing
                try:
                    confirm = pt_prompt(
                        FormattedText(
                            [
                                ("ansiyellow", "  Clear all context and start fresh? (y/n): "),
                                ("", ""),
                            ]
                        )
                    ).strip()
                    if confirm.lower() not in ["y", "yes"]:
                        print("  Cancelled.")
                        print("=" * 70 + "\n")
                        continue
                except KeyboardInterrupt:
                    print("\n  Cancelled.")
                    print("=" * 70 + "\n")
                    continue

                # Clear conversation history, then reload project memory (MEMORY.md is only
                # loaded at session start, so it would otherwise be lost for the rest of the
                # session). Re-reading also picks up any edits made during the session.
                agent.messages = []
                if hasattr(agent, "_load_project_memory"):
                    agent._load_project_memory()
                agent._last_compaction_message_count = 0
                agent.last_prompt_tokens = None  # Reset stale token count from before clear

                print("\n\033[1;32m✓ Context cleared successfully!\033[0m")
                print("  Starting fresh with empty conversation history.")
                print("  All previous context has been removed - ready for a new task.")
                if agent.messages:
                    print("  Project memory (MEMORY.md) was reloaded.")
                print("=" * 70 + "\n")
                continue

            # Handle /context command - view current context
            if user_input.lower().startswith("/context"):
                # Parse optional message number
                parts = user_input.split()
                specific_msg_num = None
                if len(parts) > 1:
                    try:
                        specific_msg_num = int(parts[1])
                    except ValueError:
                        print(f"\033[1;31m  Error: Invalid message number '{parts[1]}'\033[0m")
                        print("  Usage: /context [message_number]")
                        print("=" * 70 + "\n")
                        continue

                print("\n" + "=" * 70)
                print("\033[1;36mCurrent Context\033[0m")
                print("=" * 70)

                # Get the actual system prompt from the agent
                # (TinyAgent, for example, extends the base one)
                actual_system_prompt = agent.system_prompt

                # If specific message requested, show only that message
                if specific_msg_num is not None:
                    # Message 0 is the base system prompt
                    if specific_msg_num == 0:
                        base_system_msg = {"role": "system", "content": actual_system_prompt}
                        msg_tokens = agent.context_manager.estimator.estimate_messages_tokens(
                            [base_system_msg]
                        )

                        role_display = "\033[1;33mSystem (Base Prompt)\033[0m"
                        print(f"  Message [0] {role_display} ({msg_tokens:,} tokens):")
                        print()
                        print(f"  {actual_system_prompt}")
                        print("=" * 70 + "\n")
                        continue

                    # Messages 1+ are from agent.messages
                    if specific_msg_num < 0 or specific_msg_num > len(agent.messages):
                        print(
                            f"\033[1;31m  Error: Message {specific_msg_num} not found. Valid range: 0-{len(agent.messages)}\033[0m"
                        )
                        print("=" * 70 + "\n")
                        continue

                    msg = agent.messages[specific_msg_num - 1]
                    role = msg.get("role", "unknown")
                    content = msg.get("content", "")

                    # Format role with color
                    if role == "user":
                        role_display = "\033[1;36mUser\033[0m"
                    elif role == "assistant":
                        role_display = "\033[1;32mAssistant\033[0m"
                    elif role == "tool":
                        # Show tool name if available
                        tool_name = msg.get("name", "unknown")
                        role_display = f"\033[1;33mTool ({tool_name})\033[0m"
                    else:
                        role_display = f"\033[1;33m{role.capitalize()}\033[0m"

                    # Calculate token count for this message
                    msg_tokens = agent.context_manager.estimator.estimate_messages_tokens([msg])

                    print(f"  Message [{specific_msg_num}] {role_display} ({msg_tokens:,} tokens):")
                    print()

                    # Handle different content types - show full content
                    if isinstance(content, str):
                        print(f"  {content}")
                    elif isinstance(content, list):
                        for block in content:
                            if isinstance(block, dict):
                                block_type = block.get("type", "unknown")
                                if block_type == "text":
                                    text = block.get("text", "")
                                    print("  [text]")
                                    print(f"  {text}")
                                    print()
                                elif block_type == "tool_use":
                                    tool_name = block.get("name", "unknown")
                                    tool_id = block.get("id", "")
                                    tool_input = block.get("input", {})
                                    print(f"  [tool_use] {tool_name}")
                                    print(f"    id: {tool_id}")
                                    print(f"    input: {tool_input}")
                                    print()
                                elif block_type == "tool_result":
                                    tool_id = block.get("tool_use_id", "")
                                    is_error = block.get("is_error", False)
                                    result_content = block.get("content", "")
                                    status = "error" if is_error else "success"
                                    print(f"  [tool_result] ({status})")
                                    print(f"    tool_use_id: {tool_id}")
                                    print(f"    content: {result_content}")
                                    print()
                                elif block_type == "image_url":
                                    url = (block.get("image_url") or {}).get("url", "")
                                    print(f"  [image] {url.split(';', 1)[0]} ({len(url):,} chars)")
                                    print()
                                elif block_type == "file":
                                    file = block.get("file") or {}
                                    data = str(file.get("file_data", ""))
                                    print(
                                        f"  [file] {file.get('filename', '')} "
                                        f"{data.split(';', 1)[0]} ({len(data):,} chars)"
                                    )
                                    print()
                                else:
                                    print(f"  [{block_type}]")
                                    print(f"  {block}")
                                    print()
                            else:
                                print(f"  {block}")
                                print()
                    else:
                        print(f"  {content}")

                    print("=" * 70 + "\n")
                    continue

                # Show all messages with summary view
                stats = agent.context_manager.get_usage_stats(agent.messages)
                print(f"  Messages: {len(agent.messages) + 1} (including base system prompt)")
                print(
                    f"  Token usage: {stats['total_tokens']:,} / {stats['context_limit']:,} ({stats['usage_percent']}%)"
                )
                print()

                # Display message 0 - base system prompt
                # (actual_system_prompt was already set above based on agent type)
                base_system_msg = {"role": "system", "content": actual_system_prompt}
                base_tokens = agent.context_manager.estimator.estimate_messages_tokens(
                    [base_system_msg]
                )
                print(f"  [0] \033[1;33mSystem (Base Prompt)\033[0m ({base_tokens:,} tokens):")
                preview = actual_system_prompt[:200]
                if len(actual_system_prompt) > 200:
                    preview += "..."
                print(f"      {preview}")
                print()

                # Display each message from agent.messages
                for i, msg in enumerate(agent.messages, 1):
                    role = msg.get("role", "unknown")
                    content = msg.get("content", "")

                    # Calculate token count for this message
                    msg_tokens = agent.context_manager.estimator.estimate_messages_tokens([msg])

                    # Format role with color
                    if role == "user":
                        role_display = "\033[1;36mUser\033[0m"
                    elif role == "assistant":
                        role_display = "\033[1;32mAssistant\033[0m"
                    elif role == "tool":
                        # Show tool name if available
                        tool_name = msg.get("name", "unknown")
                        role_display = f"\033[1;33mTool ({tool_name})\033[0m"
                    else:
                        role_display = f"\033[1;33m{role.capitalize()}\033[0m"

                    print(f"  [{i}] {role_display} ({msg_tokens:,} tokens):")

                    # Handle different content types
                    if isinstance(content, str):
                        # Simple text content
                        preview = content[:200]
                        if len(content) > 200:
                            preview += "..."
                        print(f"      {preview}")
                    elif isinstance(content, list):
                        # Complex content (e.g., with tool use blocks)
                        for block in content:
                            if isinstance(block, dict):
                                block_type = block.get("type", "unknown")
                                if block_type == "text":
                                    text = block.get("text", "")
                                    preview = text[:200]
                                    if len(text) > 200:
                                        preview += "..."
                                    print(f"      [text] {preview}")
                                elif block_type == "tool_use":
                                    tool_name = block.get("name", "unknown")
                                    tool_id = block.get("id", "")[:8]
                                    print(f"      [tool_use] {tool_name} (id: {tool_id}...)")
                                elif block_type == "tool_result":
                                    tool_id = block.get("tool_use_id", "")[:8]
                                    is_error = block.get("is_error", False)
                                    status = "error" if is_error else "success"
                                    print(f"      [tool_result] id: {tool_id}... ({status})")
                                else:
                                    print(f"      [{block_type}]")
                            else:
                                print(f"      {str(block)[:100]}")
                    else:
                        print(f"      {str(content)[:200]}")

                    print()

                print("=" * 70 + "\n")
                continue

            # Handle /compact command - manually trigger compaction
            if user_input.lower() in ["compact", "/compact"]:
                print("\n" + "=" * 70)
                print("\033[1;36mManual Compaction\033[0m")
                print("=" * 70)

                # Check if auto-compaction is disabled
                if not agent.enable_auto_compact:
                    print(
                        "\033[1;33m⚠️  Auto-compaction is disabled (PATCHPAL_DISABLE_AUTOCOMPACT=true)\033[0m"
                    )
                    print("\033[1;33m   Manual compaction will still work.\033[0m\n")

                # Check current status
                stats_before = agent.context_manager.get_usage_stats(agent.messages)
                print(
                    f"  Current usage: {stats_before['usage_percent']}% "
                    f"({stats_before['total_tokens']:,} / {stats_before['context_limit']:,} tokens)"
                )
                print(f"  Messages: {len(agent.messages)} in history")

                # Check if compaction is needed
                if len(agent.messages) < 5:
                    print("\n\033[1;33m⚠️  Not enough messages to compact (need at least 5)\033[0m")
                    print("=" * 70 + "\n")
                    continue

                if stats_before["usage_ratio"] < 0.5:
                    print(
                        "\n\033[1;33m⚠️  Context usage is below 50% - compaction not recommended\033[0m"
                    )
                    print("\033[2m   Compaction works best when context is >50% full.\033[0m")
                    # Ask for confirmation
                    try:
                        confirm = pt_prompt(
                            FormattedText([("ansiyellow", "   Compact anyway? (y/n): "), ("", "")])
                        ).strip()
                        if confirm.lower() not in ["y", "yes"]:
                            print("=" * 70 + "\n")
                            continue
                    except KeyboardInterrupt:
                        print("\n  Cancelled.")
                        print("=" * 70 + "\n")
                        continue

                print("\n  Compacting conversation history...")
                agent._perform_auto_compaction()

                # Show results
                stats_after = agent.context_manager.get_usage_stats(agent.messages)
                if stats_after["total_tokens"] < stats_before["total_tokens"]:
                    saved = stats_before["total_tokens"] - stats_after["total_tokens"]
                    print("\n\033[1;32m✓ Compaction successful!\033[0m")
                    print(
                        f"  Saved {saved:,} tokens "
                        f"({stats_before['usage_percent']}% → {stats_after['usage_percent']}%)"
                    )
                    print(f"  Messages: {len(agent.messages)} in history")
                else:
                    print(
                        "\n\033[1;33m⚠️  No tokens saved - compaction may not have been effective\033[0m"
                    )

                print("=" * 70 + "\n")
                continue

            # Handle /prune command - manually prune old tool outputs
            if user_input.lower() in ["prune", "/prune"]:
                print("\n" + "=" * 70)
                print("\033[1;36mManual Pruning\033[0m")
                print("=" * 70)

                # Check current status
                stats_before = agent.context_manager.get_usage_stats(agent.messages)

                # Count tool outputs
                tool_messages = [msg for msg in agent.messages if msg.get("role") == "tool"]
                tool_output_tokens = sum(
                    agent.context_manager.estimator.estimate_message_tokens(msg)
                    for msg in tool_messages
                )

                print(
                    f"  Current usage: {stats_before['usage_percent']}% "
                    f"({stats_before['total_tokens']:,} / {stats_before['context_limit']:,} tokens)"
                )
                print(f"  Messages: {len(agent.messages)} total, {len(tool_messages)} tool outputs")
                print(f"  Tool output tokens: {tool_output_tokens:,}")

                # Count protected tool outputs (last 2 conversational turns)
                # A conversational turn = 1 user message + 1 assistant response (which may include tool calls)
                protected_count = 0
                turn_count = 0
                for msg in reversed(agent.messages):
                    if msg.get("role") == "user":
                        turn_count += 1
                    if turn_count >= 2:
                        break
                    if msg.get("role") == "tool":
                        protected_count += 1

                prunable_count = len(tool_messages) - protected_count
                print(f"  Protected (last 2 turns): {protected_count} tool outputs")
                print(f"  Eligible for pruning: {prunable_count} tool outputs")

                # Check if pruning is possible
                if prunable_count == 0:
                    print("\n\033[1;33m⚠️  No old tool outputs to prune\033[0m")
                    print(
                        "\033[2m   Tool outputs from the last 2 conversational turns are protected.\033[0m"
                    )
                    print("=" * 70 + "\n")
                    continue

                # Perform intelligent pruning
                print("\n  Pruning old tool outputs with intelligent summarization...")
                pruned_messages, tokens_saved = agent.context_manager.prune_tool_outputs(
                    agent.messages, intelligent=True, force=True
                )

                if tokens_saved > 0:
                    agent.messages = pruned_messages
                    stats_after = agent.context_manager.get_usage_stats(agent.messages)

                    print("\n\033[1;32m✓ Pruning successful!\033[0m")
                    print(
                        f"  Saved {tokens_saved:,} tokens "
                        f"({stats_before['usage_percent']}% → {stats_after['usage_percent']}%)"
                    )
                    print(f"  Messages: {len(agent.messages)} in history")
                else:
                    print("\n\033[1;33m⚠️  No tokens saved\033[0m")
                    print("\033[2m   Eligible tool outputs may already be optimally sized.\033[0m")

                print("=" * 70 + "\n")
                continue

            # Handle /mcp commands - manage MCP servers interactively
            if user_input.lower().startswith("/mcp"):
                parts = user_input.split()
                subcommand = parts[1].lower() if len(parts) > 1 else ""

                # Import MCP functions
                from patchpal.tools.mcp import is_mcp_available

                if not is_mcp_available():
                    print("\n\033[1;31m❌ MCP SDK not installed\033[0m")
                    print("Install it with: pip install patchpal[mcp]\n")
                    continue

                # /mcp servers - List configured MCP servers
                if subcommand == "servers":
                    print("\n" + "=" * 70)
                    print("\033[1;36mConfigured MCP Servers\033[0m")
                    print("=" * 70)

                    # Load config to see servers
                    import json

                    config_paths = [
                        Path.home() / ".patchpal" / "mcp-config.json",
                        Path(".patchpal") / "mcp-config.json",
                    ]

                    servers_found = False
                    for config_path in config_paths:
                        if config_path.exists():
                            try:
                                with open(config_path) as f:
                                    mcp_config = json.load(f)
                                    mcp_servers = mcp_config.get("mcp", {})

                                    if mcp_servers:
                                        print(f"\nFrom: {config_path}")
                                        for name, server_config in mcp_servers.items():
                                            enabled = (
                                                "✓" if server_config.get("enabled", True) else "✗"
                                            )
                                            server_type = server_config.get("type", "local")
                                            print(f"  {enabled} {name} ({server_type})")
                                            servers_found = True
                            except (json.JSONDecodeError, IOError) as e:
                                print(f"Error reading {config_path}: {e}")

                    if not servers_found:
                        print("\nNo MCP servers configured.")
                        print("Use 'patchpal-mcp add' to add servers.\n")

                    print("=" * 70 + "\n")
                    continue

                # /mcp tools - List loaded MCP tools
                elif subcommand == "tools":
                    # Check if a server name filter was provided
                    filter_server = parts[2] if len(parts) > 2 else None

                    print("\n" + "=" * 70)
                    if filter_server:
                        print(f"\033[1;36mMCP Tools from '{filter_server}'\033[0m")
                    else:
                        print("\033[1;36mLoaded MCP Tools\033[0m")
                    print("=" * 70)

                    # Load MCP tools to get current state
                    from patchpal.tools.mcp import load_mcp_tools

                    try:
                        mcp_tools, _ = load_mcp_tools()
                    except Exception as e:
                        print(f"\nError loading MCP tools: {e}\n")
                        print("=" * 70 + "\n")
                        continue

                    if not mcp_tools:
                        print("\nNo MCP tools loaded.")
                        print("Enable MCP servers in your config to load tools.\n")
                        print("=" * 70 + "\n")
                        continue

                    # Group tools by server
                    from collections import defaultdict

                    tools_by_server = defaultdict(list)
                    for tool_schema in mcp_tools:
                        tool_name = tool_schema["function"]["name"]
                        # Extract server name (prefix before first underscore)
                        if "_" in tool_name:
                            server_name = tool_name.split("_", 1)[0]
                            tool_short_name = tool_name.split("_", 1)[1]
                        else:
                            server_name = "unknown"
                            tool_short_name = tool_name

                        tools_by_server[server_name].append(
                            {
                                "name": tool_short_name,
                                "full_name": tool_name,
                                "description": tool_schema["function"].get("description", ""),
                            }
                        )

                    # Filter by server if specified
                    if filter_server:
                        if filter_server not in tools_by_server:
                            print(f"\nServer '{filter_server}' not found or has no tools.")
                            print(
                                f"\nAvailable servers: {', '.join(sorted(tools_by_server.keys()))}\n"
                            )
                            print("=" * 70 + "\n")
                            continue
                        # Show only the filtered server
                        servers_to_show = {filter_server: tools_by_server[filter_server]}
                    else:
                        servers_to_show = tools_by_server

                    for server_name, tools in sorted(servers_to_show.items()):
                        print(f"\n\033[1;33m{server_name}\033[0m ({len(tools)} tools):")
                        for tool in tools:
                            print(f"  • {tool['name']}")
                            if tool["description"]:
                                # Truncate long descriptions
                                desc = tool["description"]
                                if len(desc) > 80:
                                    desc = desc[:77] + "..."
                                print(f"    {desc}")

                    print("\n" + "=" * 70 + "\n")
                    continue

                # /mcp resources - List available MCP resources
                elif subcommand == "resources":
                    # Check if a server name filter was provided
                    filter_server = parts[2] if len(parts) > 2 else None

                    print("\n" + "=" * 70)
                    if filter_server:
                        print(f"\033[1;36mMCP Resources from '{filter_server}'\033[0m")
                    else:
                        print("\033[1;36mAvailable MCP Resources\033[0m")
                    print("=" * 70)

                    from patchpal.tools.mcp import list_mcp_resources

                    resources = list_mcp_resources()

                    # Filter by server if specified
                    if filter_server:
                        resources = [r for r in resources if r["server"] == filter_server]
                        if not resources:
                            print(f"\nServer '{filter_server}' not found or has no resources.")
                            all_servers = set(r["server"] for r in list_mcp_resources())
                            if all_servers:
                                print(f"\nAvailable servers: {', '.join(sorted(all_servers))}\n")
                            print("=" * 70 + "\n")
                            continue

                    if resources:
                        print(f"\nFound {len(resources)} resource(s):\n")
                        for resource in resources:
                            print(f"  \033[1;33m{resource['server']}\033[0m: {resource['uri']}")
                            if resource.get("name"):
                                print(f"    Name: {resource['name']}")
                            if resource.get("description"):
                                desc = resource["description"]
                                # Don't truncate - show full description
                                print(f"    {desc}")
                            if resource.get("mimeType"):
                                print(f"    Type: {resource['mimeType']}")
                            print()
                    else:
                        print("\nNo resources available from configured MCP servers.")
                        print("Resources are data/documents exposed by MCP servers.\n")

                    print("=" * 70 + "\n")
                    continue

                # /mcp prompts - List available MCP prompts
                elif subcommand == "prompts":
                    # Check if a server name filter was provided
                    filter_server = parts[2] if len(parts) > 2 else None

                    print("\n" + "=" * 70)
                    if filter_server:
                        print(f"\033[1;36mMCP Prompts from '{filter_server}'\033[0m")
                    else:
                        print("\033[1;36mAvailable MCP Prompts\033[0m")
                    print("=" * 70)

                    from patchpal.tools.mcp import list_mcp_prompts

                    prompts = list_mcp_prompts()

                    # Filter by server if specified
                    if filter_server:
                        prompts = [p for p in prompts if p["server"] == filter_server]
                        if not prompts:
                            print(f"\nServer '{filter_server}' not found or has no prompts.")
                            all_servers = set(p["server"] for p in list_mcp_prompts())
                            if all_servers:
                                print(f"\nAvailable servers: {', '.join(sorted(all_servers))}\n")
                            print("=" * 70 + "\n")
                            continue

                    if prompts:
                        print(f"\nFound {len(prompts)} prompt(s):\n")
                        for prompt in prompts:
                            print(f"  \033[1;33m{prompt['server']}/{prompt['name']}\033[0m")
                            if prompt.get("description"):
                                desc = prompt["description"]
                                # Don't truncate - show full description
                                print(f"    {desc}")

                            if prompt.get("arguments"):
                                print("    Arguments:")
                                for arg in prompt["arguments"]:
                                    required = (
                                        " (required)" if arg.get("required") else " (optional)"
                                    )
                                    print(f"      - {arg['name']}{required}")
                                    if arg.get("description"):
                                        print(f"        {arg['description']}")
                            print()
                    else:
                        print("\nNo prompts available from configured MCP servers.")
                        print("Prompts are pre-defined templates exposed by MCP servers.\n")

                    print("=" * 70 + "\n")
                    continue

                # /mcp help or /mcp without subcommand
                elif not subcommand or subcommand == "help":
                    print("\n" + "=" * 70)
                    print("\033[1;36mMCP Commands\033[0m")
                    print("=" * 70)
                    print()
                    print(
                        "  \033[1;33m/mcp servers\033[0m               List configured MCP servers"
                    )
                    print(
                        "  \033[1;33m/mcp tools [server]\033[0m        List loaded MCP tools (optionally filter by server)"
                    )
                    print(
                        "  \033[1;33m/mcp resources [server]\033[0m    List available MCP resources (optionally filter by server)"
                    )
                    print(
                        "  \033[1;33m/mcp prompts [server]\033[0m      List available MCP prompts (optionally filter by server)"
                    )
                    print("  \033[1;33m/mcp help\033[0m                  Show this help")
                    print()
                    print("  \033[2mTo manage servers, use: patchpal-mcp add/remove/list\033[0m")
                    print("=" * 70 + "\n")
                    continue

                else:
                    print(f"\n\033[1;31mUnknown MCP command: {subcommand}\033[0m")
                    print("Use '/mcp help' to see available commands.\n")
                    continue

            # Skip empty input
            if not user_input:
                continue

            # Handle skill invocations (/skillname args...)
            if user_input.startswith("/"):
                parts = user_input[1:].split(maxsplit=1)
                skill_name = parts[0]
                skill_args = parts[1] if len(parts) > 1 else ""

                from patchpal.skills import get_skill

                skill = get_skill(skill_name, repo_root=Path(".").resolve())

                if skill:
                    print(f"\n\033[1;35m⚡ Invoking skill: {skill.name}\033[0m")
                    print("=" * 80)

                    # Pass skill instructions to agent with context
                    prompt = f"Execute this skill:\n\n{skill.instructions}"
                    if skill_args:
                        prompt += f"\n\nArguments: {skill_args}"

                    # Log skill invocation to audit log with hash-chaining
                    try:
                        from patchpal.tools.audit import log_user_prompt

                        log_user_prompt(f"/{skill_name} {skill_args}")
                    except Exception:
                        # Fallback to old-style logging if audit fails
                        audit_logger.info(
                            _sanitize_for_logging(f"USER_PROMPT: /{skill_name} {skill_args}")
                        )

                    result = agent.run(prompt, max_iterations=max_iterations)

                    # Reset operation counter after each conversation turn
                    # This allows long sessions without hitting the global limit
                    reset_operation_counter()

                    print("\n" + "=" * 80)
                    print("\033[1;32mAgent:\033[0m")
                    print("=" * 80)
                    console.print(Markdown(result))
                    print("=" * 80)
                else:
                    print(f"\n\033[1;31mSkill not found: {skill_name}\033[0m")
                    print("Ask 'list skills' to see available skills.")
                    print(
                        "See example skills at: https://github.com/amaiya/patchpal/tree/main/examples/skills"
                    )

                continue

            # Run the agent (Ctrl-C here will interrupt agent, not exit)
            try:
                print()  # Add blank line before agent output
                # Log user prompt to audit log with hash-chaining
                try:
                    from patchpal.tools.audit import log_user_prompt

                    log_user_prompt(user_input)
                except Exception:
                    # Fallback to old-style logging if audit fails (flatten line breaks so a
                    # multi-line prompt can't forge extra plain-text log lines)
                    flat_input = user_input.replace("\n", " ")
                    audit_logger.info(_sanitize_for_logging(f"USER_PROMPT: {flat_input}"))

                result = agent.run(user_input, max_iterations=max_iterations)

                # Reset operation counter after each conversation turn
                # This allows long sessions without hitting the global limit
                reset_operation_counter()

                # Log agent response to audit log with hash-chaining
                try:
                    from patchpal.tools.audit import log_agent_response

                    log_agent_response(result, success=True)
                except Exception:
                    pass  # Don't fail if audit logging fails

                print("\n" + "=" * 80)
                print("\033[1;32mAgent:\033[0m")
                print("=" * 80)
                # Render markdown output
                console.print(Markdown(result))
                print("=" * 80)

            except KeyboardInterrupt:
                print(
                    "\n\n\033[1;33mAgent interrupted.\033[0m Type your next command or 'exit' to quit."
                )
                continue

        except KeyboardInterrupt:
            # Ctrl-C during input prompt - show message instead of exiting
            print("\n\n\033[1;33mUse 'exit' to quit PatchPal.\033[0m")
            print(
                "\033[2m(Ctrl-C is reserved for interrupting the agent during execution)\033[0m\n"
            )
            continue
        except Exception as e:
            # Debug: Print full exception info to help diagnose asyncio errors
            import traceback

            error_str = str(e)
            print(f"\n\033[1;31mError:\033[0m {error_str}")

            # If it's the asyncio error, print more debug info
            if "asyncio.run() cannot be called from a running event loop" in error_str:
                print("\n\033[1;33m[DEBUG] AsyncIO Error Details:\033[0m")
                print(
                    "This error occurs when asyncio.run() is called while an event loop is already running."
                )
                print("Stack trace:")
                traceback.print_exc()
                print(
                    "\n\033[1;33m[DEBUG] If browser tools were just used, this may be a Playwright cleanup issue.\033[0m"
                )
                print("Try: Close any open browser windows and type 'exit' to restart PatchPal.\n")

            print("Please try again or type 'exit' to quit.")


if __name__ == "__main__":
    main()
