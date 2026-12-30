# Changes

Most recent releases are shown at the top. Each release shows:

- **New**: New classes, methods, functions, etc
- **Changed**: Additional parameters, changes to inputs or outputs, etc
- **Fixed**: Bug fixes that don't change documented behaviour

## 1.3.0 (TBD)

### new:
- Prompt cache warming for models with prompt caching (Anthropic Claude, including via AWS Bedrock). Just before the cache expires, PatchPal re-sends the last request with a 1-token output limit. That keeps the cached prompt alive, so your next turn reads it cheaply instead of paying full price to write it again. It's on by default (`PATCHPAL_CACHE_WARMING=idle`), and it only fires when the expected savings are above `PATCHPAL_CACHE_WARMING_MIN_SAVINGS` (default $0.05), so short conversations never warm. Use `PATCHPAL_CACHE_WARMING=streaming` to warm only during active turns, or `off` to turn it off. Set `PATCHPAL_DEBUG_CACHE=true` to see what it's doing.
- `PATCHPAL_CACHE_TTL=1h` asks for Anthropic's 1-hour prompt cache instead of the default 5 minutes. This only works with the Anthropic API directly. Bedrock ignores it, and PatchPal prints a warning.

### changed:
- When `web_fetch` gets a 403 Forbidden, the error now includes the response's `server` and `cf-mitigated` headers when the site sends them, so you can tell if a Cloudflare bot check blocked the request.

### fixed:
- N/A

## 1.2.3 (2026-12-29)

### new:
- N/A

### changed:
- `find` patterns now match letter case exactly on every platform. On Windows, `*.PY` no longer matches `foo.py`, and `Src/*.py` no longer matches files in `src/`.
- `find` now refuses absolute patterns (`/etc/*`, `//server/share/*`, or on Windows any pattern with a drive letter like `C:/Users/*`) with an error that says to use the `path` argument instead. Before, on Windows, a drive letter in the pattern could make `find` list files outside the search folder. A leading `/` was ignored, so `/etc/passwd` searched `<repo>/etc/passwd`.

