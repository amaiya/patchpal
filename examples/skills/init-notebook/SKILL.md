---
name: init-notebook
description: Turn a repo into an always-on assistant that continues where it left off across sessions. Creates a notebook file (NOTEBOOK.md by default; pass another name such as CLAW.md as the argument) holding the goal, current status, run log and decision log, plus the rules for keeping it current, and adds a short pointer to it in the instructions file the agent loads at startup (MEMORY.md, AGENTS.md or CLAUDE.md). Use when the user asks to set up a notebook, make the repo resumable, give the agent persistent working memory, or treat the repo as a long-running project or "claw".
---

# Initialize a Project Notebook

The context history starts empty in every session. Work can continue anyway if the agent keeps a **notebook**: one file that says what the goal is, where things stand, what was tried and why, and what comes next. Then a new session only has to read it to resume.

This skill creates that notebook and makes sure every future session reads it. It does not do the project's work.

**File name:** use the skill's argument if one was given (e.g. `CLAW.md`). Otherwise use `NOTEBOOK.md`. Below, `NOTEBOOK.md` means whichever name you chose. Put it in the repo root.

## 1. Look before writing

- Check whether the notebook file already exists. If it does, **don't overwrite it.** Compare it with the template in step 3, tell the user which sections or rules are missing, and add them only if the user agrees. Then go to step 4.
- Find the instructions files the agent loads at startup. PatchPal uses `MEMORY.md` in the repo root, or failing that `~/.patchpal/repos/<repo-name>/MEMORY.md`. If that file is missing or only contains the default template ("# Project Memory ... The agent reads this file at session start"), PatchPal falls back to `AGENTS.md`, then `CLAUDE.md`, in the repo root. Other agents read `AGENTS.md` (Codex and others) or `CLAUDE.md` (Claude Code). Note which of these exist and which have real content.
- Get oriented: read the `README.md`, list the top-level layout, and run `git status` and `git log --oneline -10` if it's a git repo. Note any existing docs that already act as notebooks (experiment logs, `TODO.md`, `docs/decisions/`, per-folder READMEs). Point to them rather than duplicating them.

## 2. Ask what you can't infer

Use `ask_user` once, with everything you need in one question. Skip anything the repo already answers.

- **Goal:** what this project is for and what "done" or "success" looks like.
- **Requirements and limits:** budget, deadlines, legal or ethical limits, things never to do.
- **Autonomy:** what the agent may do without asking (e.g. run long jobs, install packages, commit, push, spend money, contact people), and who commits and pushes.
- **Workstreams:** is this one effort, or several (experiments, ventures, sub-projects) that each need their own notebook?

If the user doesn't answer a question, write `TBD (ask the user)` in that section rather than guessing.

## 3. Create the notebook

Write `NOTEBOOK.md` from this template. Fill it in with what you learned. Delete the guidance in angle brackets. Keep the "How this notebook works" section as it is, apart from the project-specific rules.

````markdown
# Notebook

Working notebook for this repo, for AI agents and humans. Every agent session starts without memory of earlier ones; this file is how work continues. **Read all of it before doing anything else, and keep it current as you work.**

## How this notebook works

### Rules that must not be broken

1. **Keep the notebook current without being asked.** A new session must be able to continue from it alone. Update it as part of the work, not at the end:
   - **When you start a long run** (anything left running in the background or taking more than a few minutes): record what is running, the exact command, its output and log files, and how to check whether it has finished.
   - **After each result:** add an entry to the Log and update Resuming.
   - **When a direction changes** (an option is picked, paused or dropped): add a line to the Decision Log with the reason.
   - **When the user gives feedback or a new requirement:** record it under Requirements, with the date. Newer entries override older ones.
   - **Before you stop:** make sure Resuming says what's active, what's running, what's waiting on the user, what's uncommitted or unpushed, and the next step.
2. **Write the reason and the pass rule down before testing anything,** and don't redefine "pass" after seeing results.
3. **Record exactly what was run:** date, command, settings, output files, key numbers, verdict. "It worked" is not a record.
4. **Check before trusting the notebook.** At the start of a session, check that what it says is still true (`git status`, whether recorded runs are still running, whether their output files exist), and fix the notebook if it isn't.
5. **Don't re-propose what was already dropped** unless something has changed; say what changed.
<Project-specific rules from the user, e.g. legal limits, data that must not be committed, "tests stay offline". Delete this line if there are none.>

### Where things go

- **This file:** goal, requirements, current status, decisions, and the log of runs and results.
- **The instructions file (`AGENTS.md` / `MEMORY.md` / `CLAUDE.md`):** stable facts about the code (architecture, conventions, commands, gotchas) and the pointer to this file. It changes only when those change.
- <Existing docs that already hold part of the record, e.g. "Experiment details: `experiments/README.md`". Delete if none.>
- **Workstreams:** <If the project has several independent workstreams, each gets its own notebook at `<folder>/NOTEBOOK.md` with the same sections, and this file becomes the index: Goal, Requirements, a table of workstreams (name, status, path), Resuming, and the Decision Log for choosing between workstreams. A fact about one workstream goes in its notebook; a reason for choosing between workstreams goes here. Delete this item for a single-workstream project.>

### Keeping it readable

- Keep **Resuming** under about 15 lines. It's a summary, not a history.
- The Log is append-only, newest at the bottom. When this file passes about 500 lines, move older Log entries to `notebook/log-<YYYY>.md`, leave a one-line pointer here, and keep the Decision Log in this file.
- Use dates (YYYY-MM-DD) on every Log entry, decision and requirement.

## Goal

<One paragraph: what the project is for, and what success looks like.>

## Requirements

<As of YYYY-MM-DD: budget, deadlines, limits, what the agent may do without asking, who commits and pushes. Add newer feedback below with its date.>

## Resuming

- **Status:** <active | waiting on the user | paused | done>
- **Now:** <what is being worked on>
- **Running:** <none, or: command, started when, log file, how to check if it finished>
- **Waiting on the user:** <none, or what is needed>
- **Uncommitted / unpushed:** <none, or what>
- **Next:** <the next concrete step>

## Decision Log

- YYYY-MM-DD: Created this notebook. <Initial direction and why.>

## Log

### YYYY-MM-DD: Notebook created

<What exists so far: a short summary of the repo's state when the notebook was created.>
````

## 4. Point the startup files to it

A pointer only works if it is in a file that gets loaded, and an agent won't follow a link it isn't told to follow. So the pointer is an instruction, placed **at the top** of the file, right after the title:

```markdown
**Start here:** this repo's goal, status and history, and the rules for working here, live in `NOTEBOOK.md`. To continue, read it before doing anything else, and keep it current as you work.
```

Add it to each of these that applies:

- **`MEMORY.md`** (either location) if it exists with real content: PatchPal loads it and won't fall back to `AGENTS.md`.
- **`AGENTS.md`** if it exists.
- **`CLAUDE.md`** if it exists. Also add a line containing only `@NOTEBOOK.md` below the pointer, so Claude Code loads the notebook itself.
- If **none** of them has real content, create `AGENTS.md` in the repo root containing a title (`# AGENTS.md`) and the pointer. PatchPal and most other agents read it.

Don't add the pointer twice; check first. Don't move or rewrite the rest of an existing instructions file. If it contains status or history that belongs in the notebook (current task, what was tried), tell the user and suggest moving it rather than doing it yourself.

## 5. Reply

Tell the user:
- the files created or changed, and where the pointer went;
- anything left as `TBD`;
- that from now on, any session can just be told "continue" (or "resume"), and it will pick up from Resuming.

Don't commit unless the user asked you to.
