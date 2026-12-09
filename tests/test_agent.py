"""Tests for patchpal.agent module."""

import os

# Disable MCP tools and streaming for tests (must be set before importing patchpal modules)
os.environ["PATCHPAL_ENABLE_MCP"] = "false"
os.environ["PATCHPAL_STREAM_OUTPUT"] = "false"

import json
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture(autouse=True)
def mock_memory_file(tmp_path, monkeypatch):
    """Mock MEMORY_FILE and skip memory loading, so tests don't see the user's MEMORY.md."""
    fake_memory = tmp_path / "nonexistent" / "MEMORY.md"
    monkeypatch.setattr("patchpal.tools.common.MEMORY_FILE", fake_memory)
    monkeypatch.setattr(
        "patchpal.agent.function_calling.PatchPalAgent._load_project_memory", lambda self: None
    )

    # Mock MCP tool loading to return empty lists (prevent loading user's MCP servers)
    # This makes tests faster and more predictable
    def mock_load_mcp_tools(config_path=None):
        return [], {}

    monkeypatch.setattr("patchpal.tools.mcp.load_mcp_tools", mock_load_mcp_tools)

    return fake_memory


def test_create_agent_default_model():
    """Test creating an agent with default model."""
    from patchpal.agent import create_agent
    from patchpal.config import DEFAULT_MODEL

    agent = create_agent()

    # Verify agent was created with default model
    assert agent.model_id == DEFAULT_MODEL
    assert agent.messages == []


def test_create_agent_custom_model():
    """Test creating an agent with a custom model."""
    from patchpal.agent import create_agent

    agent = create_agent(model_id="openai/gpt-4o")

    # Verify agent was created with custom model
    assert agent.model_id == "openai/gpt-4o"


def test_create_agent_ollama_model():
    """Test creating an agent with an Ollama model."""
    from patchpal.agent import create_agent

    agent = create_agent(model_id="ollama_chat/llama3.1")

    # Verify agent was created with Ollama model
    assert agent.model_id == "ollama_chat/llama3.1"


def test_agent_has_correct_tools():
    """Test that the agent has the correct tools defined."""
    from patchpal.agent.function_calling import TOOL_FUNCTIONS, TOOLS
    from patchpal.tools.definitions import TOOL_FUNCTIONS as ALL_TOOL_FUNCTIONS
    from patchpal.tools.definitions import TOOLS as ALL_TOOLS

    browser_tool_names = {
        "browser_navigate",
        "browser_click",
        "browser_fill",
        "browser_press_key",
        "browser_screenshot",
        "browser_get_text",
        "browser_get_html",
        "browser_list_frames",
        "browser_switch_frame",
        "browser_scroll",
        "browser_execute_script",
        "browser_wait",
        "browser_dismiss_modals",
        "browser_close",
    }

    # The STATIC definitions in definitions.py always contain all 34 tools,
    # regardless of whether Playwright is installed:
    #   18 core + web_search/web_fetch + grep/find + 14 browser tools = 34.
    # (When Playwright is missing, the browser function mappings are None, but
    # the schema/name entries still exist.)
    assert len(ALL_TOOLS) == 34
    assert len(ALL_TOOL_FUNCTIONS) == 34

    # TOOLS / TOOL_FUNCTIONS imported from the agent are the FILTERED runtime
    # results of get_tools():
    #   - grep and find are removed from TOOLS (disabled by default), and
    #   - the 14 browser tools are removed from BOTH when Playwright is
    #     unavailable or PATCHPAL_ENABLE_BROWSER=false.
    # Derive expectations from what's actually present so this is robust in CI
    # (where Playwright may not be installed).
    runtime_tool_names = {tool["function"]["name"] for tool in TOOLS}
    browser_included = bool(runtime_tool_names & browser_tool_names)

    # 34 total - 2 (grep/find filtered from schema list) - 14 browser (if absent)
    assert len(TOOLS) == 34 - 2 - (0 if browser_included else 14)
    # functions keep grep/find but drop browser tools when unavailable
    assert len(TOOL_FUNCTIONS) == 34 - (0 if browser_included else 14)

    # Verify tool names in the full tool list
    all_tool_names = [tool["function"]["name"] for tool in ALL_TOOLS]
    # File operations
    assert "read_file" in all_tool_names
    assert "read_lines" in all_tool_names
    # Code analysis
    assert "code_structure" in all_tool_names
    assert "get_repo_map" in all_tool_names
    # File editing
    assert "edit_file" in all_tool_names
    assert "write_file" in all_tool_names
    # Skills
    assert "list_skills" in all_tool_names
    assert "use_skill" in all_tool_names
    # Web tools
    assert "web_search" in all_tool_names
    assert "web_fetch" in all_tool_names
    # Shell
    assert "run_shell" in all_tool_names
    # Optional tools (disabled by default but available)
    assert "grep" in all_tool_names
    assert "find" in all_tool_names
    # TODO tools (6)
    assert "todo_add" in all_tool_names
    assert "todo_list" in all_tool_names
    assert "todo_complete" in all_tool_names
    assert "todo_update" in all_tool_names
    assert "todo_remove" in all_tool_names
    assert "todo_clear" in all_tool_names
    # User interaction
    assert "ask_user" in all_tool_names

    # Verify optional tools are NOT in the default filtered list
    default_tool_names = [tool["function"]["name"] for tool in TOOLS]
    assert "grep" not in default_tool_names
    assert "find" not in default_tool_names


def test_agent_system_prompt():
    """Test that the agent has proper system prompt."""
    from patchpal.agent.function_calling import SYSTEM_PROMPT, _get_current_datetime_message

    # Verify system prompt has key principles
    assert "expert software engineer" in SYSTEM_PROMPT.lower()
    assert "read files before editing" in SYSTEM_PROMPT.lower()
    assert "security" in SYSTEM_PROMPT.lower()
    assert "concise" in SYSTEM_PROMPT.lower()

    # Verify dynamic date message function works correctly
    datetime_msg = _get_current_datetime_message()
    assert "Current Date" in datetime_msg
    assert "Today is" in datetime_msg


def test_create_agent_bedrock_env_setup(monkeypatch):
    """Test that Bedrock environment variables are set up correctly."""
    import os

    # Clear any existing AWS env vars
    for key in ["AWS_REGION_NAME", "AWS_BEDROCK_RUNTIME_ENDPOINT"]:
        monkeypatch.delenv(key, raising=False)

    # Set Bedrock-specific env vars
    monkeypatch.setenv("AWS_BEDROCK_REGION", "us-gov-east-1")
    monkeypatch.setenv(
        "AWS_BEDROCK_ENDPOINT", "https://vpce-test.bedrock-runtime.us-gov-east-1.vpce.amazonaws.com"
    )

    from patchpal.agent import create_agent

    # Create agent with Bedrock model
    agent = create_agent(model_id="bedrock/anthropic.claude-sonnet-4-5-v1:0")

    # Verify environment variables were mapped
    assert os.getenv("AWS_REGION_NAME") == "us-gov-east-1"
    assert (
        os.getenv("AWS_BEDROCK_RUNTIME_ENDPOINT")
        == "https://vpce-test.bedrock-runtime.us-gov-east-1.vpce.amazonaws.com"
    )

    # Verify agent has drop_params set for Bedrock
    assert agent.litellm_kwargs.get("drop_params")


