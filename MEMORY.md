# Project Memory

This file persists across PatchPal sessions. Use it to store:

- **Project context**: What this project is and what it does
- **Important decisions**: Technical choices and why they were made
- **Key facts**: Deployment info, database details, API endpoints
- **Known issues**: Bugs to fix, technical debt, TODOs
- **Team conventions**: Code style preferences, workflow guidelines

The agent reads this file at session start to understand your project context.
---

## Project Overview
- **PatchPal**: a Python-native AI coding/automation agent harness for regulated environments. It works with local and small-context models, and it has a terminal UI (`patchpal`) and a Python SDK (`agent.run("task")`).
- Repo: github.com/amaiya/patchpal · Docs: amaiya.github.io/patchpal (MkDocs Material, `docs/`, `mkdocs.yml`)
- License Apache-2.0, Python >=3.10. Version is set in `patchpal/__init__.py` `__version__`; pyproject reads it dynamically.
- LLM access goes through **LiteLLM**, so any LiteLLM model id works (e.g., `anthropic/...`, `openai/...`, `hosted_vllm/...`, `ollama_chat/...`, `bedrock/...` including GovCloud ARNs).
- Default model: `DEFAULT_MODEL = "anthropic/claude-opus-5-5"` in `patchpal/config.py`. This is the only place it's defined; override with `--model` or `PATCHPAL_MODEL`.

## Entry Points (pyproject `[project.scripts]`)
- `patchpal` → `patchpal.cli.interactive:main`
- `patchpal-autopilot` → `patchpal.cli.autopilot:main` (Ralph Wiggum loops, see `examples/ralph/`)
- `patchpal-mcp` → `patchpal.cli.mcp:main`
- `patchpal-sandbox` → `patchpal.cli.sandbox:main` (Podman/Docker container isolation, deny-by-default egress; image `ghcr.io/amaiya/patchpal-sandbox`, `docker/Dockerfile-sandbox`)

## Architecture
- `patchpal/agent/`
  - `function_calling.py`: `PatchPalAgent` + `create_agent()`. The main agent (native tool calling, compaction, pruning, memory loading). Largest file.
  - `tiny.py`: `TinyAgent(PatchPalAgent)` for small context windows (5 core tools + optional web, compact prompt, handoff compaction, selective reading). Chosen automatically when context ≤ `PATCHPAL_SMALL_CONTEXT_THRESHOLD` (65536); `PATCHPAL_TINY_MODE` forces it on or off. The CLI converts with `TinyAgent.from_agent()`.
  - `react.py`: `ReActAgent`, text-based tool calls for models without function calling (`PATCHPAL_REACT_MODE=true`).
  - `bedrock_profile_utils.py`: Bedrock ARN/inference-profile capability detection.
- `patchpal/prompts/`: `system_prompt.md`, `tiny_prompt.md`, `react_prompt.md`.
- `patchpal/config.py`: **single source of truth for all `PATCHPAL_*` env vars**. A `Config` class with properties that read env vars dynamically (so tests can use `monkeypatch` without reloading), plus a singleton `config`. New settings go here.
- `patchpal/context.py`: `TokenEstimator`, `ContextManager`. Context limits come from LiteLLM (no hard-coded table) unless `PATCHPAL_CONTEXT_LIMIT` is set. Handles pruning and auto-compaction (80% threshold).
- `patchpal/permissions.py`: `PermissionManager`, the human-in-the-loop approvals (session and persistent grants) and the auto-approved harmless shell commands list.
- `patchpal/skills.py`: skill discovery from `~/.patchpal/skills/` and `<repo>/.patchpal/skills/`.
- `patchpal/tools/`: tool implementations. `__init__.py` re-exports them for backward compatibility (`from patchpal.tools import read_file`).
  - `definitions.py`: LLM tool schemas (`get_tools()`). `tool_schema.py`: schema generation for custom tools.
  - `common.py`: REPO_ROOT, PATCHPAL_DIR, path guards (sensitive files, restrict-to-repo, protected startup files), `OperationLimiter`, `OutputFilter`, memory file helpers.
  - `shell_tools.py`: `run_shell`, which parses chains/pipes/`sh -c`/heredocs/redirects so that every subcommand gets approval.
  - `audit.py`: tamper-evident hash-chained audit log (`verify_audit_log()`, `SESSION_END` markers, rotation).
  - `web_tools.py`: `web_search` (ddgs) and `web_fetch`. URL tracker blocks dynamically constructed URLs unless `PATCHPAL_ALLOW_DYNAMIC_URLS`. Also domain allow/block lists, homograph checks, rate limiting.
  - `browser_tools.py`: optional Playwright tools (14). They import lazily; the `PLAYWRIGHT_AVAILABLE` flag is set when Playwright is installed.
  - `mcp.py`: MCP client. Config at `~/.patchpal/mcp-config.json`, with project `.patchpal/mcp-config.json` overriding by server name.
  - Others: file_reading/file_writing, grep_tool, find_tool, repo_map (tree-sitter, respects .gitignore), code_analysis, todo_tools, image_handler, user_interaction (ask_user, skills).
