# Interactive Usage

Simply run the `patchpal` command and type your requests interactively:

```bash
$ patchpal
 ╔═══════════════════════════════════════════════════════════╗
 ║  PatchPal - AI Coding and Automation Assistant 🤖    ║
 ╚═══════════════════════════════════════════════════════════╝

Using model: anthropic/claude-sonnet-5-5

Type 'exit' to quit or '/help' to see available commands.

You: Add type hints and basic logging to my_module.py
```

The agent will process your request and show you the results. You can continue with follow-up tasks or type `exit` to quit.

## Interactive Features

- **Path Autocompletion**: Press `Tab` while typing file paths to see suggestions (e.g., `./src/mo` + Tab → `./src/models.py`)
- **Skill Autocompletion**: Type `/` followed by Tab to see available skills (e.g., `/comm` + Tab → `/commit`)
- **Command History**: Use ↑ (up arrow) and ↓ (down arrow) to navigate through previous commands within the current session
- **Line Breaks**: End a line with `\` and press `Enter`, or press `Esc` then `Enter`. To use `Shift+Enter`, see [Shift+Enter for line breaks](#shiftenter-for-line-breaks) below.
- **Interrupt Agent**: Press `Ctrl-C` during agent execution to stop the current task without exiting PatchPal
- **Exit**: Type `exit`, `quit`, or press `Ctrl-C` at the prompt to exit PatchPal

## Shift+Enter for Line Breaks

If you'd rather not change your terminal settings, end a line with `\` and press `Enter`, or press `Esc` then `Enter`.

To use `Shift+Enter`, set your terminal to send `Esc` + `Enter` (`\x1b\r`) for it. Most terminals send the same keystroke for `Shift+Enter` as for `Enter`, so PatchPal can't tell them apart without this setting. It works in WSL2 too.

**VS Code** (`keybindings.json`):

```json
{
  "key": "shift+enter",
  "command": "workbench.action.terminal.sendSequence",
  "args": { "text": "\u001b\r" },
  "when": "terminalFocus"
}
```

**Windows Terminal** (`settings.json`, in `actions`):

```json
{ "command": { "action": "sendInput", "input": "\u001b\r" }, "keys": "shift+enter" }
```

**iTerm2**: Settings → Profiles → Keys → Key Mappings → `+`. Press `Shift+Return`, choose **Send Hex Code**, and enter `0x1b 0x0d`.

**kitty** (`kitty.conf`):

```
map shift+enter send_text all \x1b\r
```

**WezTerm** (`wezterm.lua`):

```lua
keys = {
  { key = "Enter", mods = "SHIFT", action = wezterm.action.SendString("\x1b\r") },
}
```

**Alacritty** (`alacritty.toml`):

```toml
[[keyboard.bindings]]
key = "Enter"
mods = "Shift"
chars = "\u001b\r"
```