def test_create_agent_bedrock_arn_auto_detection(monkeypatch):
    """Test that Bedrock ARNs are automatically detected and prefixed."""

    # Clear any existing AWS env vars
    for key in ["AWS_REGION_NAME", "AWS_BEDROCK_RUNTIME_ENDPOINT"]:
        monkeypatch.delenv(key, raising=False)

    from patchpal.agent import create_agent

    # Create agent with bare ARN (without bedrock/ prefix)
    arn = "arn:aws-us-gov:bedrock:us-gov-east-1:012345678901:inference-profile/us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0"
    agent = create_agent(model_id=arn)

    # Verify bedrock/ prefix was automatically added and drop_params set
    assert agent.model_id == f"bedrock/{arn}"
    assert agent.litellm_kwargs.get("drop_params")


def test_create_agent_bedrock_model_id_auto_detection():
    """Test that standard Bedrock model IDs are automatically detected."""
    from patchpal.agent import create_agent

    # Create agent with bare Bedrock model ID
    agent = create_agent(model_id="anthropic.claude-v2")

    # Verify bedrock/ prefix was automatically added and drop_params set
    assert agent.model_id == "bedrock/anthropic.claude-v2"
    assert agent.litellm_kwargs.get("drop_params")


def test_agent_run_simple_response(monkeypatch):
    """Test agent.run() with a simple text response (no tool calls)."""
    from patchpal.agent import create_agent

    # Mock litellm.completion to return a simple text response
    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message = MagicMock()
    mock_response.choices[0].message.content = "Hello! I can help you."
    mock_response.choices[0].message.tool_calls = None
    # Add usage data for reactive context management
    mock_response.usage = MagicMock()
    mock_response.usage.prompt_tokens = 100
    mock_response.usage.completion_tokens = 20

    with patch("patchpal.agent.function_calling.litellm.completion", return_value=mock_response):
        agent = create_agent()
        result = agent.run("Hello")

        assert result == "Hello! I can help you."
        assert len(agent.messages) == 2  # User message + assistant response


def test_agent_run_with_tool_call(monkeypatch):
    """Test agent.run() with a tool call."""
    from patchpal.agent import create_agent

    # First response: agent wants to call read_file
    tool_call = MagicMock()
    tool_call.id = "call_123"
    tool_call.function.name = "read_file"
    tool_call.function.arguments = '{"path": "test.py"}'

    mock_response1 = MagicMock()
    mock_response1.choices = [MagicMock()]
    mock_response1.choices[0].message = MagicMock()
    mock_response1.choices[0].message.content = ""
    mock_response1.choices[0].message.tool_calls = [tool_call]
    # Add usage data
    mock_response1.usage = MagicMock()
    mock_response1.usage.prompt_tokens = 150
    mock_response1.usage.completion_tokens = 30

    # Second response: agent responds after tool execution
    mock_response2 = MagicMock()
    mock_response2.choices = [MagicMock()]
    mock_response2.choices[0].message = MagicMock()
    mock_response2.choices[0].message.content = "The file contains Python code"
    mock_response2.choices[0].message.tool_calls = None
    # Add usage data
    mock_response2.usage = MagicMock()
    mock_response2.usage.prompt_tokens = 200
    mock_response2.usage.completion_tokens = 25

    with patch(
        "patchpal.agent.function_calling.litellm.completion",
        side_effect=[mock_response1, mock_response2],
    ):
        with patch("patchpal.tools.read_file", return_value="def hello(): pass"):
            agent = create_agent()
            # Disable permissions for test
            monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")

            result = agent.run("Read test.py")

            assert result == "The file contains Python code"
            # Should have: user message, assistant with tool call, tool result, assistant response
            assert len(agent.messages) == 4


def test_web_tools_enabled_by_default():
    """Test that web tools are enabled by default."""
    # Need to reload module to pick up default env var
    import sys

    # Remove patchpal.agent from cache if present
    # Clear agent modules from cache for fresh import
    for mod in list(sys.modules.keys()):
        if mod.startswith("patchpal.agent"):
            del sys.modules[mod]

    # Import fresh module
    from patchpal.agent.function_calling import TOOL_FUNCTIONS, TOOLS

    # Verify web tools are present
    tool_names = [tool["function"]["name"] for tool in TOOLS]
    assert "web_search" in tool_names
    assert "web_fetch" in tool_names
    assert "web_search" in TOOL_FUNCTIONS
    assert "web_fetch" in TOOL_FUNCTIONS


def test_web_tools_can_be_disabled(monkeypatch):
    """Test that web tools can be disabled via environment variable."""
    import sys

    # Set environment variable before importing
    monkeypatch.setenv("PATCHPAL_ENABLE_WEB", "false")

    # Remove patchpal.agent from cache to force reload
    # Clear agent modules from cache for fresh import
    for mod in list(sys.modules.keys()):
        if mod.startswith("patchpal.agent"):
            del sys.modules[mod]

    # Import module with web tools disabled
    from patchpal.agent.function_calling import SYSTEM_PROMPT, TOOL_FUNCTIONS, TOOLS

    # Verify web tools are not present
    tool_names = [tool["function"]["name"] for tool in TOOLS]
    assert "web_search" not in tool_names
    assert "web_fetch" not in tool_names
    assert "web_search" not in TOOL_FUNCTIONS
    assert "web_fetch" not in TOOL_FUNCTIONS

    # Verify system prompt doesn't mention web tools
    assert "web_search" not in SYSTEM_PROMPT
    assert "web_fetch" not in SYSTEM_PROMPT

    # Clean up - remove from cache so other tests get default behavior
    del sys.modules["patchpal.agent"]


def test_web_tools_disabled_with_various_values(monkeypatch):
    """Test that PATCHPAL_ENABLE_WEB accepts various false values."""
    import sys

    for false_value in ["false", "False", "FALSE", "0", "no", "No", "NO"]:
        # Set environment variable
        monkeypatch.setenv("PATCHPAL_ENABLE_WEB", false_value)

        # Clear agent modules from cache for fresh import
        for mod in list(sys.modules.keys()):
            if mod.startswith("patchpal.agent") or mod.startswith("patchpal.tools"):
                del sys.modules[mod]

        # Import module
        from patchpal.agent.function_calling import TOOLS

        # Verify web tools are not present
        tool_names = [tool["function"]["name"] for tool in TOOLS]
        assert "web_search" not in tool_names, (
            f"web_search should be disabled with value '{false_value}'"
        )
        assert "web_fetch" not in tool_names, (
            f"web_fetch should be disabled with value '{false_value}'"
        )

        # Clean up
        for mod in list(sys.modules.keys()):
            if mod.startswith("patchpal.agent") or mod.startswith("patchpal.tools"):
                del sys.modules[mod]


