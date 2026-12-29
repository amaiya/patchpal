# Skills Examples

This directory contains example skills that demonstrate how to create reusable workflows for PatchPal.

## Documentation

For complete documentation on the skills system, see:

**[docs/features/skills.md](../../docs/features/skills.md)**

The documentation covers:
- Creating skills
- Skill file format
- Example skills
- Using skills (direct invocation and natural language)
- Skill priority
- Bundled resources
- Real-world skill ideas
- Skills vs. custom tools

## Example Skills in This Directory

### PatchPal-Created Skills

- **commit/** - Best practices for creating git commits
- **review/** - Comprehensive code review checklist
- **add-tests/** - Add comprehensive pytest tests with templates
- **init-notebook/** - Make a repo resumable across sessions: creates `NOTEBOOK.md` (or `/init-notebook CLAW.md`) with the goal, status, run and decision logs, and the rules for keeping them current, and points `MEMORY.md`/`AGENTS.md`/`CLAUDE.md` to it
- **schedule/** - Reminders, recurring or one-off unattended agent jobs on Linux with cron, and agent jobs started now in the background; agent jobs run in `patchpal-sandbox` with the network restricted, and results go to the repo's notebook; reminders, failed jobs and finished background jobs show a desktop notification (includes `scripts/schedule.py`)

### From Anthropic's Official Skills Repository

- **slack-gif-creator/** - Create animated GIFs for Slack (Apache 2.0, see ATTRIBUTION.md)
- **skill-creator/** - Guide for creating effective skills with bundled scripts (Apache 2.0, see ATTRIBUTION.md)