### fixed:
- `find` and `get_repo_map` no longer return nothing (or only top-level files) when the project is inside a hidden folder, such as `~/.config/project` (#90, thanks @churrosano-bit).
- `find` patterns are now matched from the search folder, so `sub/*` no longer matches `other/sub/file.py`. `**` now matches zero or more folders anywhere in a pattern, so `**/*.py` includes top-level files and `src/**/test_*.py` includes `src/test_root.py`, including when `max_depth` is set. A trailing `**` (`src/**`) now returns the files below it on every Python version (#90, thanks @churrosano-bit).
- `find` no longer returns files outside the search folder for patterns containing `..` (e.g. `../*`) (#90, thanks @churrosano-bit).
- `find` without `max_depth` is faster: it only walks the folders the pattern can reach (#90, thanks @churrosano-bit).
- `find` without `max_depth` no longer fills its results with files from inside `.git` (on PatchPal's own repo, `find("**/*")` returned 93 `.git` files out of its 100 results). `.git` is now only searched when a pattern names it, like `.git/config` or `.git/**`, or with `path=".git"`. Other hidden folders such as `.github` are still searched.

## 1.2.2 (2026-12-29)

### new:
- N/A

### changed:
- `agent.run()` takes an optional `audit_prompt=`: what to record as the prompt in the audit log instead of the message (the CLI uses it to log `/skill args` rather than the expanded skill).

### fixed:
- The audit log now records prompts and responses (`USER_PROMPT`, `AGENT_RESPONSE`) when PatchPal is used from Python, not only from the CLI: `agent.run()` logs them itself. A run that fails is logged as an error response. In autopilot, the prompt is now logged on every iteration, since the agent is given it each time.
- The browser tools no longer send a fixed, made-up user agent (Chrome 120 on a Mac) whatever the real browser was. A user agent that doesn't match the browser's other details (its platform, its features) is a common sign of a bot. With a window, Chromium now sends its own user agent, which is accurate. Headless, it sends what the same browser sends with a window, with this OS and the real version, instead of Chromium's headless one ("HeadlessChrome/..."), which sites also treat as a bot. Sites you're signed in to through the browser tools may ask you to confirm it's you once, because the browser now identifies itself differently.

## 1.2.1 (2026-12-28)

### new:
- N/A

### changed:
- N/A

### fixed:
- `patchpal-sandbox --restrict-network` now restricts IPv6 traffic too. Before, the firewall only had IPv4 rules, so in a container with IPv6 connectivity the agent could reach any host over IPv6, bypassing the allowlist. IPv6 now gets the same policy (allowed hosts only, then drop everything else). If the container has IPv6 but `ip6tables` can't be used, the sandbox refuses to start instead of leaving IPv6 open.
- `--restrict-network` no longer fails to start when an allowed host resolves to IPv6 first. The firewall passed the IPv6 address to `iptables`, which only accepts IPv4 ("host/network not found"); this happened on GitHub's runners. IPv4 and IPv6 addresses are now resolved and allowed separately.

## 1.2.0 (2026-12-28)

### new:
- New `PATCHPAL_BROWSER_HEADLESS` setting. Set it to `true` to run the browser tools' Chromium without a window, on servers, in containers and anywhere else without a display. Before, the browser always opened a visible window, so the browser tools couldn't start where there was no display. The default is still a visible window. `patchpal-sandbox` sets it to `true` inside its containers, so the browser tools work there if the image has Playwright installed (`--image`).
- `agent.run()` can now return structured output. Pass a Pydantic model (or any type Pydantic can validate) as `output_type`, e.g. `agent.run("Fix the tests", output_type=TestReport)`, and you get back a validated `TestReport` instead of a string. The agent can still use tools as usual. If its final answer doesn't match the schema, the validation error is sent back to the model so it can try again (2 retries by default, set with `max_output_retries`). After the last retry, `OutputValidationError` is raised. This works with `create_agent()`, `create_tiny_agent()` and `create_react_agent()`. See the Python SDK docs.

### changed:
- The default model is now `anthropic/claude-opus-5-5` (was `anthropic/claude-sonnet-5-5`). To keep using Sonnet, pass `--model anthropic/claude-sonnet-5-5` or set `PATCHPAL_MODEL`.
- `browser_screenshot` now captures only the visible browser window by default (it used to capture the whole page). Full-page screenshots of long pages were scaled down so much that the text couldn't be read. To see more of a page, the agent can scroll and take another screenshot. Pass `full_page=True` to capture the whole page as before.
- PatchPal starts about 0.7 seconds faster. The PDF library pypdf is now loaded the first time a PDF is read, instead of every time PatchPal starts.

### fixed:
- Fixed a short pause (up to 0.15 seconds) after every streamed response. The "Generating..." spinner had to finish its current frame before it could stop.
- When reading a long PDF, PPTX or DOCX cut the text off, the agent was told to continue with `read_lines`, which can't read these files. It's now told to read the next pages or slides with `pages=`, or, for DOCX, to save the text to a file first.
- Reading a PPTX file now includes text in tables, text inside grouped shapes and chart titles. Before, only text in top-level text boxes and placeholders was returned.
- Reading a very large image, such as a full-page `browser_screenshot` of a long web page, no longer breaks the session. Before, the image was sent at full size, Anthropic/Bedrock rejected it ("image dimensions exceed max allowed size: 8000 pixels"), and every later request failed with the same error. Images larger than 1568 px on their longest side are now scaled down before they're sent.
- Fixed LiteLLM warnings about failing to download the model cost map being printed over the interactive prompt (e.g. when GitHub isn't reachable). These warnings are now hidden. They're harmless, because LiteLLM falls back to its bundled cost map.

## 1.1.0 (2026-12-24)

### new:
- New `on_usage` option for `create_agent()`, `create_tiny_agent()` and `create_react_agent()`. You pass a function, and it's called once per LLM call (including compaction) with that call's tokens, cache reads and writes, and cost. You can use it to log or monitor usage while a run is in progress, to see what compaction costs, or to bill each call to the right user or task. Unlike a global LiteLLM callback, it only reports the calls made by that agent. See the Python SDK docs.
- `read_file` can now show a vision model the images in PDF, DOCX and PPTX files, such as figures, charts and scanned pages. Before, they were dropped when the text was extracted. Use `include_images=true` to get them, and the new `pages` option (e.g. `"3"`, `"2-5"`) to read only some pages or slides. If a PDF renderer (PyMuPDF or pypdfium2) is installed, PDF pages are rendered whole, which also captures charts drawn as vector graphics. When no pages are given, PatchPal picks the pages that have images or vector figures. Otherwise the embedded images are extracted. Each call returns at most 10 images (`PATCHPAL_MAX_DOC_IMAGES`). Images are skipped when `PATCHPAL_BLOCK_IMAGES=true` and in ReAct mode.
- PDFs can now be read with pypdfium2, which wraps PDFium, the PDF engine in Chrome. It's licensed under Apache-2.0 or BSD-3-Clause, extracts text faster and usually more accurately than pypdf, and can render pages without the AGPL license that comes with PyMuPDF. Install it with `pip install "patchpal[pdfium]"`. `read_file` and `web_fetch` use the first library that's installed, in this order: PyMuPDF, then pypdfium2, then pypdf.
- New example custom tool `read_pdf_native` (`examples/tools/native_pdf.py`). Like opencode, it sends the PDF file itself to the model, and the provider processes it. Claude, for example, sees every page as an image plus its text. It works with any model that accepts PDF input according to LiteLLM, such as Claude, OpenAI GPT-4o/4.1, Gemini and Bedrock Nova. A `pages` option sends only some pages. To keep the context from overflowing, native PDFs are limited to 20% of the context window, because PatchPal counts an attached PDF as a single image. To use it, copy the file to `~/.patchpal/tools/`. See the custom tools docs.

### changed:
- You can now add line breaks to a prompt: end a line with `\` and press `Enter`, or press `Esc` then `Enter`. Line breaks in pasted text are also kept instead of being turned into spaces. To use `Shift+Enter`, see the interactive usage docs.
- Reading a PDF, DOCX or PPTX that contains images now starts with a note listing the pages with images or figures and how to view them.
- PDF support no longer installs PyMuPDF, which is licensed under AGPL-3.0. `read_file` and `web_fetch` now read PDFs with pypdf (BSD-licensed), and `cryptography` is installed so encrypted PDFs that open without a password still work. To keep using PyMuPDF, which handles complex layouts better, install `pip install "patchpal[pdf]"`. It's used automatically when installed. Upgrading doesn't remove PyMuPDF if you already have it, so run `pip uninstall pymupdf` if you need an install without AGPL code.
- The agent now suggests `MEMORY.md` updates less often, and only for things a future session couldn't easily find in the code, docs or git history.
- With OpenAI models, attachments from tools that aren't images, such as PDFs, are now sent as file inputs. Before, they were sent as images, which OpenAI rejects. They also count toward the context estimate and are blocked by `PATCHPAL_BLOCK_IMAGES`, like images.


### fixed:
- Fixed pruning of old image results (from `read_file` on an image or a document with `include_images`). Summaries could contain the raw message structure, and the reported savings counted the base64 image data, e.g. "saved ~354,000 tokens" when about 26,000 were freed. Pruning now summarizes only the text, notes how many images were removed, and reports the real savings.
- Fixed TinyAgent writing the base64 data of image results into the history file it saves before compaction. The agent is told it can search that file for lost details, and a search could return lines hundreds of kilobytes long. The file now has only the text, with a placeholder for each image.
- When the context is full, emergency pruning now shortens the text of results that contain images and keeps the images. Before, it skipped those results entirely.
- The message details view no longer prints the base64 data of images.
- Fixed ReAct mode putting the raw base64 data of an image read with `read_file` into the conversation. It now says that images aren't supported in ReAct mode.
- Fixed `web_fetch` returning unreadable binary for some pages (e.g., sites behind Cloudflare). It asked for Brotli compression (`br`) even when the `brotli` package wasn't installed, so it couldn't unpack the response. It now only asks for compression formats it can unpack.
- Fixed `run_shell` approval listing part of a variable's value as a command (e.g., `-d /tmp/x)` for `S=$(mktemp -d /tmp/x)`) when the value contains spaces.
- `[`, `[[`, and `test` are now approved by default in `run_shell` (they only check conditions; commands chained after them are still checked).
- Fixed compaction sending tool calls and tool results in a request without tools, which each provider handled differently. Bedrock printed a "neutralizing orphaned tool blocks" warning, and local servers depended on their chat template. Compaction now sends them as plain text, so the summary includes tool output on every provider. The conversation history kept by the agent is unchanged.
- Fixed Anthropic extended thinking turning off after the first tool call when streaming (the default): thinking blocks weren't collected from the stream, so LiteLLM removed the `thinking` setting on later requests. Streamed thinking blocks (including redacted and signature-only blocks) are now kept with their signatures and sent back with tool results.
- Fixed Bedrock application inference profiles (ARNs) failing with reasoning enabled on newer models such as Claude Opus 5.5 ("thinking.type.enabled is not supported"). PatchPal already detected the profile's model, but only used it for the context limit and cost; it now also passes it to LiteLLM as `base_model`, so LiteLLM sends the thinking settings the model supports. This also fixes prompt caching being reported as unsupported when that test call failed for this reason. A `base_model` set in `litellm_kwargs` is kept.


## 1.0.4 (2026-12-10)

### new:
- N/A

### changed:
- Audit log sessions now end with `SESSION_END`, so entries removed from the end are detected.
- `run_shell` commands are no longer cut to 50 characters in the audit log.
- `sleep` and `pgrep` are now approved by default in `run_shell` (commands chained after them are still checked).
- `verify_audit_log()` checks audit log hash chains, including rotated files.
- `PATCHPAL_AUDIT_USER` sets the user name in the audit log.


### fixed:
- Fixed the audit log user being `unknown` in `patchpal-sandbox`.
- Fixed the agent being able to remount read-only mounts (e.g., `~/.aws`) as writable in `patchpal-sandbox --restrict-network` on rootless Podman.
- Fixed the agent being able to overwrite the audit log with `write_file`/`edit_file`, or with shell commands that name `audit.log`.
- Fixed the agent being able to plant custom tools, skills, or MCP config that run in later sessions (`~/.patchpal` is now read-only in `patchpal-sandbox`, and the file tools refuse these paths).
- Fixed `patchpal-sandbox` sessions for different repos sharing one memory and audit log folder. Each repo now uses `~/.patchpal/repos/<repo-name>/`, as it does outside the sandbox.
- Fixed `run_shell` auto-approving read-only commands on credential files, such as `cat .env` or `cat ~/.aws/credentials`.
- Fixed Bedrock rejecting every request ("toolResult blocks ... exceeds the number of toolUse blocks") after old tool outputs were summarized with newer LiteLLM versions.


## 1.0.3 (2026-12-02)

### new:
- N/A

### changed:
- Simplified default system prompt
- `tr` and `cut` are now approved by default in `run_shell` (a redirect to a file still asks).
- PatchPal no longer creates a template `MEMORY.md` in `~/.patchpal/repos/<repo-name>/` for every folder it runs in; the file is created the first time the agent writes to it.
- Project memory falls back to `AGENTS.md`, then `CLAUDE.md`, in the repository root when `MEMORY.md` has no content, so instructions written for other coding agents are picked up automatically.

### fixed:
- Fixed `get_repo_map` including gitignored files (e.g., `build/` copies of source). Root-anchored `.gitignore` patterns like `/site` are now also respected by `find`.
- Fixed Ctrl-C during a later tool call in a batch leaving the remaining calls without results, which made Bedrock/Anthropic reject every later request ("Expected toolResult blocks").
- Fixed a `MEMORY.md` without a `---` line (e.g., a hand-written file) being ignored as empty. Any text beyond the template is now loaded, including short notes of 10 characters or less.



## 1.0.2 (2026-12-01)

### new:
- N/A

### changed:
- `echo` and `printf` are now approved by default in `run_shell` (a redirect to a file or a `$(...)` still asks).

### fixed:
- Fixed `run_shell` running chained commands without permission when the line started with an auto-approved command (e.g., `python -m pytest ...; git commit ...`): every command in a chain, pipeline, or `sh -c`/`eval` wrapper must now be approved.
- Fixed `run_shell` auto-approving commands with side effects: redirects to a file (e.g., `ls > ~/.bashrc`), `awk` programs that can run commands or write files (`system()`, `getline`, `print >`), and `find -delete`/`-fprint` now always ask, and every command run by `find -exec` is checked, not just the first.
- Fixed `run_shell` checking `VAR=value` and `time` instead of the command after them: "don't ask again" for `A=1 pytest` let `A=1 rm build` run, and `time rm build` ran without asking. Commands that set a variable this way now always ask.
- Fixed reasoning from models like gpt-oss, Qwen3, and LFM being dropped when streaming (the default): only content and tool calls were kept, so `PATCHPAL_CAPTURE_REASONING` had no effect and reasoning was never passed back on later turns. Streamed reasoning (`reasoning_content`, `reasoning`, or `reasoning_text`) is now kept under the provider's field name.
- Allow showing reasoning steps.  `PATCHPAL_SHOW_REASONING` (`config.SHOW_REASONING`, default `false`) to print reasoning (thinking) text live, in dim text, as it streams from reasoning models (e.g., gpt-oss, Qwen3, LFM via Ollama, vLLM, or llama.cpp). Requires streaming (the default). Display only; passing reasoning back to the model is still controlled by `PATCHPAL_CAPTURE_REASONING`.
- Fixed `run_shell` approval treating heredoc lines, shell keywords (`if`, `then`, `do`), and `#` comments as commands, which cluttered prompts and could hide commands from approval.



## 1.0.1 (2026-11-30)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed images read by tools (e.g., `read_file` on a PNG) never reaching OpenAI-compatible models (`openai/` prefix, e.g., PolyStrata, llama.cpp, LM Studio): pending images were cleared before the next LLM call instead of being injected as a user message.



## 1.0.0 (2026-11-22)

### new:
- Added `TinyAgent` for small context windows (≤64K): handoff compaction, minimal tools, and selective reading, with a per-turn compaction limit (`PATCHPAL_MAX_HANDOFFS_PER_TURN`) to stop runaway loops. See [Small Context Windows](https://amaiya.github.io/patchpal/context-management/#small-context-windows-tinyagent).
- Added `PATCHPAL_AUDIT_LOG_FULL` (`config.AUDIT_LOG_FULL`, default `false`) to disable truncation of prompts and responses in the audit log (and lift the secondary length cap on logged tool parameters), for research/analysis use cases. Note that tool parameters are still summarized at their call sites, so this does not capture complete tool arguments.
- Added an optional `operation_num` argument to the `log_action_blocked`/`log_action_approved`/`log_action_result` audit functions so an action's events can be joined with its `TOOL_EXECUTION` entry.
- `patchpal-sandbox --restrict-network` can now be used with local Ollama and vLLM servers: `OLLAMA_API_BASE` and `HOSTED_VLLM_API_BASE` are auto-detected and passed into the container, and each allowed URL is opened on its own port (e.g., `http://host.containers.internal:11434`). The server must be reachable from the container; see [Local Models (Ollama)](https://amaiya.github.io/patchpal/usage/sandbox/#local-models-ollama).

### changed:
- Better small context window support: tool schemas count toward context usage, smaller output reserve, and `max_tokens` fits the window.
- Unpinned LiteLLM (was `<=1.82.6`, pinned after the compromised 1.82.7/1.82.8 releases, which have since been removed from PyPI). Ollama models whose chat format pairs tool results with calls (e.g., `gemma4`) need a recent LiteLLM: 1.82.6 dropped assistant `tool_calls` when sending history to Ollama, so these models never saw tool output and repeated the same call in a loop. Other providers work with 1.82.6.
- `patchpal-sandbox` no longer sets `OLLAMA_CONTEXT_LENGTH` automatically (8192, or 32768 for some models). Ollama runs outside the container, so the setting had no effect on the server's context window, and its message suggested otherwise. Set `PATCHPAL_CONTEXT_LIMIT` to the window your server uses.
- `patchpal-sandbox` now refuses `--restrict-network` together with `--host-network`, since the firewall would apply to the host's network. The error shows how to use a local server with bridge networking instead.
- `--allow-url` entries with `http://` are now allowed on port 80 (previously every allowed URL was opened on port 443 only).

### fixed:
- Browser tools now apply `nest_asyncio` lazily (on first browser use) instead of at import time, preventing intermittent "Unhandled exception in event loop" errors in the interactive CLI.
- Fixed output reserve not being recomputed when the context limit is updated after detecting the underlying model of a Bedrock application inference profile (e.g., a 1M-token model kept the 20,480 reserve computed from the 128K default). Detected limits also no longer override `PATCHPAL_CONTEXT_LIMIT`.
- Compaction no longer summarizes away the `MEMORY.md` project memory message (which is only loaded once per session).
- Cancelling a tool call (Ctrl-C or "No" at a permission prompt) now skips the remaining tool calls in the same batch, instead of prompting again for each one.
- A tool call with malformed JSON arguments no longer breaks the session with Ollama models (every later request failed with `JSONDecodeError: Extra data`).
- Parallel tool calls from Ollama models are no longer merged into one invalid call when streaming (e.g., several `read_file` calls failing with "Invalid arguments").
- `/clear` now reloads `MEMORY.md` instead of dropping project memory for the rest of the session.
- `patchpal-sandbox --restrict-network` now skips allowed URLs whose hostnames contain characters other than letters, digits, dots and hyphens, instead of inserting them into the firewall script.


## 0.26.0 (2026-11-03)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed prompt-cache invalidation on cache-supporting providers (e.g. AWS Bedrock): the dynamic system message is now date-only instead of minute-resolution, so its trailing (uncached) suffix no longer changes every minute and invalidates the cache. (Follow-up to the 0.25.4 cache fix.)


## 0.25.4 (2026-11-02)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed prompt-caching inefficiency where the volatile per-call date/time was placed inside the cached prefix, invalidating the cache every call and wasting an AWS Bedrock cache breakpoint. The static system prompt is now the stable cacheable prefix and the date/time is appended as a trailing (uncached) system message, reducing per-call input token cost on cache-supporting providers.


## 0.25.3 (2026-10-23)

### new:
- N/A

### changed:
- Sandbox mode now supports AWS SSO/ADFS authentication for Bedrock: the host
  `~/.aws` directory is mounted read-only into the container (so the SSO profile
  and cached token resolve inside the sandbox), and Bedrock endpoints are added
  to the `--restrict-network` firewall allowlist when `AWS_PROFILE` is set (not
  only when static `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` are present).
  Documented `AWS_PROFILE`/SSO setup in the configuration and sandbox guides.

### fixed:
- N/A


## 0.25.2 (2026-10-19)

### new:
- N/A

### changed:
- Agent loop now automatically retries empty model responses (no content and no
  tool calls) before giving up. This recovers from intermittent harmony-format
  parsing hiccups seen with some local models (e.g., GPT-OSS-120B on vLLM).
  Configurable via `PATCHPAL_EMPTY_RETRY_MAX` (default: 2). After retries are
  exhausted, the existing `NO_RESPONSE:` message is returned.

### fixed:
- N/A



## 0.25.1 (2026-10-12)

### new:
- N/A

### changed:
- Sandbox `patchpal-sandbox` now supports `-v/--volume` and `-e/--env` passthrough flags for extra mounts and environment variables.

### fixed:
- Sandbox `--restrict-network` now drops `CAP_NET_ADMIN`/`CAP_NET_RAW` before starting the agent, so the root agent can no longer flush the iptables firewall and bypass network restrictions.
- Sandbox `--restrict-network` no longer drops the autopilot subcommand and extra args (e.g. `--prompt-file`, `--max-iterations`); all args are now passed through.
- Sandbox auto-detects the Google endpoint from `GEMINI_API_KEY` (in addition to `GOOGLE_API_KEY`) under `--restrict-network`.
- Sandbox docs corrected to match actual behavior (runtime auto-detection, single `--env-file`, SSL cert paths).



## 0.25.0 (2026-10-08)

### new:
- Pre-install IPython in the sandbox image for interactive use in `--shell --restrict-network`

### changed:
- Use `monkeypatch.setenv` in `enabled_tools` tests to avoid env-var pollution

### fixed:
- Fixed `enabled_tools` argument in `create_agent` to correctly disable tools


## 0.24.6 (2026-10-07)

### new:
- N/A

### changed:
- N/A

### fixed:
- Remove/change `Task completed` message when local models
  do not return a response or tool call


## 0.24.5 (2026-10-06)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed model inspection for GovCloud Bedrock.


## 0.24.4 (2026-10-05)

### new:
- N/A

### changed:
- N/A

### fixed:
- Forward `PATCHPAL_*` env vars to container in isolated mode with --env-file


## 0.24.3 (2026-10-02)

### new:
- N/A

### changed:
- N/A

### fixed:
- Hardening of `patchpal-sandbox` to better prevent DNS tunneling


## 0.24.2 (2026-09-29)

### new:
- N/A

### changed:
- N/A

### fixed:
- **SECURITY**: Fixed DNS tunneling vulnerability in `patchpal-sandbox --restrict-network` mode. DNS queries are now locked to the container's resolver IP (from `/etc/resolv.conf`) instead of allowing DNS packets to ANY destination.
- Fixed `patchpal-sandbox --restrict-network` hanging at "Detecting model capabilities..." when using AWS Bedrock application inference profiles. Added automatic detection and whitelisting of Bedrock control plane API endpoints (required for model metadata), VPC endpoint derivation for private networks, and FIPS endpoint support. Handles all AWS regions (commercial, GovCloud, China) and deployment scenarios.


## 0.24.1 (2026-09-24)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed URL extraction in `web_fetch` for URLs embedded in natural language
- Fixed issue with not splitting on newlines in shell commands when inspecting them
- Fixed issue in `patchpal-sandbox` where `--env` wasn't being processed correctly (#87)
- Added `Node.js 20 is deprecated` warning in GitHub workflows


## 0.24.0 (2026-08-07)

### new:
- **Browser Automation**: PatchPal now supports browser automation
  for interactive web tasks, form filling, and JavaScript-heavy sites

### changed:
- N/A

### fixed:
- N/A


## 0.23.2 (2026-07-31)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed bug with web fetch security check.


## 0.23.1 (2026-07-15)

### new:
- N/A

### changed:
- Allow `MEMORY.md` to be loaded from repo folder (for management by git)

### fixed:
- N/A


## 0.23.0 (2026-06-09)

### new:
- Support for AWS Bedrock application inference profiles

### changed:
- Added `max_depth` parameter to `repo_map` and `find` tools

### fixed:
- N/A


## 0.22.8 (2026-06-04)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fix issue with operation limit being exceeded when `repomap` is called (#84)


## 0.22.7 (2026-06-01)

### new:
- N/A

### changed:
- N/A

### fixed:
- Ensure context stats displayed by `/status` are properely reset after `/clear`


## 0.22.6 (2026-05-29)

### new:
- N/A

### changed:
- N/A

### fixed:
- Ensure cgroupfs is not supplied when running patchpal-sandbox on Windows (#82)
- Ensure `PATHCPAL_LITELLM_KWARGS` is parsed correctly and used by patchpal-sandbox (#83)


## 0.22.5 (2026-05-13)

### new:
- N/A

### changed:
- N/A

### fixed:
- Explicitly set output reserve to avoid context window issues (#80)


## 0.22.4 (2026-05-12)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed 80% auto-compaction not triggering for large message additions (e.g., pasting changelogs, reading large files). Bug introduced in March when optimization started using stale token counts from previous API call instead of estimating current messages. Reverted `needs_compaction()` to always estimate current messages while keeping actual tokens for `/status` display. (#80)

## 0.22.3 (2026-05-12)

### new:
- N/A

### changed:
- N/A

### fixed:
- fix compaction bug with token-tracking (#80) - partial fix, staleness issue remained
- pin `tree-sitter-language-pack` due to issue in newer versions (#81)


## 0.22.1 (2026-04-23)

### new:
- N/A

### changed:
- N/A

### fixed:
- Allow `patchpal-sandbox` to launch without arguments


## 0.22.2 (2026-04-27)

### new:
- N/A

### changed:
- logging refinements including hash-chaining

### fixed:
- N/A

## 0.22.1 (2026-04-23)

### new:
- N/A

### changed:
- N/A

### fixed:
- Allow `patchpal-sandbox` to launch without arguments



## 0.22.0 (2026-03-24)

### new:
- `patchpal-sandbox` now supports network-isolated containers for maximal security.

### changed:
- `--env-file` flag in `patchpal-sandbox` suppresses host shell environment variables

### fixed:
- Add newline after error messages to prevent *WARNING: your terminal doesn't support cursor position requests (CPR).*


## 0.21.8 (2026-03-23)

### new:
- N/A

### changed:
- N/A

### fixed:
- Include AWS standard names for Bedrock endpoint URL
- Pin to `litellm<=1.82.6` due to [this](https://github.com/BerriAI/litellm/issues/24512)

## 0.21.7 (2026-03-20)

### new:
- N/A

### changed:
- Removed tiktoken as dependency. Rely on actual usage statistics with simple fallback.

### fixed:
- Added security checks for web fetch
- Fix for for token estimation of reasoning content


## 0.21.6 (2026-03-19)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fix for corporate firewalls interfering with `web_fetch`.


## 0.21.5 (2026-03-19)

### new:
- N/A

### changed:
- N/A

### fixed:
- Make completion promise argument in autopilot mode optional

## 0.21.4 (2026-03-19)

### new:
- N/A

### changed:

### fixed:
- Fix `patchpal-sandbox` interactive usage


## 0.21.3 (2026-03-18)

### new:
- N/A

### changed:
- `patchpal-sandbox` now uses this [ghcr image](https://ghcr.io/amaiya/patchpal-sandbox:latest)

### fixed:
- /N/A


## 0.21.2 (2026-03-17)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed issue with reading `MEMORY.md` when `RESTRICT_TO_REPO` is true.
- **gpt-oss support**: Added automatic support for multi-turn tool calling with gpt-oss models (20B/120B) by capturing and passing back `reasoning_content` from LLM responses. Enabled by default (disable with `PATCHPAL_CAPTURE_REASONING=false` if needed). This prevents the model from losing focus after 15-20 steps and ensures reliable task completion across many turns. Also captures `thinking_blocks` for Anthropic extended thinking models.


## 0.21.1 (2026-03-16)

### new:
- N/A

### changed:
- **Breaking Change**: Replaced optional `list_files` tool with optional `find` told that includes both `glob` and `ls` functionality.

### fixed:
- N/A



## 0.21.0 (2026-03-15)

### new:
- **`patchpal-sandbox` command**: Added built-in sandboxed execution for interactive and autopilot modes using Docker/Podman containers. Auto-detects runtime, auto-sets `OLLAMA_CONTEXT_LENGTH` (8192 for agents, 32768 for reasoning models like gpt-oss/deepseek-r1/qwq/qwen), loads API keys from `.env` files, mounts current directory and `~/.patchpal`, auto-mounts SSL certificates for corporate networks, and provides clean isolated environment with `--rm` flag. See `patchpal-sandbox --help` for full options.
- **ReAct agent mode for models without native function calling**: Added `PATCHPAL_REACT_MODE` environment variable and `create_react_agent()` API to enable text-based tool calling for models that don't support native function calling (e.g., smaller Ollama models like llama3.2, qwen2.5). ReAct agent uses chain-of-thought reasoning with text-based action/observation loops, making PatchPal compatible with a wider range of local models. See docs/models/local-models.md for usage examples.

### changed:
- In AutoPilot mode, completion promises are automatically added to supplied prompts when missing.
- AutoPilot mode now sets `PATCHPAL_RESTRICT_TO_REPO` by default.

### fixed:
- Fixed bug with prompts beginning with word "context" (#77)


## 0.20.1 (2026-03-05)

### new:
- N/A

### changed:
- N/A

### fixed:
- **Critical fix**: Optional tools (`grep`, `list_files`) weren't actually passed to LLM when specified in `enabled_tools`. The agent was filtering from a pre-filtered tools list that already excluded optional tools. Now imports complete tool list when `enabled_tools` is used.


## 0.20.0 (2026-03-05)

### new:
- **Tool selection control (`enabled_tools`)**: Added `enabled_tools` parameter to `create_agent()` and `PATCHPAL_ENABLED_TOOLS` environment variable to limit which built-in tools are available to agents. Enables creation of specialized agents (e.g., read-only, editor-only) for security and performance. Parameter takes precedence over environment variable.
- **Optional tools (`grep`, `list_files`)**: Re-added `grep` and `list_files` tools as optional, disabled-by-default tools. Provide lightweight search and navigation for read-only agents without requiring `run_shell` access or expensive code parsing. Enable via `enabled_tools` parameter when needed. Shell commands remain preferred for most use cases.

### changed:
- N/A

### fixed:
- N/A


## 0.19.2 (2026-03-02)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed "Found 5 cache_control blocks" error when reading multiple images on AWS Bedrock. Image tool results contain structured content with text blocks that get cache markers added in-place. These markers persist across iterations, causing accumulation beyond Bedrock's 4-marker limit. Solution: count existing cache markers before adding new ones and enforce the 4-marker limit.


## 0.19.1 (2026-02-27)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed token usage, prompt caching statistics, and cost tracking not displaying when streaming is enabled (all providers: AWS Bedrock, Anthropic, OpenAI). Added `stream_options={"include_usage": True}` to request usage in streaming mode, manual accumulation of usage across chunks to work around LiteLLM bug #10240, and model name normalization for AWS ARN cost calculation.


## 0.19.0 (2026-02-27)

### new:
- Added streaming progress indicator for LLM API calls with animated spinner, real-time token counter, and elapsed time display. Helps users detect when the LLM is hanging vs. actively generating. Control via `PATCHPAL_STREAM_OUTPUT` environment variable (default: enabled).

### changed:
- N/A

### fixed:
- Fixed test suite to be environment-independent by clearing pre-existing `PATCHPAL_LLM_TIMEOUT` and `PATCHPAL_STREAM_OUTPUT` environment variables before testing default values.


## 0.18.1 (2026-02-27)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed `--maximum-security` mode to require permission for harmless commands (ls, grep, pytest, etc.). Previously, harmless read-only commands were auto-granted in all modes, which defeated the purpose of maximum security. Now harmless commands are only auto-granted when NOT in `--maximum-security` mode.
- Updated error messages for blocked file access outside repository to mention both `PATCHPAL_RESTRICT_TO_REPO` environment variable and `--maximum-security` flag.


## 0.18.0 (2026-02-27)

### new:
- Added `--maximum-security` CLI flag that enables all security restrictions in a single command: requires permission for all operations, restricts file access to repository only, and disables web access. Ideal for processing sensitive codebases or working in compliance-driven environments.

### changed:
- Refactor config system to be truly dynamic by removing static variables and reading directly from `config` properties throughout codebase. Simplifies testing and enables runtime configuration changes without module reloads.

### fixed:
- Fixed LiteLLM deprecation warning for `aws_bedrock_client` parameter. Removed deprecated manual boto3 client creation in favor of LiteLLM's recommended authentication via environment variables. Region configuration now properly handled via `AWS_REGION_NAME` and `AWS_REGION` environment variables set by `_setup_bedrock_env()`. Timeout configuration now relies on LiteLLM's built-in `timeout` parameter instead of custom boto3 client config.
- Fixed confusing permission prompts for invalid paths in `read_file` and `read_lines`. Path validation (repository restrictions, sensitive file checks) now happens before permission prompts to avoid asking permission for operations that will be rejected anyway.


## 0.17.5 (2026-02-26)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed AWS Bedrock GovCloud "You must specify a region" errors by ensuring region is properly set via environment variables.


## 0.17.4 (2026-02-26)

### new:
- N/A

### changed:
- Added `PATCHPAL_RESTRICT_TO_REPO` allowing you to restrict read/write operations to the repo folder

### fixed:
- Fixed AWS Bedrock timeout configuration: Added boto3 client with explicit timeouts (connect=10s, read=300s) to prevent indefinite hangs. Previously, `timeout` parameter was ignored for Bedrock, causing "None seconds" timeout errors.


## 0.17.3 (2026-02-24)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed `find -exec` and `xargs` extraction not working when preceded by `cd` command (e.g., `cd DIR && find ... -exec grep ...` now correctly extracts `grep` instead of `find`)
- Fixed composite pattern matching (e.g., `find@~/dir`) not matching harmless commands list, causing unnecessary permission prompts for commands like `cd DIR && find` or `cd DIR && grep`


## 0.17.2 (2026-02-24)

### new:
- N/A

### changed:
- Removed unreliable PowerShell detection; now uses unified Windows guidance (CMD-compatible commands work in both CMD and PowerShell) with tip for invoking PowerShell commands when needed

### fixed:
- Fixed Windows Unicode logging error when user input contains emojis (surrogate pairs can't be encoded in UTF-8)


## 0.17.1 (2026-02-24)

### new:
- Added `/list-skills` CLI command for instant skill listing without LLM call

### changed:
- Added `read_lines` to `PATCHPAL_MINIMAL_TOOLS` mode (now 5 base tools instead of 4)
- Updated tool truncation hints to remove reference to non-existent `grep()` tool
- Updated documentation to reflect `read_lines` inclusion in minimal tools
- Simplified Windows shell detection: removed `PATCHPAL_WINDOWS_SHELL` environment variable, now auto-detects PowerShell (via `PSModulePath`) or defaults to CMD guidance (which works in both shells)

### fixed:
- N/A


## 0.17.0 (2026-02-23)

### new:
- Changed tool name to `write_file` for better clarity in local models

### changed:
- N/A

### fixed:
- N/A


## 0.16.6 (2026-02-23)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed encoding issue affecting Windows file reads/writes (#75)
- Fixed line ending normalization on Windows (added newline parameter to prevent CRLF/LF issues)
- Added Windows shell detection and improved Windows command permissions (#76)
- Fixed Windows encoding issues with writing to `audit.log`


## 0.16.5 (2026-02-22)

### new:
- N/A

### changed:
- Removed duplicated item from system prompt and added rule about displaying
- Whitelist `>/dev/null`
- Updated `code_structure` tool description

### fixed:
- N/A


## 0.16.4 (2026-02-21)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fix `web_fetch` 403 errors (#74)


## 0.16.3 (2026-02-21)

### new:
- N/A

### changed:
- Moved `tool_schema.py` to `tools` folder
- Pruned system prompt and updated out-dated tool descriptions (#73)
- Removed `__main__.py` (#73)

### fixed:
- N/A


## 0.16.2 (2026-02-21)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fixed permission bypass vulnerability in shell command wrappers (`find -exec`, `xargs`, `sh -c`, `eval`)

## 0.16.1 (2026-02-21)

### new:
- N/A

### changed:
-N/A

### fixed:
- Fixed permissions issue with `sed`


## 0.16.0 (2026-02-21)

### new:
- Support for image understanding (#66)

### changed:
- Centralized environment variable configuration (#72)
- Removed `cat`, `echo`, `type`, and `get-content` from auto-granted harmless commands to prevent shell redirection bypass of file write permissions

### fixed:
- N/A


## 0.15.1 (2026-02-20)

### new:
- N/A

### changed:
- Updated `apply_patch` tool description and system prompt based on `gpt-oss-120b` mistakes with `apply_patch` (#71)

### fixed:
- N/A


## 0.15.0 (2026-02-20)

### new:
- prune unnecessary tools in favor of safe shell commands (#69)

### changed:
- Use minimal ("simple") system prompt as default (#68)
- Updated command blocking (#70)

### fixed:
- Fixes `ask_user` display issue with markdown (#67)


## 0.14.2 (2026-02-17)

### new:
- N/A

### changed:
- N/A

### fixed:
- Fix "Cannot load MCP tools from within an async context" in Jupyter notebook
- Fix broken tests


## 0.14.1 (2026-02-16)

### new:
- N/A

### changed:
- N/A

### fixed:
- Suppress display of LiteLLM kwargs values in  header screen of CLI (#65)


## 0.14.0 (2026-02-16)

### new:
- **MCP Support**:  Support for local and remote MCP servers (#59)
- **Repository-specific custom tools**: Custom tools can now be defined per-repository in `<repo>/.patchpal/tools/` in addition to global tools in `~/.patchpal/tools/`. Repository-specific tools override global tools with the same name, similar to how skills work. This makes it easy to share project-specific tooling with your team.(#64)

### changed:
- **[BREAKING CHANGES]** **Repository-specific file storage structure**: Changed storage location from `~/.patchpal/<repo-name>/` to `~/.patchpal/repos/<repo-name>/` for better organization and clarity. All repository-specific files (audit.log, MEMORY.md, permissions.json, backups/, .history) now reside in the `repos/` subdirectory. This is a breaking change - existing files in the old location won't be automatically migrated. Skills (`~/.patchpal/skills/`) and custom tools (`~/.patchpal/tools/`) remain unchanged. (fixes #63)

### fixed:
- Allow backspace when answer `ask_user` tool


## 0.13.3 (2026-02-15)

### new:
- N/A

### changed:
- N/A

### fixed:
- Ensure datetime is current (#62)


## 0.13.2 (2026-02-15)

### new:
- N/A

### changed:
- Added `PATCHPAL_USE_SIMPLE_PROMPT` option
- Stream-lined prompts (#61)

### fixed:
- Ensure /context view displays system prompt (#60)


## 0.13.1 (2026-2-11)

### new:
- N/A

### changed:
- Added Python API Reference to docs

### fixed:
- N/A


## 0.13.0 (2026-2-11)

### new:
- Support extra LiteLLM kwargs (#57)

### changed:
- N/A

### fixed:
- Ensure Autopilot mode loads custom tools (#56)


## 0.12.2 (2026-2-11)

### new:
- N/A

### changed:
- `read_file` accepts PDF/PPTX/DOCX, like `web_fetch`

### fixed:
- N/A


## 0.12.1 (2026-2-10)

### new:
- N/A

### changed:
- Documentation added

### fixed:
- N/A


## 0.12.0 (2026-2-10)

### new:
- **Project Memory system (`MEMORY.md`)**: Added persistent session context that automatically loads at agent initialization from `~/.patchpal/repos/<repo-name>/MEMORY.md`. Stores project context, technical decisions, key facts, known issues, and team conventions that persist across sessions. Agent automatically loads populated memory files and includes full content in context, or shows guidance message for empty files. File is whitelisted for seamless editing without "outside repo" warnings. Includes smart content detection (10-char threshold after `---` separator) to distinguish empty templates from populated memory. Comprehensive test coverage with 11 tests covering file creation, content detection, Unicode support, error handling, and whitelisting. Replaces previous NOTES.md naming with more semantically accurate MEMORY.md. (fixes #55)

### changed:
- changed `grep_code` tool name to  `grep`
- updated repo map tool description

### fixed:
- **Fixed binary file detection for Rust and other source files**: Fixed `_is_binary_file()` incorrectly classifying `.rs` (Rust) and other source files as binary due to unreliable MIME type detection. Implemented extension-first detection with comprehensive whitelist of 100+ text file extensions (programming languages, config formats, markup, build files). Now checks file extension before MIME type, preventing false positives from MIME database quirks. Falls back to null-byte content check for reliable binary detection. (fixes #54)


## 0.11.0 (2026-02-07)

### new:
- **Autopilot mode (Ralph Wiggum technique)**: Added autonomous iterative development mode where the agent repeatedly works on a task until completion. Based on the methodology pioneered by Geoffrey Huntley, it embodies persistent iteration over perfection. Available via `patchpal-autopilot` console script or `autopilot_loop()` Python API. Supports configurable completion detection via `--completion-promise` keyword, max iterations limit, and Python library usage for multi-phase builds. Includes comprehensive safety warnings and examples in `examples/ralph/`. Disables permission system for autonomous operation - intended for isolated environments only (Docker containers, VMs, throwaway projects). (fixes #53)

### changed:
- N/A

### fixed:
- N/A


## 0.10.0 (2026-02-06)

### new:
- **`/prune` command**: Added manual context management command that prunes all tool outputs older than the last 2 conversational turns. Bypasses automatic pruning thresholds (PRUNE_PROTECT and PRUNE_MINIMUM) to give users full control over context cleanup. Uses intelligent summarization and shows detailed before/after statistics including token savings and context reduction. Useful for reclaiming context space from large tool outputs (grep, file reads) without triggering full compaction. (fixes #52)
- **Proactive pruning with intelligent summarization**: Added automatic pruning of tool outputs after each tool call when accumulated outputs exceed `PRUNE_PROTECT` (40K tokens). Uses tool-specific intelligent summarization strategies to preserve key information while reducing token usage by 20-60% in typical sessions. Configurable via `PATCHPAL_PROACTIVE_PRUNING` (default: true). (fixes #48)
- **Universal tool output limits**: Added predictable per-tool-call limits (2000 lines or 100K characters) to prevent any single tool from dominating context. Inspired by OpenCode's approach but with more generous limits. Replaces the reactive 150% emergency truncation with proactive limits applied to all tools uniformly. Character-based truncation (not bytes) avoids breaking Unicode. Configurable via `PATCHPAL_MAX_TOOL_OUTPUT_LINES` and `PATCHPAL_MAX_TOOL_OUTPUT_CHARS`. Truncated outputs include helpful hints suggesting alternatives like `grep()` or `read_lines()`. (#49)
- **`count_lines()` tool**: Added efficient line counting tool that uses buffered reading (1MB chunks) to count lines in large files without loading them into memory. Returns formatted output like "file.log: 99,497 lines (7.4MB)". Essential for working with large log files - use `count_lines()` first, then `read_lines()` to read specific sections (e.g., last 100 lines). Works with system-wide files, respects permission system, and checks for binary files. (#49)
- **`/help` command**: Added interactive help command that displays all available CLI commands organized into categories (Basic Commands, Context Management, Skills, Tips). Replaces the verbose welcome message with a simpler prompt directing users to `/help`, improving initial user experience and making commands more discoverable.
- **`/context` command**: Added conversation history viewer with two modes: (1) summary view showing all messages with role, token count, and preview, (2) detailed view showing full content of a specific message by number. Supports color-coded role display (User, Assistant, Tool) and shows token counts for each message, providing better visibility into conversation state.

### changed:
- **`grep` now supports system-wide search**: Added optional `path` parameter to search directories outside the repository (e.g., `/tmp/some_folder`, `~/projects`). Supports absolute paths, relative paths from repo root, and `~` expansion. Defaults to repository root for backward compatibility. Updated tool description and documentation to reflect system-wide capability, consistent with other read-oriented tools like `read_file` and `tree`. (fixes #50)
- **Simplified web fetch truncation**: Removed `MAX_WEB_CONTENT_CHARS` limit from `web_fetch()` in favor of universal `MAX_TOOL_OUTPUT_CHARS` limit applied to all tools. This eliminates redundant truncation logic and ensures consistent behavior across all tools. Web content is now truncated at the same 100K character limit as other tools. (#49)
- **Simplified CLI welcome message**: Changed from verbose multi-line command list to concise message directing users to `/help`, reducing visual clutter at startup while maintaining command discoverability.
- Maintain 8000 entries (instead of 1000) in history.txt

### fixed:
- **2-turn protection for tool output pruning**: Implemented OpenCode-style 2-turn protection that prevents pruning of tool outputs from the last 2 conversational turns. Previously, `PRUNE_PROTECT` threshold was applied to all tool outputs regardless of recency. Now, only tool outputs older than the last 2 user turns are eligible for pruning, ensuring recent context is always preserved even when managing token usage. (fixes #51)


## 0.9.0 (2026-02-05)

### new:
- **Repository map tool (`get_repo_map`)**: Added consolidated codebase overview tool that shows function/class signatures from all files in one call. Provides 38-70% token savings vs calling `code_structure` on each file individually by combining results and removing redundant formatting. Supports 20+ languages, filtering with include/exclude patterns, and intelligent caching. Ideal for understanding codebase structure and finding relevant files efficiently. (fixes #47)
- **OpenAI prompt caching support**: Added tracking and display of OpenAI cached tokens (`prompt_tokens_details.cached_tokens`) in `/status` command and session summary. Shows cache hit rate, cost-adjusted token counts, and savings percentage. Properly calculates costs using LiteLLM's `cache_read_input_token_cost` field with fallback to 0.5x multiplier for models without explicit pricing data. (#44)
- **Enhanced `web_fetch` with Office document support**: Added text extraction for DOCX (Word) and PPTX (PowerPoint) files using `python-docx` and `python-pptx` libraries. The tool now supports HTML, PDF, DOCX, PPTX, plain text, JSON, and XML formats. (#43)
- **Browser-like headers for `web_fetch`**: Fixed GitHub repository redirects by using browser-like User-Agent and Accept headers. URLs to moved repositories (e.g., `github.com/old-org/repo` → `github.com/new-org/repo`) now work correctly. (#43)
- **Binary format detection**: `web_fetch` now detects unsupported binary formats (images, videos, archives, Excel files) and returns helpful warning messages instead of garbled UTF-8 decoded content, preventing token waste. (#43)
- **`code_structure` tool**: Added tree-sitter AST parsing tool to analyze code structure without reading full files. Shows classes, methods, functions with line numbers and signatures. Supports 40+ languages (Python, JavaScript, TypeScript, Go, Rust, Java, C/C++, etc.). Achieves 95% token savings vs read_file for large code files (10K → 500 tokens). Most effective for targeted exploration of specific code sections. (#46)
- Support for PDF web fetches.
- Added session statistics logging to audit log upon exit (#42)
- **AWS GovCloud Bedrock pricing support**: Automatically detects GovCloud usage (via ARN or `AWS_BEDROCK_REGION` environment variable) and applies ~1.2x pricing multiplier for cost estimation. Note: GovCloud pricing differences are not publicly documented by AWS; multiplier is based on observed Anthropic Claude Sonnet pricing and may not be accurate for all models. Cost statistics show "(Using AWS GovCloud pricing)" indicator when GovCloud is detected.
- **LLM API timeout configuration**: Added `PATCHPAL_LLM_TIMEOUT` environment variable (default: 300 seconds) to prevent indefinite stalls when LLM API is unresponsive. All `litellm.completion()` calls now have a configurable timeout, providing better error handling and user experience when network issues or slow API responses occur.

### changed
- Added `python-docx>=1.0.0` and `python-pptx>=0.6.0` as required dependencies (#43)
- Updated `web_fetch` tool description and documentation to reflect new format support (#43)
- All LLM API calls now include timeout parameter (default: 5 minutes, configurable via `PATCHPAL_LLM_TIMEOUT`)
- **Refactored monolithic tools.py into modular package**: Broke down 2,883-line file into 10 focused modules (common, definitions, file_operations, file_editing, git_tools, shell_tools, todo_tools, user_interaction, web_tools) for better maintainability, reduced agent.py by 30%. (#45)

### fixed:
- **Fixed OpenAI cost overestimation**: OpenAI cached tokens were previously not tracked, causing costs to be overestimated by 15-50%. Now properly accounted for with model-specific discounts. (#44)
- Fixed occasional stalling at "Thinking..." phase caused by `litellm.completion()` calls with no timeout. The agent would hang indefinitely when the LLM API was slow or unresponsive, requiring manual interruption (Ctrl-C). Now properly times out after configurable duration.


## 0.8.0 (2026-02-02)

### new:
- Added consistent cost statistics display across CLI with new `_print_cost_statistics()` helper function, providing unified cost reporting in session summary footer (shown on exit), and `/status` command (#40)

### changed
- Refactored cost display logic to eliminate code duplication between session summary and `/status` command (#40)

### fixed:
- N/A


## 0.7.1 (2026-02-02)

### new:
- N/A

### changed
- N/A

### fixed:
- **Context window management**: Fixed critical bug where reading large files (3.46MB) could push context to 1234% capacity, causing compaction to fail. Implemented three-layer defense: (1) Reduced `MAX_FILE_SIZE` from 10MB to 500KB, (2) Added runtime monitoring and truncation of tool outputs (warns at >100K chars, truncates to 50K chars if adding would exceed 150% capacity), (3) Smart compaction strategy with aggressive pruning for few-message/high-capacity scenarios and emergency mode at ≥100% capacity. (#39)


## 0.7.0 (2026-02-01)

### new:
- Added **prompt caching statistics tracking**: `/status` command now displays cache write tokens, cache read tokens, cache hit rate, and cost-adjusted input tokens for Anthropic/Bedrock models, providing visibility into caching effectiveness and actual costs. (#38)

### changed
- N/A

### fixed:
- N/A


## 0.6.0 (2026-01-31)

### new:
- Added **custom tools support for CLI**: Tools are now auto-discovered from `~/.patchpal/tools/*.py` at startup, extending the existing Python API support to CLI users. Custom tools appear alongside built-in tools with automatic schema generation from type hints and docstrings. (#37)

### changed
- N/A

### fixed:
- N/A


## 0.5.1 (2026-01-30)

### new:
- N/A

### changed
- N/A

### fixed:
- Fixed `web_search` SSL certificate verification in corporate environments: Now automatically detects and uses `SSL_CERT_FILE` and `REQUESTS_CA_BUNDLE` environment variables for custom CA certificates. Added `PATCHPAL_VERIFY_SSL` environment variable for explicit SSL configuration. (#36)


## 0.5.0 (2026-01-30)

### new:
- Added **custom tools support** for Python API: Users can now pass Python functions to `create_agent(custom_tools=[...])` with automatic schema generation from type hints and docstrings (#35)

### changed
- N/A

### fixed:
- Fixed conversation state corruption when pressing CTRL-C during tool execution. Previously, interrupting the agent would leave the conversation history in an invalid state (assistant message with `tool_calls` but no corresponding tool responses), causing OpenAI API to reject subsequent requests. The agent now properly cleans up interrupted state by adding error responses for all pending tool calls, ensuring conversation remains valid after interruption.


## 0.4.5 (2026-01-30)

### new:
- N/A

### changed
- File operation permissions now use directory-based patterns (matches Claude Code behavior) (#33)
- Permission prompts now show scope context (working directory for shell, directory for files) (#33)
- Shell command permissions now use composite patterns `command@directory` for `cd` commands, properly isolating different working directories (#33)

### fixed:
- Fixed `read_file` and `read_lines` incorrectly detecting JSON, XML, and other text-based files as binary. Added whitelist for common text-based `application/*` MIME types including JSON, XML, JavaScript, YAML, and shell scripts. (#32)
- Fixed test fixture to properly reset cached permission manager
- Fixed shell command permission patterns to extract actual command from compound commands (e.g., `cd /tmp && python test.py` now correctly identifies `python` as the command, not `cd`) (#33)
- Fixed shell command permission prompts to show the correct working directory when `cd` is used (e.g., shows `/tmp` instead of repo root) (#33)
- Fixed Windows compatibility: shell command patterns now use `@` separator instead of `:` to avoid conflicts with Windows drive letters (e.g., `python@C:\temp` instead of `python:C:\temp`) (#33)
- Fixed Windows compatibility: file permission patterns now normalize path separators to forward slashes for cross-platform consistency (e.g., `src/app.py` instead of `src\app.py`), preventing permission grant mismatches when mixing slash styles (#33)
- Windows fixes


## 0.4.4 (2026-01-29)

### new:
- N/A

### changed
- N/A

### fixed:
- Fixed Bedrock prompt caching to use correct marker format: Anthropic models on Bedrock now use `cache_control` (same as direct Anthropic API), while non-Anthropic Bedrock models (Nova, etc.) use `cachePoint`. Previous implementation incorrectly used `cachePoint` for all Bedrock models.
- Added support for Amazon Nova models prompt caching on Bedrock


## 0.4.3 (2026-01-29)

### new:
- N/A

### changed
- N/A

### fixed:
- Fixed prompt caching structure to place `cache_control` markers inside content blocks instead of at message level. Previous implementation was completely ignored by Anthropic API, resulting in 0% cache rate. After this fix, users should see actual cache hits and significant cost reduction on cached content.


## 0.4.2 (2026-01-29)

### new:
- N/A

### changed
- N/A

### fixed:
- Fixed tilde (~) expansion in file paths - tools like `read_file` and `tree` now properly handle paths like `~/path/to/file`


## 0.4.1 (2026-01-29)

### new:
- N/A

### changed
- N/A

### fixed:
- **CRITICAL**: Fixed prompt caching field name from `cacheControl` (camelCase) to `cache_control` (snake_case). This bug caused Anthropic API to ignore all cache markers, resulting in ~10x higher costs than expected. Users should see ~90% cost reduction after this fix. (#31)


## 0.4.0 (2026-01-29)

### new:
- Track cumulative token counts in `/status`

### changed
- N/A

### fixed:
- N/A


## 0.3.2 (2026-01-28)

### new:
- N/A

### changed
- Updated tool description for `run_shell`

### fixed:
- Ensure colored diff in `edit_file` displays proper indentation (#29)


## 0.3.1 (2026-01-28)

### new:
- N/A

### changed
- N/A

### fixed:
- Fix `edit_file` but with trailing new lines (#28)



## 0.3.0 (2026-01-28)

### new:
- Support for prompt-caching Anthropic models (#26)

### changed
- change default compaction threshold to 75% (#27)

### fixed:
- Make `edit_file` more robust (#25)


## 0.2.1 (2026-01-27)

### new:
- N/A

### changed
- N/A

### fixed:
- Refine `edit_file` to mitigate edit fails (#23)
- Ensure TODO tasks are tracked in session (#24)

## 0.2.0 (2026-01-26)

### new:
- Added `read_lines` tool (#21)
- Added `todo` tools (#22)
- Added `ask_user` tool (#22)

### changed
- N/A

### fixed:
- N/A


## 0.1.6 (2026-01-22)

### new:
- N/A

### changed
- Added `--require-permission-for-all` (#20)

### fixed:
- N/A


## 0.1.5 (2026-01-21)

### new:
- N/A

### changed
- N/A

### fixed:
- Ensure `web_search` and `web_fetch` tools require permission by default


## 0.1.4 (2026-01-21)

### new:
- N/A

### changed
- Added `PATCHPAL_ALLOW_SUDO` environment variable.
- Enhanced README.md security documentation with clearer warning for
  `PATCHPAL_REQUIRE_PERMISSION` environment variable

### fixed:
- N/A


## 0.1.3 (2026-01-20)

### new:
- N/A

### changed
- N/A

### fixed:
- Added `--version` argument to CLI
- Added `boto3` as dependency


## 0.1.2 (2026-01-20)

### new:
- N/A

### changed
- N/A

### fixed:
- Fix Ollama support (925fb47840c777ed53224fa450ea33b52ba3cb5d)


## 0.1.1 (2026-01-20)

### new:
- N/A

### changed
- N/A

### fixed:
- Increase `PATCHPAL_MAX_OPERATIONS` default


## 0.1.0 (2026-01-20)

### new:
- first release

### changed
- N/A

### fixed:
- N/A