def test_agent_returns_immediately_on_cancellation(monkeypatch):
    """Test that agent returns immediately when user cancels operation (no extra API calls)."""
    from patchpal.agent import create_agent

    # Disable permissions for this test
    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")

    # Track how many times litellm.completion is called
    call_count = [0]

    def mock_completion(*args, **kwargs):
        call_count[0] += 1

        # First call: agent wants to call run_shell
        tool_call = MagicMock()
        tool_call.id = "call_123"
        tool_call.function.name = "run_shell"
        tool_call.function.arguments = '{"cmd": "echo test"}'

        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message = MagicMock()
        mock_response.choices[0].message.content = ""
        mock_response.choices[0].message.tool_calls = [tool_call]

        return mock_response

    # Mock run_shell to return exact cancellation message (simulating user pressing "3")
    def mock_run_shell(cmd):
        return "Operation cancelled by user."  # Exact message from permissions.py

    # Patch the TOOL_FUNCTIONS dict directly since it's populated at import time
    from patchpal.agent.function_calling import TOOL_FUNCTIONS

    original_run_shell = TOOL_FUNCTIONS["run_shell"]
    TOOL_FUNCTIONS["run_shell"] = mock_run_shell

    try:
        with patch(
            "patchpal.agent.function_calling.litellm.completion", side_effect=mock_completion
        ):
            agent = create_agent()

            result = agent.run("Run echo test")

            # Verify agent made only ONE API call (not two)
            # Without the fix, it would make a second call to process the cancellation
            assert call_count[0] == 1, f"Expected 1 API call, got {call_count[0]}"

            # Verify the result is the cancellation message
            assert "Operation cancelled by user" in result
    finally:
        # Restore original function
        TOOL_FUNCTIONS["run_shell"] = original_run_shell


def test_cancellation_skips_rest_of_tool_call_batch(monkeypatch):
    """Cancelling one call in a batch skips the remaining calls instead of prompting for each.

    Regression: pressing Ctrl-C at a permission prompt cancelled that call, but the next
    call in the same batch immediately showed another prompt (once per remaining call).
    """
    from patchpal.agent import create_agent
    from patchpal.agent.function_calling import TOOL_FUNCTIONS

    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")
    monkeypatch.setenv("PATCHPAL_STREAM_OUTPUT", "false")

    executed = []

    def make_tool_call(call_id, name, args):
        tc = MagicMock()
        tc.id = call_id
        tc.function.name = name
        tc.function.arguments = args
        return tc

    def mock_completion(*args, **kwargs):
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message = MagicMock()
        mock_response.choices[0].message.content = ""
        mock_response.choices[0].message.tool_calls = [
            make_tool_call(
                "call_1", "edit_file", '{"path": "a.py", "old_string": "x", "new_string": "y"}'
            ),
            make_tool_call(
                "call_2", "edit_file", '{"path": "b.py", "old_string": "x", "new_string": "y"}'
            ),
            make_tool_call("call_3", "read_file", '{"path": "c.py"}'),
        ]
        return mock_response

    def mock_edit_file(path, old_string, new_string):
        executed.append(("edit_file", path))
        if path == "a.py":
            return "Operation cancelled by user."  # User pressed Ctrl-C at the prompt
        return f"Edited {path}"

    def mock_read_file(path):
        executed.append(("read_file", path))  # No permission needed, so it would run silently
        return "contents"

    originals = {name: TOOL_FUNCTIONS[name] for name in ("edit_file", "read_file")}
    TOOL_FUNCTIONS["edit_file"] = mock_edit_file
    TOOL_FUNCTIONS["read_file"] = mock_read_file

    try:
        with patch(
            "patchpal.agent.function_calling.litellm.completion", side_effect=mock_completion
        ) as completion:
            agent = create_agent()
            result = agent.run("Make some edits")

        # Only the cancelled call ran; the rest of the batch was skipped
        assert executed == [("edit_file", "a.py")]
        assert result == "Operation cancelled by user."
        assert completion.call_count == 1  # Returned without another LLM call

        # Every tool call still has exactly one result (required by Bedrock/Anthropic)
        tool_results = [m for m in agent.messages if m.get("role") == "tool"]
        assert [m["tool_call_id"] for m in tool_results] == ["call_1", "call_2", "call_3"]
        assert tool_results[0]["content"] == "Operation cancelled by user."
        for skipped in tool_results[1:]:
            assert skipped["content"].startswith("Skipped: a previous operation")
    finally:
        TOOL_FUNCTIONS.update(originals)


def test_agent_doesnt_trigger_on_file_containing_cancellation_text(monkeypatch):
    """Test that reading a file containing 'Operation cancelled by user' doesn't trigger early exit."""
    from patchpal.agent.function_calling import TOOL_FUNCTIONS, create_agent

    # Disable permissions for this test
    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")

    call_count = [0]

    def mock_completion(*args, **kwargs):
        call_count[0] += 1

        if call_count[0] == 1:
            # First call: agent wants to call read_file
            tool_call = MagicMock()
            tool_call.id = "call_123"
            tool_call.function.name = "read_file"
            tool_call.function.arguments = '{"path": "test.txt"}'

            mock_response = MagicMock()
            mock_response.choices = [MagicMock()]
            mock_response.choices[0].message = MagicMock()
            mock_response.choices[0].message.content = ""
            mock_response.choices[0].message.tool_calls = [tool_call]
            mock_response.usage = MagicMock()
            mock_response.usage.prompt_tokens = 150
            mock_response.usage.completion_tokens = 30

            return mock_response
        else:
            # Second call: agent responds after reading the file
            mock_response = MagicMock()
            mock_response.choices = [MagicMock()]
            mock_response.choices[0].message = MagicMock()
            mock_response.choices[
                0
            ].message.content = "The file contains documentation about cancellation."
            mock_response.choices[0].message.tool_calls = None
            mock_response.usage = MagicMock()
            mock_response.usage.prompt_tokens = 200
            mock_response.usage.completion_tokens = 25

            return mock_response

    # Mock read_file to return content that includes the cancellation phrase
    def mock_read_file(path):
        return "Documentation: When user presses 3, the system shows 'Operation cancelled by user.' message."

    # Patch TOOL_FUNCTIONS dict
    original_read_file = TOOL_FUNCTIONS["read_file"]
    TOOL_FUNCTIONS["read_file"] = mock_read_file

    try:
        with patch(
            "patchpal.agent.function_calling.litellm.completion", side_effect=mock_completion
        ):
            agent = create_agent()

            result = agent.run("Read the test file")

            # Verify agent made TWO API calls (not one)
            # If the cancellation check was too broad, it would exit after first call
            assert call_count[0] == 2, f"Expected 2 API calls, got {call_count[0]}"

            # Verify the result is the agent's synthesized response, not raw file contents
            assert result == "The file contains documentation about cancellation."
            assert "Documentation:" not in result  # Should not be raw file contents
    finally:
        # Restore original function
        TOOL_FUNCTIONS["read_file"] = original_read_file