- `patchpal/cli/`: interactive (prompt_toolkit + rich), streaming, autopilot, mcp, sandbox.

## Per-user / Per-repo Data
- `~/.patchpal/repos/<repo-name>/`: MEMORY.md, audit log, backups, and permission grants for each repo.
- Memory lookup: repo-root `MEMORY.md` first, then `~/.patchpal/repos/<repo>/MEMORY.md`. If that has no content, it falls back to `AGENTS.md` and then `CLAUDE.md` in the repo root. The template file is only created the first time the agent writes to it.
- Custom tools: `~/.patchpal/tools/` or `<repo>/.patchpal/tools/` (Python files that get imported). Custom tools, skills, and `mcp-config.json` are **startup files**: the file tools refuse to write them, and `~/.patchpal` is read-only in the sandbox, to stop the agent from persisting code.

## Security Model (core design concern, so be careful when changing it)
- Defaults: permission prompts on (`PATCHPAL_REQUIRE_PERMISSION`), audit log on, sensitive files (.env, credentials) blocked, sudo blocked, dynamic URLs blocked, Unicode domains blocked.
- Past fixes (see CHANGELOG 1.0.2–1.0.4) closed `run_shell` approval bypasses: chained commands, redirects, `awk system()`, `find -exec/-delete`, `VAR=x cmd`, `time cmd`, credential reads like `cat .env`. When you add an auto-approved command, check redirects and chaining too.
- The agent must not be able to modify the audit log, startup files, or read-only sandbox mounts.
- `scripts/build_alt_defaults_wheel.sh` builds a wheel with stricter defaults (`ENABLE_WEB=false`, `RESTRICT_TO_REPO=true`).

## Provider Gotchas
- Bedrock/Anthropic reject requests if tool_use/tool_result blocks don't match. Pruning, summarizing, and Ctrl-C interrupts must keep every tool call paired with a result (fixed several times in 1.0.3 and 1.0.4).
- Reasoning models (gpt-oss, Qwen3, deepseek): reasoning_content/reasoning/reasoning_text is captured and passed back (`PATCHPAL_CAPTURE_REASONING`), including when streaming.
- `openai/`-prefixed OpenAI-compatible servers: images are injected as a user message.
- Ollama: needs `OLLAMA_CONTEXT_LENGTH` set to the same value as `PATCHPAL_CONTEXT_LIMIT`.
- vLLM needs `--tool-call-parser` and `--enable-auto-tool-choice`.
- Never `str()` message content: tool and user messages can be lists with base64 image blocks (multi-MB, e.g. `read_file(include_images=True)` on a document). Use `_content_to_text()` (function_calling.py) for text and `estimate_message_tokens()` for sizes. This bug was found in pruning, the TinyAgent handoff file, and the CLI message view.

## Dev Workflow & Conventions
- Setup: `pip install -e ".[dev]"` (extras: `mcp`, `browser`, `docs`), or `bash scripts/setup-dev.sh`; then `pre-commit install`.
- Lint/format: **ruff==0.14.13** (pinned; CI uses the same version). Line length 100, rules E,F,I,N,W, E501 ignored. Run `ruff format patchpal tests && ruff check --fix patchpal tests`.
- Tests: `pytest` (testpaths=tests). By default it runs with `-m "not container"`; use `pytest -m container` for real Podman sandbox tests (slow).
- CI (`.github/workflows/ci.yml`): lint, then tests on ubuntu and windows with Python 3.10 (macOS disabled for now), then build and `twine check`. Code must work on Windows too.
- Release (`release.yml`): publishing a GitHub release pushes to PyPI via trusted publishing and then triggers `build-sandbox-image.yaml`. `workflow_dispatch` publishes to Test PyPI.
- Docs deployed by `docs.yml`. `site/`, `build/`, and `dist/` are generated output; don't edit them.
- Commit messages: imperative mood ("Fix ...", "Add ..."). `[no ci]` prefix for doc/CHANGELOG-only commits.
- **CHANGELOG.md**: update it for user-visible changes, with the newest release at the top and `new:` / `changed:` / `fixed:` sections. Entries are written in plain user-facing language ("Fixed X doing Y"). When starting a new CHANGELOG section after a release has been tagged (check `git tag`), bump `__version__` in `patchpal/__init__.py` to match.
- When adding a tool, update `tools/definitions.py` (schema), `tools/__init__.py` (re-export), the agent tool-dispatch, and the docs (`docs/features/tools.md`). Also decide whether TinyAgent or minimal mode should include it.
