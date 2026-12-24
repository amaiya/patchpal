"""Tests for patchpal.cli module."""

import os

# Stop litellm from loading a local .env on import (must be set before importing patchpal modules)
os.environ["LITELLM_MODE"] = "PRODUCTION"

import sys
from unittest.mock import ANY, MagicMock, patch


def test_main_uses_default_model(monkeypatch):
    """Test that main() uses the default model when no args provided."""
    # Import before clearing env vars: importing litellm loads .env, which could set PATCHPAL_MODEL again
    from patchpal.cli.interactive import main
    from patchpal.config import DEFAULT_MODEL

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("PATCHPAL_LITELLM_KWARGS", raising=False)
    monkeypatch.delenv("PATCHPAL_MODEL", raising=False)
    monkeypatch.setattr(sys, "argv", ["patchpal"])

    with (
        patch("patchpal.cli.interactive.create_agent") as mock_create,
        patch("patchpal.cli.interactive.pt_prompt", side_effect=["exit"]),
    ):
        mock_agent = MagicMock()
        mock_create.return_value = mock_agent

        main()

        # Verify create_agent was called with default model (custom_tools can be anything)
        mock_create.assert_called_once_with(
            model_id=DEFAULT_MODEL,
            custom_tools=ANY,
            enabled_tools=None,
            litellm_kwargs=None,
        )


def test_main_uses_cli_model_arg(monkeypatch):
    """Test that main() uses model from CLI argument."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.delenv("PATCHPAL_LITELLM_KWARGS", raising=False)
    monkeypatch.setattr(sys, "argv", ["patchpal", "--model", "openai/gpt-4o"])

    with (
        patch("patchpal.cli.interactive.create_agent") as mock_create,
        patch("patchpal.cli.interactive.pt_prompt", side_effect=["exit"]),
    ):
        mock_agent = MagicMock()
        mock_create.return_value = mock_agent

        from patchpal.cli.interactive import main

        main()

        # Verify create_agent was called with CLI model (custom_tools can be anything)
        mock_create.assert_called_once_with(
            model_id="openai/gpt-4o",
            custom_tools=ANY,
            enabled_tools=None,
            litellm_kwargs=None,
        )


def test_main_uses_env_var_model(monkeypatch):
    """Test that main() uses model from environment variable."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("PATCHPAL_MODEL", "ollama_chat/llama3.1")
    monkeypatch.delenv("PATCHPAL_LITELLM_KWARGS", raising=False)
    monkeypatch.setattr(sys, "argv", ["patchpal"])

    with (
        patch("patchpal.cli.interactive.create_agent") as mock_create,
        patch("patchpal.cli.interactive.pt_prompt", side_effect=["exit"]),
    ):
        mock_agent = MagicMock()
        mock_create.return_value = mock_agent

        from patchpal.cli.interactive import main

        main()

        # Verify create_agent was called with env var model (custom_tools can be anything)
        mock_create.assert_called_once_with(
            model_id="ollama_chat/llama3.1",
            custom_tools=ANY,
            enabled_tools=None,
            litellm_kwargs=None,
        )


def test_main_cli_arg_overrides_env_var(monkeypatch):
    """Test that CLI argument takes precedence over environment variable."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("PATCHPAL_MODEL", "ollama_chat/llama3.1")
    monkeypatch.delenv("PATCHPAL_LITELLM_KWARGS", raising=False)
    monkeypatch.setattr(sys, "argv", ["patchpal", "--model", "openai/gpt-4o"])

    with (
        patch("patchpal.cli.interactive.create_agent") as mock_create,
        patch("patchpal.cli.interactive.pt_prompt", side_effect=["exit"]),
    ):
        mock_agent = MagicMock()
        mock_create.return_value = mock_agent

        from patchpal.cli.interactive import main

        main()

        # Verify CLI arg takes precedence (custom_tools can be anything)
        mock_create.assert_called_once_with(
            model_id="openai/gpt-4o",
            custom_tools=ANY,
            enabled_tools=None,
            litellm_kwargs=None,
        )


def test_main_handles_quit_command(monkeypatch, capsys):
    """Test that main() exits on 'quit' command."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(sys, "argv", ["patchpal"])

    with (
        patch("patchpal.cli.interactive.create_agent") as mock_create,
        patch("patchpal.cli.interactive.pt_prompt", side_effect=["quit"]),
    ):
        mock_agent = MagicMock()
        mock_create.return_value = mock_agent

        from patchpal.cli.interactive import main

        main()

        captured = capsys.readouterr()
        assert "Goodbye" in captured.out