def test_prompt_caching_detection():
    """Test that prompt caching is correctly detected for supported models."""
    from patchpal.agent.function_calling import _supports_prompt_caching

    # Anthropic models should support caching
    assert _supports_prompt_caching("anthropic/claude-sonnet-4-5")
    assert _supports_prompt_caching("anthropic/claude-opus-4")

    # Bedrock Anthropic models should support caching
    assert _supports_prompt_caching("bedrock/anthropic.claude-sonnet-4-5-v1:0")
    assert _supports_prompt_caching("bedrock/anthropic.claude-v2")

    # Bedrock Nova models should support caching
    assert _supports_prompt_caching("bedrock/amazon.nova-pro-v1:0")
    assert _supports_prompt_caching("bedrock/amazon.nova-lite-v1:0")

    # Non-Anthropic/Nova models should not support caching
    assert not _supports_prompt_caching("openai/gpt-4o")
    assert not _supports_prompt_caching("ollama_chat/llama3.1")


def test_prompt_caching_application_anthropic():
    """Test that prompt caching markers are correctly applied for Anthropic models."""
    from patchpal.agent.function_calling import _apply_prompt_caching

    messages = [
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi there!"},
        {"role": "user", "content": "How are you?"},
    ]

    # Test with direct Anthropic API
    cached_messages = _apply_prompt_caching(messages.copy(), "anthropic/claude-sonnet-4-5")

    # System message should have cache_control inside content block
    assert isinstance(cached_messages[0]["content"], list)
    assert cached_messages[0]["content"][0]["type"] == "text"
    assert "cache_control" in cached_messages[0]["content"][0]
    assert cached_messages[0]["content"][0]["cache_control"] == {"type": "ephemeral"}

    # Last 2 messages should have cache_control inside content blocks
    assert isinstance(cached_messages[-1]["content"], list)  # Last user message
    assert "cache_control" in cached_messages[-1]["content"][0]
    assert isinstance(cached_messages[-2]["content"], list)  # Last assistant message
    assert "cache_control" in cached_messages[-2]["content"][0]


def test_prompt_caching_application_bedrock_anthropic():
    """Test that prompt caching markers use cache_control for Bedrock Anthropic models."""
    from patchpal.agent.function_calling import _apply_prompt_caching

    messages = [
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi there!"},
        {"role": "user", "content": "How are you?"},
    ]

    # Test with Bedrock Anthropic model - should use cache_control (same as direct Anthropic)
    cached_messages = _apply_prompt_caching(
        messages.copy(), "bedrock/anthropic.claude-sonnet-4-5-v1:0"
    )

    # System message should have cache_control inside content block (NOT cachePoint)
    assert isinstance(cached_messages[0]["content"], list)
    assert cached_messages[0]["content"][0]["type"] == "text"
    assert "cache_control" in cached_messages[0]["content"][0]
    assert cached_messages[0]["content"][0]["cache_control"] == {"type": "ephemeral"}

    # Last 2 messages should have cache_control inside content blocks
    assert isinstance(cached_messages[-1]["content"], list)
    assert "cache_control" in cached_messages[-1]["content"][0]
    assert isinstance(cached_messages[-2]["content"], list)
    assert "cache_control" in cached_messages[-2]["content"][0]


def test_prompt_caching_application_bedrock_nova():
    """Test that prompt caching markers use cachePoint for Bedrock Nova models."""
    from patchpal.agent.function_calling import _apply_prompt_caching

    messages = [
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi there!"},
        {"role": "user", "content": "How are you?"},
    ]

    # Test with Bedrock Nova model - should use cachePoint
    cached_messages = _apply_prompt_caching(messages.copy(), "bedrock/amazon.nova-pro-v1:0")

    # System message should have cachePoint inside content block
    assert isinstance(cached_messages[0]["content"], list)
    assert cached_messages[0]["content"][0]["type"] == "text"
    assert "cachePoint" in cached_messages[0]["content"][0]
    assert cached_messages[0]["content"][0]["cachePoint"] == {"type": "default"}

    # Last 2 messages should have cachePoint inside content blocks
    assert isinstance(cached_messages[-1]["content"], list)
    assert "cachePoint" in cached_messages[-1]["content"][0]
    assert isinstance(cached_messages[-2]["content"], list)
    assert "cachePoint" in cached_messages[-2]["content"][0]


def test_prompt_caching_no_modification_for_unsupported():
    """Test that prompt caching doesn't modify messages for unsupported models."""
    from patchpal.agent.function_calling import _apply_prompt_caching

    messages = [
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "user", "content": "Hello"},
    ]

    # Test with non-Anthropic model
    cached_messages = _apply_prompt_caching(messages.copy(), "openai/gpt-4o")

    # Messages should be unchanged
    assert "cache_control" not in cached_messages[0]
    assert "cachePoint" not in cached_messages[0]
    assert cached_messages == messages


def test_prompt_caching_idempotent():
    """Test that applying caching multiple times doesn't add duplicate markers."""
    from patchpal.agent.function_calling import _apply_prompt_caching

    messages = [
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "user", "content": "Hello"},
    ]

    # Apply caching twice
    cached_once = _apply_prompt_caching(messages.copy(), "anthropic/claude-sonnet-4-5")
    cached_twice = _apply_prompt_caching(cached_once.copy(), "anthropic/claude-sonnet-4-5")

    # Should have the same structure after second application
    assert cached_once[0]["content"][0] == cached_twice[0]["content"][0]
    assert cached_once[1]["content"][0] == cached_twice[1]["content"][0]

    # Should only have one cache_control marker per message
    assert len([k for k in cached_twice[0]["content"][0].keys() if "cache" in k]) == 1
    assert len([k for k in cached_twice[1]["content"][0].keys() if "cache" in k]) == 1


def _has_cache_marker(message):
    """Return True if a message's content carries a cache_control/cachePoint marker."""
    content = message.get("content")
    if not isinstance(content, list):
        return False
    return any(
        isinstance(block, dict) and ("cache_control" in block or "cachePoint" in block)
        for block in content
    )


def test_prompt_caching_excludes_trailing_datetime_system_message():
    """Regression test for the prompt-caching cost fix.

    The volatile per-call date/time is appended as a TRAILING system message
    (after the conversation), while the static SYSTEM_PROMPT is the FIRST
    system message. Only the first system message forms a stable, cacheable
    prefix; a breakpoint on the trailing date/time would change every call,
    invalidating the cached prefix and wasting a (Bedrock-limited) breakpoint.

    This test locks in that invariant: _apply_prompt_caching must mark the
    first system message but must NOT mark a trailing system message.
    See DATETIME_CACHE_PREFIX_FIX.md / COST_RECOMMENDATIONS_RANKED.md (Tier 2).
    """
    from patchpal.agent.function_calling import _apply_prompt_caching

    # Mirrors the message assembly in PatchPalAgent.run(): static SYSTEM_PROMPT
    # first, conversation in the middle, volatile date/time appended last.
    messages = [
        {"role": "system", "content": "STATIC SYSTEM PROMPT (cacheable)"},
        {"role": "user", "content": "Hello"},
        {"role": "assistant", "content": "Hi there!"},
        {"role": "user", "content": "How are you?"},
        {"role": "system", "content": "## Current Date and Time\nToday is ..."},
    ]

    cached = _apply_prompt_caching(messages.copy(), "anthropic/claude-sonnet-4-5")

    # First (static) system message MUST be cached.
    assert cached[0]["role"] == "system"
    assert _has_cache_marker(cached[0]), "static SYSTEM_PROMPT should be cached"

    # Trailing (volatile) date/time system message MUST NOT be cached.
    assert cached[-1]["role"] == "system"
    assert not _has_cache_marker(cached[-1]), (
        "trailing per-call date/time must never receive a cache breakpoint"
    )

    # Exactly one system message should carry a marker (the static prefix).
    cached_system_count = sum(
        1 for m in cached if m.get("role") == "system" and _has_cache_marker(m)
    )
    assert cached_system_count == 1


