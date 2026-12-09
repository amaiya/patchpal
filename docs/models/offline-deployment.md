# Air-Gapped and Offline Environments

For environments without internet access (air-gapped, offline, or restricted networks), use a local model and set these environment variables:

```bash
# Recommended settings for air-gapped environments
export LITELLM_LOCAL_MODEL_COST_MAP=True  # Stop LiteLLM from fetching its model data from GitHub (all versions)
export LITELLM_OFFLINE_MODE=true      # Same, plus other LiteLLM downloads (newer LiteLLM versions only)
export PATCHPAL_ENABLE_WEB=false      # Remove web_search and web_fetch tools
export PATCHPAL_CONTEXT_LIMIT=131072  # Match your server's context window (e.g., vLLM's --max-model-len)

# Local vLLM server
export HOSTED_VLLM_API_BASE=http://localhost:8000
export HOSTED_VLLM_API_KEY=token-abc123
patchpal --model hosted_vllm/openai/gpt-oss-120b
```

What each setting does:

- **`LITELLM_LOCAL_MODEL_COST_MAP=True`**: By default, LiteLLM downloads its model price and context window data from GitHub when it's imported. Without network access, this attempt fails and LiteLLM falls back to its bundled copy, but startup can be delayed by a long time. This setting makes LiteLLM use the bundled copy right away. It works in all LiteLLM versions. In older versions (e.g., 1.76–1.79), any non-empty value turns it on, even `False`, so unset it to turn it off.
- **`LITELLM_OFFLINE_MODE=true`**: In newer LiteLLM versions, this also stops other downloads LiteLLM makes on its own, such as tokenizers. Older versions (e.g., 1.76–1.79) don't support it and ignore it, so set both variables.
- **`PATCHPAL_ENABLE_WEB=false`**: Removes `web_search` and `web_fetch` from the available tools.
- **`PATCHPAL_CONTEXT_LIMIT`**: Optional, but recommended. Local servers set their own context window, which PatchPal can't detect. Without this setting, PatchPal uses its built-in table or a 128K default, which may not match your server. This lookup is done locally and never needs network access.

With these settings and a local model (vLLM, Ollama, LM Studio, etc.), PatchPal makes no network requests except to your model server. Token counting uses a character-based estimate, so no tokenizer files need to be downloaded.

## Viewing Help
```bash
patchpal --help
```

## Maximum Security Mode

For maximum security and control, you can require permission for **all** operations including read operations:

```bash
patchpal --require-permission-for-all
```

When enabled, the agent will prompt for permission before:
- **Read operations**: `read_file`, `read_lines`, `code_structure`, `get_repo_map`
- **Write operations**: `edit_file`, `write_file` (always require permission)
- **Shell commands**: `run_shell` (always requires permission)
- **Web operations**: `web_search`, `web_fetch` (always require permission)

**Granular session permissions:**
When you grant permission for read operations, you can choose to grant it for:
- **This specific operation only** (option 1)
- **This specific file/pattern for the session** (option 2) - e.g., grant permission to read `config.py` for the session, but still prompt for other files
- **Cancel the operation** (option 3)

This provides fine-grained control over what the agent can access during the session.

**Use cases:**
- Working with highly sensitive codebases
- Security audits where every operation must be reviewed
- Training/demonstration purposes where you want to see exactly what the agent does
- Untrusted environments where you want complete control

**Example session:**
```bash
$ patchpal --require-permission-for-all
================================================================================
PatchPal - AI coding and automation assistant
================================================================================

Using model: anthropic/claude-sonnet-4-5
🔒 Permission required for ALL operations (including reads)

You: Read config.py and database.py

================================================================================
Read File
--------------------------------------------------------------------------------
   Read: config.py
--------------------------------------------------------------------------------

Do you want to proceed?
  1. Yes
  2. Yes, and don't ask again this session for 'config.py'
  3. No, and tell me what to do differently

Choice [1-3]: 2

# Agent reads config.py, then prompts for database.py

================================================================================
Read File
--------------------------------------------------------------------------------
   Read: database.py
--------------------------------------------------------------------------------

Do you want to proceed?
  1. Yes
  2. Yes, and don't ask again this session for 'database.py'
  3. No, and tell me what to do differently

Choice [1-3]: 1

# Agent reads database.py, but will prompt again if it tries to read it later
# Won't prompt again for config.py since you chose option 2
```

**Note:** This mode is separate from and overrides `PATCHPAL_REQUIRE_PERMISSION=false`. Even if you've disabled the standard permission system, `--require-permission-for-all` will still prompt for all operations.
