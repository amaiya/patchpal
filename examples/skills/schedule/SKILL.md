---
name: schedule
description: Schedule reminders and recurring or one-off unattended PatchPal agent jobs on Linux with cron, e.g. "remind me at 3pm to push the branch", "every weekday at 9 summarize new issues into the notebook", "check the nightly build every hour", plus listing, testing and removing them. Agent jobs run patchpal-autopilot inside patchpal-sandbox with the network restricted. Results go to the repo's notebook (NOTEBOOK.md or CLAW.md) or SCHEDULED.md. Use when the user asks to schedule, remind, repeat, run something later or periodically, or to see or cancel scheduled tasks.
---

# Schedule

`scripts/schedule.py` (in this skill's folder) manages everything: crontab entries, job files and runs. Don't edit the crontab or job files by hand. Find the script at `~/.patchpal/skills/schedule/scripts/schedule.py` or `<repo>/.patchpal/skills/schedule/scripts/schedule.py`; run it with `--help` for all options.

## Before scheduling

- **Run on the host.** Inside a container such as `patchpal-sandbox` there is no cron and `~/.patchpal` is read-only, and the script refuses to run. This is deliberate: a sandboxed agent must not be able to create jobs that run on the host. If you are in a container, **don't look for a workaround** (another scheduler, a writable mount, a background loop). Give the user the exact `schedule.py` command to run in a terminal on the host. On the host, check that `crontab -l` works (an error saying there's no crontab yet is fine).
- **Agent jobs need** `patchpal-sandbox` and Podman or Docker. The script refuses to add one without them.
- **Agent jobs need API keys.** Cron doesn't see the user's shell environment. Keys go in `~/.patchpal/schedule/.env` (`KEY=value` lines, `chmod 600`) or a file passed with `--env-file`. **The user creates this file; never read or write it yourself.** If the script warns that there is no env file, tell the user.

## Pick the kind of job

- **Reminder** (`--remind TEXT`): no agent runs. A dated entry is appended to the results file. Use for "remind me to ...".
- **Agent job** (`--prompt TEXT` or `--prompt-file FILE`): an unattended agent does the task in the repo and records its result. Use when something must be checked, summarized or produced.

## Confirm, then add

Scheduled agent jobs run with **permission prompts off** (only the sandbox and network restriction contain them). Before running `add`, show the user, and get a yes for:
- the schedule in plain words and as cron (local time);
- the exact prompt, or the reminder text;
- the repo, the results file, and for agent jobs the model and any `--allow-url` hosts.

Write prompts for an agent that knows nothing else: say which files to read, what to check, and what counts as worth reporting. The script appends instructions telling the agent that nobody can answer questions and where to record its result.

```bash
S=~/.patchpal/skills/schedule/scripts/schedule.py
python "$S" add push-branch --at "2026-12-30 15:00" --remind "Push the feature branch"
python "$S" add standup --cron "0 9 * * 1-5" --remind "Post standup notes"
python "$S" add nightly-issues --cron "0 7 * * *" --repo . \
  --prompt "Read data/issues.md and summarize issues added since the last entry for nightly-issues in NOTEBOOK.md."
```

- **Schedule:** `--cron` (5 fields or `@daily`/`@hourly`/...) or `--at "YYYY-MM-DD HH:MM"` for a one-off, which removes itself from the crontab after it runs. There's no minimum interval, but keep agent jobs hourly or slower unless the user insists: each run costs model calls.
- **Results file:** defaults to `NOTEBOOK.md`, else `CLAW.md`, else `SCHEDULED.md` in the repo (found when the job is added). Override with `--log-file`.
- **Network:** agent jobs can reach only the model's API. Add hosts the task needs with `--allow-url https://host` (repeatable). `--open-network` removes the restriction; use it only if the user explicitly asks.
- **Desktop notifications** are on by default: reminders always notify, and agent jobs notify only when they fail (successful results go to the results file). On WSL this is a Windows pop-up that stays until dismissed, so it shows even when Windows notifications are turned off. On other Linux desktops it uses `notify-send` (package `libnotify-bin`). `--no-notify` turns them off. If a notification can't be shown, the reason is in `runs.log`.
- **Other channels:** for a reminder delivered somewhere else as well, set `--notify-cmd`; the reminder text is appended as the last argument. Email, Slack and similar need the user to supply the command and credentials. For agent jobs, a notify step can be part of the prompt only if `--allow-url` permits the host.
- **Limits:** `--max-iterations` (autopilot loops, default 3) and `--timeout` (minutes, default 60). An overlapping run is skipped.

## Test, list, remove

- **Test right away:** `python "$S" run ID` runs the job now, exactly as cron would. For agent jobs, ask the user first (it spends model calls), then check the results file and `~/.patchpal/schedule/ID/runs.log`.
- `python "$S" list` shows each job, its schedule, last run and status. `[NOT IN CRONTAB]` means the crontab entry was removed outside the script; `add --replace` restores it.
- `python "$S" remove ID` deletes the crontab entry and the job's folder.
- **To change a job,** `add` it again with `--replace` and the full new settings.

## If a run fails

The script appends a `FAILED` entry to the results file. Read `~/.patchpal/schedule/ID/runs.log`. Common causes:
- **Missing API key:** the env file wasn't set up.
- **Podman can't start under cron:** usually it needs `loginctl enable-linger $USER` (the user runs it).
- **The image isn't pulled yet:** run `patchpal-sandbox` once by hand.
- **A host the task needs is blocked:** add `--allow-url`.

## Reply

Say what was scheduled (in plain words and as cron), where results will appear, how to test it (`run ID`), and how to cancel it (`remove ID`). If the repo has a notebook, add a line to its Resuming or Log noting the job, so later sessions know it exists.