def test_prompt_caching_does_not_persist_markers_on_list_content():
    """Cache markers must not leak into the caller's messages (e.g. self.messages).

    Multimodal tool results (Anthropic images) have list content. Marking them in
    place persisted the marker into history; stale markers then accumulated and
    filled Bedrock's 4 slots, so the newest messages were never cached.
    """
    from patchpal.agent.function_calling import _apply_prompt_caching

    model = "anthropic/claude-sonnet-4-5"
    history = []
    for turn in range(6):
        history.append({"role": "user", "content": f"q{turn}"})
        history.append(
            {
                "role": "tool",
                "tool_call_id": f"t{turn}",
                "name": "read_file",
                "content": [
                    {"type": "text", "text": "Image loaded successfully"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}},
                ],
            }
        )
        messages = [{"role": "system", "content": "SYSTEM PROMPT"}] + history
        cached = _apply_prompt_caching(messages, model)

        # Newest two messages and the system prompt are always cached
        assert _has_cache_marker(cached[0])
        assert _has_cache_marker(cached[-1])
        assert _has_cache_marker(cached[-2])
        # History itself is never mutated
        assert not any(_has_cache_marker(m) for m in history)


def test_datetime_message_distinct_from_system_prompt():
    """The date/time message must be a separate string from SYSTEM_PROMPT.

    The fix depends on keeping the volatile date/time OUT of the static
    SYSTEM_PROMPT so the latter stays byte-identical (and cacheable) across
    calls. This guards against a future refactor folding the date/time back
    into the system prompt.
    """
    from patchpal.agent.function_calling import SYSTEM_PROMPT, _get_current_datetime_message

    datetime_msg = _get_current_datetime_message()

    assert "Current Date" in datetime_msg
    # The static prompt must not embed the volatile date.
    assert "Current Date" not in SYSTEM_PROMPT


def test_agent_handles_keyboard_interrupt_during_tool_execution(monkeypatch):
    """Test that agent properly cleans up conversation state when interrupted during tool execution."""
    from patchpal.agent import create_agent

    # Disable permissions for this test
    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")

    # Mock litellm.completion to return a tool call
    tool_call = MagicMock()
    tool_call.id = "call_abc123"
    tool_call.function.name = "read_file"
    tool_call.function.arguments = '{"path": "test.txt"}'

    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message = MagicMock()
    mock_response.choices[0].message.content = "Let me read that file."
    mock_response.choices[0].message.tool_calls = [tool_call]

    # Mock read_file to raise KeyboardInterrupt (simulating user pressing CTRL-C)
    from patchpal.agent.function_calling import TOOL_FUNCTIONS

    original_read_file = TOOL_FUNCTIONS["read_file"]

    def mock_read_file_interrupt(path):
        raise KeyboardInterrupt()

    TOOL_FUNCTIONS["read_file"] = mock_read_file_interrupt

    try:
        with patch(
            "patchpal.agent.function_calling.litellm.completion", return_value=mock_response
        ):
            agent = create_agent()

            # Run should raise KeyboardInterrupt
            try:
                agent.run("Read test.txt")
                assert False, "Expected KeyboardInterrupt to be raised"
            except KeyboardInterrupt:
                pass

            # Verify conversation state is valid
            # Should have: user message, assistant with tool_calls, tool error response
            assert len(agent.messages) == 3

            # Check user message
            assert agent.messages[0]["role"] == "user"

            # Check assistant message with tool_calls
            assert agent.messages[1]["role"] == "assistant"
            assert agent.messages[1]["tool_calls"] is not None
            assert len(agent.messages[1]["tool_calls"]) == 1

            # Check error tool response was added
            assert agent.messages[2]["role"] == "tool"
            assert agent.messages[2]["tool_call_id"] == "call_abc123"
            assert agent.messages[2]["name"] == "read_file"
            assert "interrupted" in agent.messages[2]["content"].lower()

    finally:
        TOOL_FUNCTIONS["read_file"] = original_read_file


def test_agent_handles_keyboard_interrupt_with_multiple_tool_calls(monkeypatch):
    """Test that agent adds error responses for ALL pending tool calls when interrupted."""
    from patchpal.agent import create_agent

    # Disable permissions for this test
    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")

    # Mock litellm.completion to return multiple tool calls
    tool_call_1 = MagicMock()
    tool_call_1.id = "call_1"
    tool_call_1.function.name = "read_file"
    tool_call_1.function.arguments = '{"path": "file1.txt"}'

    tool_call_2 = MagicMock()
    tool_call_2.id = "call_2"
    tool_call_2.function.name = "read_file"
    tool_call_2.function.arguments = '{"path": "file2.txt"}'

    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message = MagicMock()
    mock_response.choices[0].message.content = ""
    mock_response.choices[0].message.tool_calls = [tool_call_1, tool_call_2]

    # Mock read_file to raise KeyboardInterrupt on first call
    from patchpal.agent.function_calling import TOOL_FUNCTIONS

    original_read_file = TOOL_FUNCTIONS["read_file"]

    call_count = [0]

    def mock_read_file_interrupt(path):
        call_count[0] += 1
        if call_count[0] == 1:
            raise KeyboardInterrupt()
        return "This shouldn't be reached"

    TOOL_FUNCTIONS["read_file"] = mock_read_file_interrupt

    try:
        with patch(
            "patchpal.agent.function_calling.litellm.completion", return_value=mock_response
        ):
            agent = create_agent()

            # Run should raise KeyboardInterrupt
            try:
                agent.run("Read both files")
                assert False, "Expected KeyboardInterrupt to be raised"
            except KeyboardInterrupt:
                pass

            # Verify conversation state has error responses for ALL tool calls
            # Should have: user message, assistant with 2 tool_calls, 2 tool error responses
            assert len(agent.messages) == 4

            # Check assistant message
            assert agent.messages[1]["role"] == "assistant"
            assert len(agent.messages[1]["tool_calls"]) == 2

            # Check both error responses were added
            tool_responses = [msg for msg in agent.messages if msg.get("role") == "tool"]
            assert len(tool_responses) == 2

            # Verify both tool_call_ids are present
            response_ids = {msg["tool_call_id"] for msg in tool_responses}
            assert response_ids == {"call_1", "call_2"}

            # Both should have error messages
            for response in tool_responses:
                assert "interrupted" in response["content"].lower()

    finally:
        TOOL_FUNCTIONS["read_file"] = original_read_file


