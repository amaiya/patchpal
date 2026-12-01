---
title: "Python AI Coding Agent for Local and Cloud LLMs"
description: "PatchPal is a Python-native AI coding and automation agent for local and cloud LLMs, with a terminal UI, headless Python SDK, sandbox mode, and custom tools."
---

# PatchPal — A Python-Native AI Coding and Automation Agent

<img src="https://raw.githubusercontent.com/amaiya/patchpal/refs/heads/main/assets/patchpal_screenshot.png" alt="PatchPal Screenshot" width="800"/>

> Batteries-included by default, lightweight when you need it. Runs on local and small-context models, sandboxed on Linux, macOS, and Windows. Use it from the terminal or as a Python SDK.

[**PatchPal**](https://github.com/amaiya/patchpal) is a Python-native AI coding agent harness that helps you build software, debug issues, and automate tasks. You can use it interactively through the [terminal UI](usage/interactive.md) (`patchpal`) or headless through the [Python SDK](usage/python-api.md) (`agent.run("task")`). It supports agent skills, tool use, and generating and running Python code, enabling interactive workflows for tasks such as data analysis, visualization, web scraping, API interactions, and research with synthesized findings. It was originally designed for working with private data (e.g., via local models or AWS GovCloud Bedrock) and on resource-constrained machines.

**Batteries-included, or lightweight when you need it.** Out of the box, PatchPal includes [built-in tools](features/tools.md) for file editing, shell commands, code analysis, web search, browser automation, and task planning. It also supports skills, MCP, project memory, and autopilot, and installs as a single Python package. For local or small-context models, [TinyAgent](context-management.md#small-context-windows-tinyagent) automatically slims down to five core tools plus optional web tools, with a compact system prompt, handoff compaction, and selective file reading. On larger windows, `PATCHPAL_MINIMAL_TOOLS=true` gives a similar reduced toolset.

**Key Features**

- [Local Models](models/local-models.md) with [small-context-window support](context-management.md#small-context-windows-tinyagent) (TinyAgent) and [ReAct mode](models/local-models.md#react-mode-for-models-without-function-calling)
- [Sandbox Mode](usage/sandbox.md) for secure container isolation with network restrictions on Linux, macOS, and Windows
- [Python SDK](usage/python-api.md) for flexibility and extensibility
- [Built-in](features/tools.md) and [Custom Tools](features/custom-tools.md)
- [Terminal Interface](usage/interactive.md) for interactive development
- [Browser Automation](features/tools.md#browser-automation-14-tools-optional) for interactive web tasks, form filling, and JavaScript-heavy sites
- [Skills System](features/skills.md) and [MCP Integration](features/mcp.md)
- [Autopilot Mode](usage/autopilot.md) using [Ralph Wiggum loops](https://github.com/amaiya/patchpal/tree/main/examples/ralph/)
- [Project Memory](features/memory.md) automatically loads project context from `MEMORY.md` (repository root or `~/.patchpal/repos/<repo-name>/MEMORY.md`) at startup

PatchPal prioritizes customizability: custom tools, custom skills, a flexible Python API, and support for any tool-calling LLM.

## Quick Start

```bash
$ pip install patchpal         # install
$ patchpal --model <model_id>  # start
```

> Model support: Any [LiteLLM-supported model](https://models.litellm.ai/) can be used.
> Platform support: Linux, macOS, and Windows are all supported

## Beyond Coding: General Problem-Solving

While originally designed for software development, PatchPal is also a general-purpose assistant. With web search, file operations, shell commands, and custom tools/skills, it can help with research, data analysis, document processing, log file analyses, etc.

<img src="https://raw.githubusercontent.com/amaiya/patchpal/refs/heads/main/assets/patchpal_assistant.png" alt="PatchPal as General Assistant" width="650"/>


## FAQ

> There are so many coding agent harnesses. Why build yet another one?

1. Most agent harnesses are [built in TypeScript](https://news.ycombinator.com/item?id=44212560). We wanted [something in Python](https://amaiya.github.io/patchpal/usage/python-api/) that we could easily extend for our custom workflows.
2. PatchPal includes a [unique guardrails system](https://amaiya.github.io/patchpal/safety/) that is better suited to privacy-conscious use cases involving sensitive data.
3. We needed an agent harness that seamlessly works with [both local and cloud models](https://amaiya.github.io/patchpal/models/overview/#supported-models), including AWS GovCloud Bedrock models.

> On Windows Subsystem for Linux (WSL), why is it stalling intermittently at "Thinking..."?

This is a [known issue](https://github.com/microsoft/WSL/issues/6264#issuecomment-762154193) with WSL2.

Try examining and then lowering the `mtu`:

```bash
$ cat /sys/class/net/eth1/mtu
1427

$ sudo ip link set eth1 mtu 1400
```