def test_main_handles_exit_command(monkeypatch, capsys):
    """Test that main() exits on 'exit' command."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(sys, "argv", ["patchpal"])

    with (
        patch("patchpal.cli.interactive.create_agent") as mock_create,
        patch("patchpal.cli.interactive.pt_prompt", side_effect=["exit"]),
    ):
        mock_agent = MagicMock()
        mock_create.return_value = mock_agent

        from patchpal.cli.interactive import main

        main()

        captured = capsys.readouterr()
        assert "Goodbye" in captured.out


def test_main_handles_keyboard_interrupt(monkeypatch, capsys):
    """Test that main() handles KeyboardInterrupt during input by showing message and continuing."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(sys, "argv", ["patchpal"])

    with (
        patch("patchpal.cli.interactive.create_agent") as mock_create,
        patch("patchpal.cli.interactive.pt_prompt", side_effect=[KeyboardInterrupt, "exit"]),
    ):
        mock_agent = MagicMock()
        mock_create.return_value = mock_agent

        from patchpal.cli.interactive import main

        main()

        captured = capsys.readouterr()
        # Should show message about using 'exit' instead of exiting immediately
        assert "Use 'exit' to quit" in captured.out
        assert "Ctrl-C is reserved for interrupting the agent" in captured.out
        # Eventually exits with "exit" command
        assert "Goodbye" in captured.out


def test_main_handles_keyboard_interrupt_during_agent_run(monkeypatch, capsys):
    """Test that main() handles KeyboardInterrupt during agent execution without exiting."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(sys, "argv", ["patchpal"])

    with (
        patch("patchpal.cli.interactive.create_agent") as mock_create,
        patch("patchpal.cli.interactive.pt_prompt", side_effect=["test query", "exit"]),
    ):
        mock_agent = MagicMock()
        # Agent raises KeyboardInterrupt during execution
        mock_agent.run.side_effect = KeyboardInterrupt
        mock_create.return_value = mock_agent

        from patchpal.cli.interactive import main

        main()

        captured = capsys.readouterr()
        # Should show "interrupted" message and continue, not exit immediately
        assert "Agent interrupted" in captured.out
        assert "Goodbye" in captured.out  # Eventually exits with "exit" command


def test_main_handles_agent_error(monkeypatch, capsys):
    """Test that main() handles agent errors gracefully."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(sys, "argv", ["patchpal"])

    with (
        patch("patchpal.cli.interactive.create_agent") as mock_create,
        patch("patchpal.cli.interactive.pt_prompt", side_effect=["test query", "exit"]),
    ):
        mock_agent = MagicMock()
        mock_agent.run.side_effect = Exception("Test error")
        mock_create.return_value = mock_agent

        from patchpal.cli.interactive import main

        main()

        captured = capsys.readouterr()
        assert "Error:" in captured.out
        assert "Test error" in captured.out


def test_main_runs_agent_with_user_input(monkeypatch):
    """Test that main() runs agent with user input."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(sys, "argv", ["patchpal"])

    with (
        patch("patchpal.cli.interactive.create_agent") as mock_create,
        patch("patchpal.cli.interactive.pt_prompt", side_effect=["What files are here?", "exit"]),
    ):
        mock_agent = MagicMock()
        mock_agent.run.return_value = "Here are the files..."
        mock_create.return_value = mock_agent

        from patchpal.cli.interactive import main

        main()

        # Verify agent.run was called with user input and max_iterations
        mock_agent.run.assert_called_once_with("What files are here?", max_iterations=100)


def test_main_preserves_line_breaks_in_prompt(monkeypatch):
    """Multi-line input keeps its line breaks for the agent but is flattened in history."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(sys, "argv", ["patchpal"])

    with (
        patch("patchpal.cli.interactive.create_agent") as mock_create,
        patch("patchpal.cli.interactive.pt_prompt", side_effect=["line one\r\nline two", "exit"]),
        patch("patchpal.cli.interactive._save_to_history_file") as mock_save,
    ):
        mock_agent = MagicMock()
        mock_agent.run.return_value = "ok"
        mock_create.return_value = mock_agent

        from patchpal.cli.interactive import main

        main()

        mock_agent.run.assert_called_once_with("line one\nline two", max_iterations=100)
        assert mock_save.call_args_list[0].args[0] == "line one line two"