def test_agent_handles_keyboard_interrupt_after_partial_tool_results(monkeypatch):
    """Ctrl-C on a later tool call must still add results for the remaining calls.

    Regression: cleanup only checked messages[-1]; once the first tool result was
    appended, the assistant message was no longer last, so the interrupted calls got
    no result and Bedrock rejected every later request ("Expected toolResult blocks").
    """
    from patchpal.agent import create_agent
    from patchpal.agent.function_calling import TOOL_FUNCTIONS

    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")

    tool_calls = []
    for i in range(1, 4):
        tc = MagicMock()
        tc.id = f"call_{i}"
        tc.function.name = "read_file"
        tc.function.arguments = f'{{"path": "file{i}.txt"}}'
        tool_calls.append(tc)

    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message = MagicMock()
    mock_response.choices[0].message.content = ""
    mock_response.choices[0].message.tool_calls = tool_calls

    original_read_file = TOOL_FUNCTIONS["read_file"]
    call_count = [0]

    def mock_read_file(path):
        call_count[0] += 1
        if call_count[0] == 2:
            raise KeyboardInterrupt()
        return "contents"

    TOOL_FUNCTIONS["read_file"] = mock_read_file
    try:
        with patch(
            "patchpal.agent.function_calling.litellm.completion", return_value=mock_response
        ):
            agent = create_agent()
            with pytest.raises(KeyboardInterrupt):
                agent.run("Read three files")

            tool_msgs = [m for m in agent.messages if m.get("role") == "tool"]
            assert [m["tool_call_id"] for m in tool_msgs] == ["call_1", "call_2", "call_3"]
            assert tool_msgs[0]["content"] == "contents"
            assert "interrupted" in tool_msgs[1]["content"].lower()
            assert "interrupted" in tool_msgs[2]["content"].lower()
    finally:
        TOOL_FUNCTIONS["read_file"] = original_read_file


def test_agent_keyboard_interrupt_after_successful_retry(monkeypatch):
    """Test that after cleaning up from interrupt, agent can be used again successfully."""
    from patchpal.agent import create_agent

    # Disable permissions for this test
    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")

    # First call: return a tool call
    tool_call = MagicMock()
    tool_call.id = "call_xyz"
    tool_call.function.name = "read_file"
    tool_call.function.arguments = '{"path": "test.py"}'

    mock_response_1 = MagicMock()
    mock_response_1.choices = [MagicMock()]
    mock_response_1.choices[0].message = MagicMock()
    mock_response_1.choices[0].message.content = ""
    mock_response_1.choices[0].message.tool_calls = [tool_call]
    mock_response_1.usage = MagicMock()
    mock_response_1.usage.prompt_tokens = 150
    mock_response_1.usage.completion_tokens = 30

    # Second call: return success response (after interrupt and retry)
    mock_response_2 = MagicMock()
    mock_response_2.choices = [MagicMock()]
    mock_response_2.choices[0].message = MagicMock()
    mock_response_2.choices[0].message.content = "I found the Python code."
    mock_response_2.choices[0].message.tool_calls = None
    mock_response_2.usage = MagicMock()
    mock_response_2.usage.prompt_tokens = 200
    mock_response_2.usage.completion_tokens = 25

    # Mock read_file to raise interrupt first, then succeed
    from patchpal.agent.function_calling import TOOL_FUNCTIONS

    original_read_file = TOOL_FUNCTIONS["read_file"]

    call_count = [0]

    def mock_read_file_conditional(path):
        call_count[0] += 1
        if call_count[0] == 1:
            raise KeyboardInterrupt()
        return "def hello(): pass"

    TOOL_FUNCTIONS["read_file"] = mock_read_file_conditional

    try:
        with patch(
            "patchpal.agent.function_calling.litellm.completion",
            side_effect=[mock_response_1, mock_response_2],
        ):
            agent = create_agent()

            # First run: should be interrupted
            try:
                agent.run("Read test.py")
                assert False, "Expected KeyboardInterrupt"
            except KeyboardInterrupt:
                pass

            # Verify state after interrupt - should have error response
            assert len(agent.messages) == 3
            assert agent.messages[2]["role"] == "tool"
            assert "interrupted" in agent.messages[2]["content"].lower()

            # Second run: should succeed (using the error responses from cleanup)
            # The agent should be able to continue from the cleaned-up state
            result = agent.run("Try again")

            # Should complete successfully
            assert result == "I found the Python code."

    finally:
        TOOL_FUNCTIONS["read_file"] = original_read_file


def test_cache_token_tracking():
    """Test that cache token statistics are tracked correctly."""
    from patchpal.agent import create_agent

    agent = create_agent()

    # Verify cache token counters are initialized
    assert hasattr(agent, "cumulative_cache_creation_tokens")
    assert hasattr(agent, "cumulative_cache_read_tokens")
    assert agent.cumulative_cache_creation_tokens == 0
    assert agent.cumulative_cache_read_tokens == 0

    # Mock response with cache statistics
    mock_response = MagicMock()
    mock_response.usage.prompt_tokens = 1000
    mock_response.usage.completion_tokens = 100
    mock_response.usage.cache_creation_input_tokens = 500
    mock_response.usage.cache_read_input_tokens = 400
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message.content = "Test response"
    mock_response.choices[0].message.tool_calls = None

    # Mock the completion call
    with patch("patchpal.agent.function_calling.litellm.completion", return_value=mock_response):
        agent.run("test")

        # Verify cache tokens were tracked
        assert agent.cumulative_cache_creation_tokens == 500
        assert agent.cumulative_cache_read_tokens == 400
        assert agent.cumulative_input_tokens == 1000
        assert agent.cumulative_output_tokens == 100


def test_cache_token_tracking_without_cache():
    """Test that agent handles responses without cache statistics gracefully."""
    from patchpal.agent import create_agent

    agent = create_agent()

    # Mock response without cache statistics
    mock_response = MagicMock()
    mock_response.usage.prompt_tokens = 1000
    mock_response.usage.completion_tokens = 100
    # No cache_creation_input_tokens or cache_read_input_tokens attributes
    delattr(mock_response.usage, "cache_creation_input_tokens")
    delattr(mock_response.usage, "cache_read_input_tokens")
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message.content = "Test response"
    mock_response.choices[0].message.tool_calls = None

    # Mock the completion call
    with patch("patchpal.agent.function_calling.litellm.completion", return_value=mock_response):
        agent.run("test")

        # Verify regular tokens were tracked but cache tokens remain at 0
        assert agent.cumulative_cache_creation_tokens == 0
        assert agent.cumulative_cache_read_tokens == 0
        assert agent.cumulative_input_tokens == 1000
        assert agent.cumulative_output_tokens == 100


