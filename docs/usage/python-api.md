---
description: "Use PatchPal headless from Python: create an agent, run tasks, add custom tools, and build human-in-the-loop or fully automated AI coding workflows."
---

# Python SDK

PatchPal can be used programmatically from Python scripts or a REPL, giving you full agent capabilities with an easy-to-use Python SDK (Software Development Kit). **PatchPal supports both human-in-the-loop workflows (default) and fully autonomous operation** through [Autopilot mode](autopilot.md). By default, users maintain control through interactive permission prompts, making it ideal for code assistance, debugging, and automation tasks that benefit from human oversight. For fully autonomous iterative development, see the [Autopilot documentation](autopilot.md).

!!! info "Complete API Reference"
    For detailed API documentation with all parameters, return types, and method signatures, see the **[API Reference](../reference/agent.md)** section.

## Basic Usage

```python
from patchpal.agent import create_agent

# Create an agent (uses default model or PATCHPAL_MODEL env var)
agent = create_agent()

# Or specify a model explicitly
agent = create_agent(model_id="anthropic/claude-sonnet-4_5")

# Run the agent on a task
response = agent.run("List all Python files in this directory")
print(response)

# Continue the conversation (history is maintained)
response = agent.run("Now read the main agent file")
print(response)
```

!!! tip "Using Local Models Without Function Calling"
    For local models that struggle with native function calling (especially smaller Ollama models), use `create_react_agent()` instead:
    ```python
    from patchpal import create_react_agent

    agent = create_react_agent(model_id="ollama_chat/llama3.2")
    response = agent.run("List Python files")
    ```
    See [Local Models - ReAct Mode](../models/local-models.md#react-mode-for-models-without-function-calling) for more details.

!!! tip "Using Local Models With Small Context Windows"
    For models served with small context windows (64K or less, common with local models), use `create_tiny_agent()`. It compacts into a short handoff note when the context fills up, caps tool output to the window size, and uses minimal tools by default:
    ```python
    from patchpal import create_tiny_agent

    agent = create_tiny_agent(model_id="ollama_chat/gemma4:e4b")
    response = agent.run("What does the retry logic in client.py do?")
    ```
    Set `PATCHPAL_CONTEXT_LIMIT` to your served window size (e.g., `16384`). Unlike the CLI, `create_agent()` doesn't switch to TinyAgent automatically. See [Small Context Windows](../context-management.md#small-context-windows-tinyagent) for more details.

## Structured Output (Pydantic)

Pass `output_type` to `run()` to get back a validated object instead of a string:

```python
from pydantic import BaseModel, Field
from patchpal import create_agent

class RepoSummary(BaseModel):
    language: str = Field(description="Main programming language")
    python_files: int = Field(description="Number of .py files in the repo")
    has_tests: bool = Field(description="Whether the repo has a tests directory")
    summary: str = Field(description="One-sentence description of the project")

agent = create_agent(model_id="anthropic/claude-opus-5-5")
result = agent.run("Look around this repository and summarize it.", output_type=RepoSummary)

result               # RepoSummary(language='Python', python_files=87, has_tests=True, summary='...')
result.python_files  # 87
result.model_dump()  # {'language': 'Python', 'python_files': 87, ...}
```

If the answer still doesn't validate after the retries, `OutputValidationError` is raised:

```python
from patchpal.agent import OutputValidationError

try:
    result = agent.run("Summarize this repo.", output_type=RepoSummary, max_output_retries=1)
except OutputValidationError as e:
    print(e.error)       # what didn't validate
    print(e.raw_output)  # the model's last answer
```

How it works:

- The JSON Schema for `output_type` is added to the end of your task. The agent can still use tools as usual, and when it's done, its final answer must be JSON.
- PatchPal looks for that JSON in the final answer: the whole answer, a fenced `json` code block, or a JSON object or array inside other text. It then validates it with Pydantic.
- If validation fails, the error is sent back to the model and it gets another try. You get 2 retries by default (`max_output_retries=...`). After that, `OutputValidationError` is raised, and it includes the last answer (`raw_output`) and the error (`error`).
- `output_type` can be any type Pydantic can validate with `TypeAdapter`, not just a `BaseModel`. For example, `list[str]`, a `TypedDict`, or a dataclass.
- It works with `create_agent()`, `create_tiny_agent()` and `create_react_agent()`. Retries are added to the conversation history, like any other message.

!!! tip
    Keep schemas small and add `Field(description=...)` to fields. Small local models are much more reliable with flat schemas that have only a few fields.

## Adding Custom Tools

Custom tools can be used in three ways:

1. **Global tools**: Place `.py` files in `~/.patchpal/tools/` (auto-discovered at startup)
2. **Repository-specific tools**: Place `.py` files in `<repo>/.patchpal/tools/` (auto-discovered at startup)
3. **Python API**: Pass functions directly to `create_agent(custom_tools=[...])`

All methods use the same tool schema auto-generation from Python functions with type hints and docstrings:

```python
from patchpal.agent import create_agent

def calculator(x: int, y: int, operation: str = "add") -> str:
    """Perform basic arithmetic operations.

    Args:
        x: First number
        y: Second number
        operation: Operation to perform (add, subtract, multiply, divide)

    Returns:
        Result as a string
    """
    if operation == "add":
        return f"{x} + {y} = {x + y}"
    elif operation == "subtract":
        return f"{x} - {y} = {x - y}"
    elif operation == "multiply":
        return f"{x} * {y} = {x * y}"
    elif operation == "divide":
        if y == 0:
            return "Error: Cannot divide by zero"
        return f"{x} / {y} = {x / y}"
    return "Unknown operation"


def get_weather(city: str, units: str = "celsius") -> str:
    """Get weather information for a city.

    Args:
        city: Name of the city
        units: Temperature units (celsius or fahrenheit)

    Returns:
        Weather information string
    """
    # Your implementation here (API call, etc.)
    return f"Weather in {city}: 22°{units[0].upper()}, Sunny"


# Create agent with custom tools
agent = create_agent(
    model_id="anthropic/claude-sonnet-5-5",
    custom_tools=[calculator, get_weather]
)

# Use the agent - it will call your custom tools when appropriate
response = agent.run("What's 15 multiplied by 23?")
print(response)

response = agent.run("What's the weather in Paris?")
print(response)
```

**Key Points:**
- Custom tools are automatically converted to LLM tool schemas
- Functions should have type hints and Google-style docstrings
- The agent will call your functions when appropriate
- Tool execution follows the same permission system as built-in tools

## Limiting Available Tools

You can control which built-in tools the agent has access to using the `enabled_tools` parameter. This is useful for creating specialized agents or restricting capabilities for security.

```python
from patchpal.agent import create_agent

# Read-only analysis agent (cannot modify files)
read_only_agent = create_agent(
    enabled_tools=["read_file", "read_lines", "code_structure", "get_repo_map"]
)

# Lightweight read-only agent with search (uses optional tools)
lightweight_agent = create_agent(
    enabled_tools=["read_file", "read_lines", "find", "grep"]
)

# Code editor agent (no shell access)
editor_agent = create_agent(
    enabled_tools=["read_file", "read_lines", "edit_file", "write_file"]
)

# Research assistant (web + reading only)
research_agent = create_agent(
    enabled_tools=["read_file", "web_search", "web_fetch"]
)

# Minimal agent with custom tools
def my_calculator(x: int, y: int) -> str:
    """Add two numbers."""
    return str(x + y)

minimal_agent = create_agent(
    enabled_tools=["read_file"],  # Only this built-in tool
    custom_tools=[my_calculator]   # Plus custom tools (always added)
)

# Custom-tools-only agent: disable ALL built-in tools
custom_only_agent = create_agent(
    enabled_tools=[],              # Empty list blocks every built-in tool
    custom_tools=[my_calculator]   # Only custom tools are available
)
```

**Note:** Passing an empty list (`enabled_tools=[]`) disables **all** built-in
tools, leaving only your `custom_tools` available. This is enforced at execution
time, so a disabled built-in tool is rejected even if the model attempts to call
it. Omit the parameter entirely (`enabled_tools=None`, the default) to keep all
tools enabled.

**Available Built-in Tools:**
- `read_file`, `read_lines`, `write_file`, `edit_file` - File operations
- `code_structure`, `get_repo_map` - Code analysis
- `run_shell` - Shell command execution
- `grep` - Pattern search in files (disabled by default; shell commands preferred for most cases)
- `find` - Find files by glob pattern (disabled by default; faster than get_repo_map for simple file finding)
- `web_search`, `web_fetch` - Web access (if `ENABLE_WEB=true`)
- `list_skills`, `use_skill` - Skills system
- `todo_add`, `todo_list`, `todo_complete`, etc. - Task management
- `ask_user` - User interaction

**Note:** The `grep` and `find` tools are disabled by default (not included in the agent's tool list) but can be enabled via `enabled_tools`. They're useful for lightweight read-only agents that need search and navigation without `run_shell` access or expensive code parsing (`get_repo_map`).

See [Configuration](../configuration.md#limiting-available-tools-enabled_tools) for the complete list and CLI usage via `PATCHPAL_ENABLED_TOOLS` environment variable.

## Custom System Prompt

To replace the whole system prompt, subclass the agent and override `_build_system_prompt()`. This is useful for a custom-tools-only agent, since the built-in prompt describes the built-in tools:

```python
from patchpal.agent import PatchPalAgent

MY_PROMPT = """You are a calculator assistant.
Use the my_calculator tool for all arithmetic and answer with just the result."""

class CalculatorAgent(PatchPalAgent):
    def _build_system_prompt(self) -> str:
        return MY_PROMPT

agent = CalculatorAgent(enabled_tools=[], custom_tools=[my_calculator])
```

With `TinyAgent`, the override replaces its small-context prompt section too (the reading guidance). TinyAgent's tool output limits and handoff compaction still apply. To mention the context-window size in your prompt, read it from the context manager once it exists:

```python
from patchpal.agent import TinyAgent

class TinyCalculatorAgent(TinyAgent):
    def _build_system_prompt(self) -> str:
        if not hasattr(self, "context_manager"):
            return MY_PROMPT  # Called again once the context manager exists
        limit = self.context_manager.context_limit
        return f"{MY_PROMPT}\n\nYour context window is {limit:,} tokens; keep tool output short."

agent = TinyCalculatorAgent(enabled_tools=[], custom_tools=[my_calculator])
```

**Note:** The current date is still added to the system prompt on each call, and a `MEMORY.md` (or `AGENTS.md`/`CLAUDE.md`) in the working directory is still loaded as a separate message. To replace only the base prompt file instead, set `PATCHPAL_SYSTEM_PROMPT` (see [Configuration](../configuration.md#custom-system-prompt)).

## Advanced Usage

```python
from patchpal.agent import PatchPalAgent

# Create agent with custom configuration
agent = PatchPalAgent(model_id="anthropic/claude-sonnet-5-5")

# Set custom max iterations for complex tasks
response = agent.run("Refactor the entire codebase", max_iterations=200)

# Access conversation history
print(f"Messages in history: {len(agent.messages)}")

# Check context window usage
stats = agent.context_manager.get_usage_stats(agent.messages)
print(f"Token usage: {stats['total_tokens']:,} / {stats['context_limit']:,}")
print(f"Usage: {stats['usage_percent']}%")

# Manually trigger compaction if needed
if agent.context_manager.needs_compaction(agent.messages):
    agent._perform_auto_compaction()

# Track API costs (cumulative token counts across session)
print(f"Total LLM calls: {agent.total_llm_calls}")
print(f"Cumulative input tokens: {agent.cumulative_input_tokens:,}")
print(f"Cumulative output tokens: {agent.cumulative_output_tokens:,}")
print(f"Total tokens: {agent.cumulative_input_tokens + agent.cumulative_output_tokens:,}")
```

## Per-Call Usage Hook (`on_usage`)

The cumulative counters above only give totals. To see each LLM call as it happens, pass `on_usage`. It's called once per model call, including the calls compaction makes:

```python
import json
from patchpal.agent import create_agent

agent = create_agent(on_usage=lambda u: print(json.dumps(u), flush=True))
agent.run("Summarize this repo")
# {"kind": "turn", "call_index": 1, "model": "anthropic/claude-sonnet-5-5", "prompt_tokens": 5210,
#  "completion_tokens": 120, "cache_read_tokens": 4800, "cache_creation_tokens": 300, "cost": 0.0042}
```

Each record is a plain dict, so `json.dumps` works on it directly:

| Field | Meaning |
|-------|---------|
| `kind` | `"turn"` (main agent loop) or `"compaction"` (context compaction) |
| `call_index` | 1-based call number (same as `agent.total_llm_calls` after this call) |
| `model` | Model id |
| `prompt_tokens` | Input tokens, **including** cached tokens |
| `completion_tokens` | Output tokens |
| `cache_read_tokens` | Anthropic/Bedrock `cache_read_input_tokens`, or OpenAI `prompt_tokens_details.cached_tokens` |
| `cache_creation_tokens` | Anthropic/Bedrock `cache_creation_input_tokens` (0 for other providers) |
| `cost` | Cost of this call in dollars (0.0 if unknown) |

Missing values are `0`. For Anthropic and Bedrock, `prompt_tokens` already includes cache reads and writes, and for OpenAI it includes `cached_tokens`. So uncached input is `prompt_tokens - cache_read_tokens - cache_creation_tokens`.

Some uses:

- **Find expensive calls:** see which call cost the most, when the cache stopped hitting, and how the prompt grows turn by turn.
- **Measure compaction:** `kind="compaction"` records show what compaction costs, so you can tune `PATCHPAL_COMPACT_THRESHOLD` based on data.
- **Monitor long runs:** log to a file or metrics system, show progress, or watch spend against a budget while `agent.run()` is still going.
- **Billing and attribution:** tag each call's cost to the right user or task.

The hook belongs to one agent. A global LiteLLM callback, by contrast, can't tell two agents in the same process apart, and it also catches LiteLLM calls your app makes itself. `create_tiny_agent()` and `create_react_agent()` accept `on_usage` too. If the hook raises an exception, PatchPal prints a warning to stderr and the run continues.

## Use Cases

- **Interactive debugging**: Use in Jupyter notebooks for hands-on debugging with agent assistance
- **Automation scripts**: Build scripts that use the agent for complex tasks with human oversight
- **Custom workflows**: Integrate PatchPal into your own tools and pipelines
- **Code review assistance**: Programmatic code analysis with permission controls
- **Batch processing**: Process multiple tasks programmatically while maintaining control
- **Testing and evaluation**: Test agent behavior with different prompts and configurations

## Key Features

- **Human-in-the-loop design**: Permission prompts ensure human oversight (unlike fully autonomous frameworks)
- **Stateful conversations**: Agent maintains full conversation history
- **Custom tools**: Add your own Python functions (via CLI auto-discovery or API parameter) with automatic schema generation
- **Automatic context management**: Auto-compaction works the same as CLI
- **All built-in tools available**: File operations, git, web search, skills, etc.
- **Model flexibility**: Works with any LiteLLM-compatible model
- **Token tracking**: Monitor API usage and costs in real-time
- **Environment variables respected**: All `PATCHPAL_*` settings apply
- **Audit logging**: Each `agent.run()` logs its prompt and response to the [audit log](../safety.md#audit-logging), along with the tool calls, as the CLI does

## PatchPal vs. Other Agent Frameworks

PatchPal is designed to support both **human-in-the-loop workflows** (default) and **fully autonomous operation** via [Autopilot mode](autopilot.md):

| Feature | PatchPal (Interactive) | PatchPal ([Autopilot](autopilot.md)) | Autonomous Frameworks |
|---------|----------|----------------------|----------------------|
| **Design Philosophy** | Human oversight & control | Autonomous iteration | Autonomous execution |
| **Permission System** | Interactive prompts for sensitive operations | Disabled (sandbox only) | Typically no prompts |
| **Primary Use Case** | Code assistance, debugging, interactive tasks | Iterative development, batch tasks | Automated workflows, batch processing |
| **Safety Model** | Write boundary protection, command blocking | Sandboxed environments required | Varies by framework |
| **Custom Tools** | Yes, with automatic schema generation | Yes, same tools as interactive | Yes (varies by framework) |
| **Best For** | Developers who want AI assistance with control | Throwaway projects, rapid prototyping | Automation, research, agent benchmarks |

The Python API uses the same agent implementation as the CLI, so you get the complete feature set including permissions, safety guardrails, and context management.