def test_prompt_bindings_insert_line_breaks():
    """Backslash+Enter and Esc+Enter insert line breaks; plain Enter submits."""
    from prompt_toolkit import PromptSession
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    from patchpal.cli.interactive import _create_prompt_bindings

    cases = [
        ("plain\r", "plain"),
        ("line one\\\rline two\r", "line one\nline two"),  # backslash removed
        ("a\\\rb\\\rc\r", "a\nb\nc"),  # repeated
        ("line one\x1b\rline two\r", "line one\nline two"),  # Esc+Enter (Shift+Enter mapping)
        ("ends with \\ \r", "ends with \\ "),  # backslash not right before cursor: submits
    ]
    for keys, expected in cases:
        with create_pipe_input() as pipe_input:
            pipe_input.send_text(keys)
            session = PromptSession(input=pipe_input, output=DummyOutput())
            result = session.prompt("You: ", key_bindings=_create_prompt_bindings())
        assert result == expected, (keys, result)


def test_main_skips_empty_input(monkeypatch):
    """Test that main() skips empty input."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(sys, "argv", ["patchpal"])

    with (
        patch("patchpal.cli.interactive.create_agent") as mock_create,
        patch("patchpal.cli.interactive.pt_prompt", side_effect=["", "   ", "exit"]),
    ):
        mock_agent = MagicMock()
        mock_create.return_value = mock_agent

        from patchpal.cli.interactive import main

        main()

        # Verify agent.run was never called (empty inputs were skipped)
        mock_agent.run.assert_not_called()


def test_main_respects_max_iterations_env_var(monkeypatch):
    """Test that main() respects PATCHPAL_MAX_ITERATIONS environment variable."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("PATCHPAL_MAX_ITERATIONS", "150")
    monkeypatch.setattr(sys, "argv", ["patchpal"])

    with (
        patch("patchpal.cli.interactive.create_agent") as mock_create,
        patch("patchpal.cli.interactive.pt_prompt", side_effect=["Test task", "exit"]),
    ):
        mock_agent = MagicMock()
        mock_agent.run.return_value = "Done"
        mock_create.return_value = mock_agent

        from patchpal.cli.interactive import main

        main()

        # Verify agent.run was called with custom max_iterations from env var
        mock_agent.run.assert_called_once_with("Test task", max_iterations=150)


def test_main_displays_model_name(monkeypatch, capsys):
    """Test that main() displays which model is being used."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(sys, "argv", ["patchpal", "--model", "openai/gpt-4o"])

    with (
        patch("patchpal.cli.interactive.create_agent") as mock_create,
        patch("patchpal.cli.interactive.pt_prompt", side_effect=["exit"]),
    ):
        mock_agent = MagicMock()
        mock_create.return_value = mock_agent

        from patchpal.cli.interactive import main

        main()

        captured = capsys.readouterr()
        assert "Using model: openai/gpt-4o" in captured.out


def test_clear_reloads_project_memory(monkeypatch, tmp_path, capsys):
    """/clear drops the conversation but reloads MEMORY.md (only loaded at session start)."""
    from patchpal.agent import create_agent

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(sys, "argv", ["patchpal"])

    memory_path = tmp_path / "MEMORY.md"
    memory_path.write_text("# Project Memory\n\n---\n\nOriginal note.\n", encoding="utf-8")
    monkeypatch.setattr("patchpal.tools.common.MEMORY_FILE", memory_path)

    agent = create_agent()
    agent.messages += [
        {"role": "user", "content": "hello"},
        {"role": "assistant", "content": "hi"},
    ]
    agent.last_prompt_tokens = 1234

    # Edit memory mid-session - /clear should pick up the new content
    memory_path.write_text("# Project Memory\n\n---\n\nUpdated note.\n", encoding="utf-8")

    with (
        patch("patchpal.cli.interactive.create_agent", return_value=agent),
        patch("patchpal.cli.interactive.pt_prompt", side_effect=["/clear", "y", "exit"]),
    ):
        from patchpal.cli.interactive import main

        main()

    assert len(agent.messages) == 1
    memory_msg = agent.messages[0]
    assert memory_msg.get("metadata", {}).get("is_memory") is True
    assert "Updated note." in memory_msg["content"]
    assert "Original note." not in memory_msg["content"]
    assert agent.last_prompt_tokens is None
    assert agent._last_compaction_message_count == 0
    assert "Project memory (MEMORY.md) was reloaded" in capsys.readouterr().out