def test_govcloud_detection_from_arn(monkeypatch):
    """Test that GovCloud is detected from model ARN."""
    from patchpal.agent.function_calling import _is_govcloud_bedrock

    # Clear environment variables
    monkeypatch.delenv("AWS_BEDROCK_REGION", raising=False)
    monkeypatch.delenv("AWS_REGION_NAME", raising=False)

    # Test GovCloud ARN
    govcloud_arn = "bedrock/arn:aws-us-gov:bedrock:us-gov-east-1:123456789012:inference-profile/us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0"
    assert _is_govcloud_bedrock(govcloud_arn) is True

    # Test commercial ARN
    commercial_arn = "bedrock/arn:aws:bedrock:us-east-1:123456789012:inference-profile/anthropic.claude-sonnet-4-5-v1:0"
    assert _is_govcloud_bedrock(commercial_arn) is False


def test_govcloud_detection_from_env_bedrock_region(monkeypatch):
    """Test that GovCloud is detected from AWS_BEDROCK_REGION environment variable."""
    from patchpal.agent.function_calling import _is_govcloud_bedrock

    # Clear AWS_REGION_NAME
    monkeypatch.delenv("AWS_REGION_NAME", raising=False)

    # Test with GovCloud region
    monkeypatch.setenv("AWS_BEDROCK_REGION", "us-gov-east-1")
    assert _is_govcloud_bedrock("bedrock/anthropic.claude-sonnet-4-5-v1:0") is True

    # Test with commercial region
    monkeypatch.setenv("AWS_BEDROCK_REGION", "us-east-1")
    assert _is_govcloud_bedrock("bedrock/anthropic.claude-sonnet-4-5-v1:0") is False


def test_govcloud_detection_from_env_region_name(monkeypatch):
    """Test that GovCloud is detected from AWS_REGION_NAME environment variable."""
    from patchpal.agent.function_calling import _is_govcloud_bedrock

    # Clear AWS_BEDROCK_REGION
    monkeypatch.delenv("AWS_BEDROCK_REGION", raising=False)

    # Test with GovCloud region
    monkeypatch.setenv("AWS_REGION_NAME", "us-gov-west-1")
    assert _is_govcloud_bedrock("bedrock/anthropic.claude-sonnet-4-5-v1:0") is True

    # Test with commercial region
    monkeypatch.setenv("AWS_REGION_NAME", "us-west-2")
    assert _is_govcloud_bedrock("bedrock/anthropic.claude-sonnet-4-5-v1:0") is False


def test_govcloud_pricing_adjustment(monkeypatch):
    """Test that GovCloud pricing is adjusted by 1.2x multiplier."""
    from patchpal.agent import create_agent

    # Set up GovCloud environment
    monkeypatch.setenv("AWS_BEDROCK_REGION", "us-gov-east-1")

    # Create agent with GovCloud Bedrock model
    govcloud_arn = "arn:aws-us-gov:bedrock:us-gov-east-1:123456789012:inference-profile/us-gov.anthropic.claude-sonnet-4-5-20250929-v1:0"
    agent = create_agent(model_id=govcloud_arn)

    # Mock usage data
    mock_usage = MagicMock()
    mock_usage.prompt_tokens = 1000
    mock_usage.completion_tokens = 100
    mock_usage.cache_creation_input_tokens = 0
    mock_usage.cache_read_input_tokens = 0

    # Mock litellm.get_model_info to return known pricing
    with patch("litellm.get_model_info") as mock_get_info:
        mock_get_info.return_value = {
            "input_cost_per_token": 3e-06,  # $3.00 per million tokens
            "output_cost_per_token": 1.5e-05,  # $15.00 per million tokens
        }

        # Calculate cost
        cost = agent._compute_cost_from_tokens(mock_usage)

        # Expected cost with GovCloud multiplier (1.2x):
        # Input: 1000 tokens * 3e-06 * 1.2 = 0.0036
        # Output: 100 tokens * 1.5e-05 * 1.2 = 0.0018
        # Total: 0.0054
        expected_cost = (1000 * 3e-06 * 1.2) + (100 * 1.5e-05 * 1.2)
        assert abs(cost - expected_cost) < 1e-9


def test_commercial_bedrock_no_pricing_adjustment(monkeypatch):
    """Test that commercial Bedrock does not get GovCloud pricing adjustment."""
    from patchpal.agent import create_agent

    # Clear any existing region settings
    monkeypatch.delenv("AWS_REGION_NAME", raising=False)

    # Set up commercial region
    monkeypatch.setenv("AWS_BEDROCK_REGION", "us-east-1")

    # Create agent with commercial Bedrock model
    agent = create_agent(model_id="bedrock/anthropic.claude-sonnet-4-5-v1:0")

    # Mock usage data
    mock_usage = MagicMock()
    mock_usage.prompt_tokens = 1000
    mock_usage.completion_tokens = 100
    mock_usage.cache_creation_input_tokens = 0
    mock_usage.cache_read_input_tokens = 0

    # Mock litellm.get_model_info to return known pricing
    with patch("litellm.get_model_info") as mock_get_info:
        mock_get_info.return_value = {
            "input_cost_per_token": 3e-06,  # $3.00 per million tokens
            "output_cost_per_token": 1.5e-05,  # $15.00 per million tokens
        }

        # Calculate cost
        cost = agent._compute_cost_from_tokens(mock_usage)

        # Expected cost WITHOUT GovCloud multiplier:
        # Input: 1000 tokens * 3e-06 = 0.003
        # Output: 100 tokens * 1.5e-05 = 0.0015
        # Total: 0.0045
        expected_cost = (1000 * 3e-06) + (100 * 1.5e-05)
        assert abs(cost - expected_cost) < 1e-9


def test_govcloud_pricing_with_cache_tokens(monkeypatch):
    """Test that GovCloud pricing adjustment applies to cache tokens correctly."""
    from patchpal.agent import create_agent

    # Set up GovCloud environment
    monkeypatch.setenv("AWS_BEDROCK_REGION", "us-gov-east-1")

    # Create agent with GovCloud Bedrock model
    agent = create_agent(model_id="bedrock/anthropic.claude-sonnet-4-5-v1:0")

    # Mock usage data with cache tokens
    mock_usage = MagicMock()
    mock_usage.prompt_tokens = 1000
    mock_usage.completion_tokens = 100
    mock_usage.cache_creation_input_tokens = 400  # Cache writes
    mock_usage.cache_read_input_tokens = 500  # Cache reads

    # Mock litellm.get_model_info to return known pricing
    with patch("litellm.get_model_info") as mock_get_info:
        mock_get_info.return_value = {
            "input_cost_per_token": 3e-06,  # $3.00 per million tokens (commercial)
            "output_cost_per_token": 1.5e-05,  # $15.00 per million tokens (commercial)
        }

        # Calculate cost
        cost = agent._compute_cost_from_tokens(mock_usage)

        # Expected cost with GovCloud multiplier (1.2x):
        # Regular input: (1000 - 400 - 500) = 100 tokens * 3e-06 * 1.2 = 0.00036
        # Cache writes: 400 tokens * 3e-06 * 1.2 * 1.25 = 0.0018
        # Cache reads: 500 tokens * 3e-06 * 1.2 * 0.1 = 0.00018
        # Output: 100 tokens * 1.5e-05 * 1.2 = 0.0018
        # Total: 0.00414
        base_input_cost = 3e-06 * 1.2
        expected_cost = (
            (100 * base_input_cost)  # Regular input
            + (400 * base_input_cost * 1.25)  # Cache writes
            + (500 * base_input_cost * 0.1)  # Cache reads
            + (100 * 1.5e-05 * 1.2)  # Output
        )
        assert abs(cost - expected_cost) < 1e-9


def test_llm_timeout_default_value(monkeypatch):
    """Test that LLM_TIMEOUT has the correct default value."""
    import sys

    # Clear any existing timeout override to test default
    monkeypatch.delenv("PATCHPAL_LLM_TIMEOUT", raising=False)

    # Remove module from cache to get fresh import
    # Clear agent modules from cache for fresh import
    for mod in list(sys.modules.keys()):
        if mod.startswith("patchpal.agent"):
            del sys.modules[mod]

    # Import without environment variable set
    from patchpal.agent.function_calling import LLM_TIMEOUT

    # Verify default is 300 seconds (5 minutes)
    assert LLM_TIMEOUT == 300


def test_llm_timeout_environment_override(monkeypatch):
    """Test that LLM_TIMEOUT can be overridden via environment variable."""
    import sys

    # Set custom timeout
    monkeypatch.setenv("PATCHPAL_LLM_TIMEOUT", "60")

    # Remove module from cache to force reload
    # Clear agent modules from cache for fresh import
    for mod in list(sys.modules.keys()):
        if mod.startswith("patchpal.agent"):
            del sys.modules[mod]

    # Import with environment variable set
    from patchpal.agent.function_calling import LLM_TIMEOUT

    # Verify timeout was overridden
    assert LLM_TIMEOUT == 60

    # Clean up
    del sys.modules["patchpal.agent"]


def test_llm_timeout_passed_to_completion(monkeypatch):
    """Test that timeout parameter is passed to litellm.completion."""
    import sys

    # Clear any existing timeout override to test default
    monkeypatch.delenv("PATCHPAL_LLM_TIMEOUT", raising=False)

    # Remove module from cache to get fresh import with default timeout
    # Clear agent modules from cache for fresh import
    for mod in list(sys.modules.keys()):
        if mod.startswith("patchpal.agent"):
            del sys.modules[mod]

    from patchpal.agent import create_agent

    # Disable permissions for this test
    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")

    # Track completion call arguments
    completion_kwargs = []

    def mock_completion(*args, **kwargs):
        completion_kwargs.append(kwargs)

        # Return simple response
        mock_response = MagicMock()
        mock_response.choices = [MagicMock()]
        mock_response.choices[0].message = MagicMock()
        mock_response.choices[0].message.content = "Test response"
        mock_response.choices[0].message.tool_calls = None
        mock_response.usage = MagicMock()
        mock_response.usage.prompt_tokens = 100
        mock_response.usage.completion_tokens = 20

        return mock_response

    with patch("patchpal.agent.function_calling.litellm.completion", side_effect=mock_completion):
        agent = create_agent()
        agent.run("test")

        # Verify timeout was passed to completion call
        assert len(completion_kwargs) > 0
        assert "timeout" in completion_kwargs[0]
        assert completion_kwargs[0]["timeout"] == 300  # Default value


def test_malformed_tool_arguments_dont_break_later_requests(monkeypatch, capsys):
    """A malformed tool call must not poison the history.

    Regression: qwen3.5:4b emitted read_file arguments with extra data after the JSON object.
    PatchPal reported "Invalid arguments", but kept the raw string in the history, and LiteLLM's
    Ollama adapter re-parses past tool call arguments on every request, so every later request
    raised "JSONDecodeError: Extra data".
    """
    from litellm.llms.ollama.chat.transformation import OllamaChatConfig
    from litellm.types.utils import ChatCompletionMessageToolCall, Function

    from patchpal.agent import create_agent
    from patchpal.agent.function_calling import TOOL_FUNCTIONS

    monkeypatch.setenv("PATCHPAL_REQUIRE_PERMISSION", "false")
    monkeypatch.setenv("PATCHPAL_STREAM_OUTPUT", "false")
    bad_args = '{"path": "/repo/CONTRIBUTING.md"}{"path": "x"}'
    executed = []
    sent_messages = []

    def mock_completion(*args, **kwargs):
        # Convert messages as LiteLLM does for Ollama; raises on malformed history.
        # LiteLLM serializes tool call objects to dicts before this step.
        serialized = [
            {
                "role": m["role"],
                "content": m.get("content") or "",
                **(
                    {"tool_calls": [tc.model_dump() for tc in m["tool_calls"]]}
                    if m.get("tool_calls")
                    else {}
                ),
            }
            for m in kwargs["messages"]
        ]
        OllamaChatConfig().transform_request(
            model="qwen3.5:4b",
            messages=serialized,
            optional_params={},
            litellm_params={},
            headers={},
        )
        sent_messages.append(kwargs["messages"])
        response = MagicMock()
        response.choices = [MagicMock()]
        if len(sent_messages) == 1:
            response.choices[0].message.content = ""
            response.choices[0].message.tool_calls = [
                ChatCompletionMessageToolCall(
                    id="call_1",
                    type="function",
                    function=Function(name="read_file", arguments=bad_args),
                )
            ]
        else:
            response.choices[0].message.content = "Done."
            response.choices[0].message.tool_calls = None
        return response

    original = TOOL_FUNCTIONS["read_file"]
    TOOL_FUNCTIONS["read_file"] = lambda path: executed.append(path) or "contents"
    try:
        with patch(
            "patchpal.agent.function_calling.litellm.completion", side_effect=mock_completion
        ):
            agent = create_agent(model_id="ollama_chat/qwen3.5:4b")
            result = agent.run("Read CONTRIBUTING.md")
    finally:
        TOOL_FUNCTIONS["read_file"] = original

    assert result == "Done."  # Second request succeeded instead of raising
    assert executed == []  # Malformed call still isn't executed
    tool_msg = next(m for m in agent.messages if m.get("role") == "tool")
    # The error says how to fix the call (one file per read_file call)
    assert tool_msg["content"].startswith("Error: Invalid JSON arguments for read_file.")
    assert "reads one file per call" in tool_msg["content"]
    # The raw arguments are shown so malformed calls can be diagnosed
    assert bad_args in capsys.readouterr().out
    # History keeps the first valid object, so it records what was attempted
    assistant = next(m for m in agent.messages if m.get("tool_calls"))
    assert json.loads(assistant["tool_calls"][0].function.arguments) == {
        "path": "/repo/CONTRIBUTING.md"
    }


def test_invalid_arguments_message_explains_fix():
    from patchpal.agent.function_calling import _invalid_arguments_message

    for tool in ("read_file", "read_lines"):
        msg = _invalid_arguments_message(tool)
        assert msg.startswith(f"Error: Invalid JSON arguments for {tool}.")
        assert f"make a separate {tool} call for each" in msg
    msg = _invalid_arguments_message("edit_file")
    assert msg.startswith("Error: Invalid JSON arguments for edit_file.")
    assert "single JSON object" in msg
    assert "read" not in msg.split(".", 1)[1]  # No file-reading advice for other tools
