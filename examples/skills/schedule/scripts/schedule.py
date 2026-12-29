#!/usr/bin/env python3
"""Schedule reminders and unattended PatchPal agent jobs with cron (Linux).

    schedule.py add ID (--cron EXPR | --at "YYYY-MM-DD HH:MM") --repo PATH
                       (--remind TEXT | --prompt TEXT | --prompt-file FILE) [options]
    schedule.py list
    schedule.py remove ID
    schedule.py run ID        # what cron calls; run it by hand to test a job now

Reminders append a dated entry to the repo's log file (its notebook if it has one) and can
run a notify command. Agent jobs run `patchpal-autopilot` inside `patchpal-sandbox` with the
network restricted to the model's API, and the agent records its result in the log file.

Job state lives in ~/.patchpal/schedule (or $PATCHPAL_SCHEDULE_DIR). Each job's folder is
mounted read-only into its container at /job, so a scheduled agent can't rewrite its prompt.
"""

import argparse
import base64
import datetime as dt
import fcntl
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve()
MARK = "# patchpal-schedule:"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
CRON_RE = re.compile(
    r"^(@(hourly|daily|weekly|monthly|yearly|annually)|[A-Za-z0-9*,/-]+( [A-Za-z0-9*,/-]+){4})$"
)
NOTEBOOK_NAMES = ("NOTEBOOK.md", "CLAW.md")
DEFAULT_LOG = "SCHEDULED.md"
WSL_POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"


def state_dir() -> Path:
    if os.environ.get("PATCHPAL_SCHEDULE_DIR"):
        return Path(os.environ["PATCHPAL_SCHEDULE_DIR"]).expanduser()
    return Path.home() / ".patchpal" / "schedule"


def crontab_cmd() -> list[str]:
    # Overridable so the script can be tested without touching the real crontab
    return shlex.split(os.environ.get("PATCHPAL_SCHEDULE_CRONTAB", "crontab"))


def die(msg: str) -> None:
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def in_container() -> bool:
    # Podman creates /run/.containerenv and Docker /.dockerenv in every container
    return os.path.exists("/run/.containerenv") or os.path.exists("/.dockerenv")


def require_host() -> None:
    if in_container():
        die(
            "this is running inside a container (e.g. patchpal-sandbox), where there is no "
            "cron and ~/.patchpal is read-only. Scheduling must be set up on the host: run "
            "the same command in a terminal outside the container."
        )


# --- crontab -----------------------------------------------------------------------------


def read_crontab() -> list[str]:
    try:
        r = subprocess.run(crontab_cmd() + ["-l"], capture_output=True, text=True)
    except FileNotFoundError:
        die("crontab not found (install cron, e.g. `sudo apt install cron`)")
    if r.returncode != 0:
        if "no crontab" in (r.stderr + r.stdout).lower():
            return []
        die(f"crontab -l failed: {r.stderr.strip()}")
    return r.stdout.splitlines()


def write_crontab(lines: list[str]) -> None:
    text = "\n".join(lines) + "\n" if lines else ""
    r = subprocess.run(crontab_cmd() + ["-"], input=text, capture_output=True, text=True)
    if r.returncode != 0:
        die(f"crontab - failed: {r.stderr.strip()}")


def without_job(lines: list[str], job_id: str) -> list[str]:
    return [line for line in lines if not line.endswith(f"{MARK}{job_id}")]


# --- add -----------------------------------------------------------------------------------


def parse_schedule(args) -> tuple[str, bool]:
    if args.at:
        try:
            when = dt.datetime.strptime(args.at, "%Y-%m-%d %H:%M")
        except ValueError:
            die('--at must look like "2026-12-30 15:00" (local time)')
        if when <= dt.datetime.now():
            die(f"--at {args.at} is in the past")
        return f"{when.minute} {when.hour} {when.day} {when.month} *", True
    expr = " ".join(args.cron.split())
    if not CRON_RE.match(expr):
        die(f"not a cron expression: {args.cron!r} (5 fields, e.g. '0 9 * * 1-5', or @daily)")
    return expr, False


def default_log_file(repo: Path) -> str:
    for name in NOTEBOOK_NAMES:
        if (repo / name).is_file():
            return name
    return DEFAULT_LOG


def agent_prompt(job_id: str, task: str, log_file: str, is_notebook: bool) -> str:
    rules = f" Follow the rules in `{log_file}`." if is_notebook else ""
    return f"""{task.strip()}

---
This is the scheduled job "{job_id}". It runs unattended: nobody is watching and nobody can
answer questions, so don't ask any; make reasonable choices and say what you assumed.{rules}
When you're done, append a dated entry to the end of `{log_file}` (create it if it doesn't
exist), headed `### YYYY-MM-DD HH:MM: {job_id}`, saying what you did and what you found.
Then end your reply with COMPLETE.
"""


def cmd_add(args) -> None:
    require_host()
    if not ID_RE.match(args.id):
        die("ID must be lowercase letters, digits and dashes (e.g. daily-issues)")
    repo = Path(args.repo).expanduser().resolve()
    if not repo.is_dir():
        die(f"repo not found: {repo}")
    cron, once = parse_schedule(args)

    log_file = args.log_file or default_log_file(repo)
    if Path(log_file).is_absolute() or ".." in Path(log_file).parts:
        die("--log-file must be a path inside the repo, relative to it")

    jobs = state_dir()
    job_dir = jobs / args.id
    if job_dir.exists() and not args.replace:
        die(f"job {args.id} already exists (use --replace, or remove it first)")

    job = {
        "id": args.id,
        "cron": cron,
        "once": once,
        "repo": str(repo),
        "log_file": log_file,
        "created": dt.datetime.now().isoformat(timespec="minutes"),
        "path_env": os.environ.get("PATH", "/usr/bin:/bin"),
        "notify": not args.no_notify,
    }

    if args.remind is not None:
        job["kind"] = "reminder"
        job["text"] = args.remind
        job["notify_cmd"] = shlex.split(args.notify_cmd) if args.notify_cmd else None
    else:
        sandbox = shutil.which("patchpal-sandbox")
        if not sandbox:
            die("patchpal-sandbox not found on PATH (pip install patchpal)")
        if not (shutil.which("podman") or shutil.which("docker")):
            die("patchpal-sandbox needs Podman or Docker")
        task = args.prompt
        if args.prompt_file:
            task = Path(args.prompt_file).expanduser().read_text(encoding="utf-8")
        if not task or not task.strip():
            die("the prompt is empty")
        env_file = Path(args.env_file).expanduser() if args.env_file else jobs / ".env"
        job.update(
            kind="agent",
            sandbox=sandbox,
            model=args.model or os.environ.get("PATCHPAL_MODEL"),
            env_file=str(env_file.resolve()) if env_file.is_file() else None,
            restrict_network=not args.open_network,
            allow_urls=args.allow_url,
            max_iterations=args.max_iterations,
            timeout_minutes=args.timeout,
        )
        if not job["env_file"]:
            print(
                f"warning: no env file ({env_file}). Cron jobs don't see your shell's API "
                "keys; put them there (chmod 600) or pass --env-file.",
                file=sys.stderr,
            )

    line = (
        f"{cron} {shlex.quote(sys.executable)} {shlex.quote(str(SCRIPT))} run {args.id} "
        f">> {shlex.quote(str(job_dir / 'runs.log'))} 2>&1 {MARK}{args.id}"
    )
    if "%" in line or "\n" in line:  # cron treats % as a newline
        die("paths must not contain '%' or newlines")

    job_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(jobs, 0o700)
    if job["kind"] == "agent":
        is_notebook = log_file in NOTEBOOK_NAMES
        prompt = agent_prompt(args.id, task, log_file, is_notebook)
        (job_dir / "prompt.md").write_text(prompt, encoding="utf-8")
    (job_dir / "job.json").write_text(json.dumps(job, indent=2) + "\n", encoding="utf-8")
    write_crontab(without_job(read_crontab(), args.id) + [line])

    print(f"Scheduled {job['kind']} {args.id}: {cron}{' (once)' if once else ''}")
    print(f"  repo:     {repo}")
    print(f"  results:  {repo / log_file}")
    print(f"  job dir:  {job_dir}")
    if job["kind"] == "agent":
        print(f"  prompt:   {job_dir / 'prompt.md'}")


# --- list / remove ------------------------------------------------------------------------


def load_job(job_id: str) -> dict:
    path = state_dir() / job_id / "job.json"
    if not ID_RE.match(job_id) or not path.is_file():
        die(f"no such job: {job_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def save_job(job: dict) -> None:
    path = state_dir() / job["id"] / "job.json"
    path.write_text(json.dumps(job, indent=2) + "\n", encoding="utf-8")


def cmd_list(args) -> None:
    require_host()
    installed = {line.rsplit(MARK, 1)[1] for line in read_crontab() if MARK in line}
    jobs = sorted(state_dir().glob("*/job.json")) if state_dir().is_dir() else []
    if not jobs and not installed:
        print("No scheduled jobs.")
        return
    seen = set()
    for path in jobs:
        job = json.loads(path.read_text(encoding="utf-8"))
        seen.add(job["id"])
        what = job.get("text") if job["kind"] == "reminder" else "agent job"
        if job["id"] in installed:
            status = ""
        elif job.get("once") and job.get("last_run"):
            status = "  [done]"
        else:
            status = "  [NOT IN CRONTAB]"
        last = job.get("last_run")
        last = f"  last: {last} {job.get('last_status', '')}" if last else ""
        once = " (once)" if job.get("once") else ""
        print(f"{job['id']}: {job['cron']}{once}  {job['kind']}  {job['repo']}{status}{last}")
        print(f"    {what}")
    for job_id in sorted(installed - seen):
        print(f"{job_id}: in crontab but has no job folder (remove it)")


def cmd_remove(args) -> None:
    require_host()
    lines = read_crontab()
    remaining = without_job(lines, args.id)
    if len(remaining) != len(lines):
        write_crontab(remaining)
    job_dir = state_dir() / args.id
    if ID_RE.match(args.id) and job_dir.is_dir():
        shutil.rmtree(job_dir)
    elif len(remaining) == len(lines):
        die(f"no such job: {args.id}")
    print(f"Removed {args.id}")


# --- run (called by cron) -----------------------------------------------------------------


def append_entry(job: dict, heading: str, body: str) -> Path:
    path = Path(job["repo"]) / job["log_file"]
    with open(path, "a", encoding="utf-8") as f:
        f.write(f"\n### {heading}\n\n{body.strip()}\n")
    return path


def is_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


def desktop_notify(title: str, message: str, path_env: str) -> str:
    """Show a desktop notification. Returns "" if it was shown, else the reason it wasn't.

    On WSL this opens a Windows pop-up that stays until dismissed (Windows toasts are
    dropped when notifications are turned off). Elsewhere it uses notify-send.
    """
    env = os.environ.copy()
    env["PATH"] = path_env
    cwd = None
    if is_wsl():
        ps = shutil.which("powershell.exe", path=path_env) or WSL_POWERSHELL
        if not os.path.exists(ps):
            return "powershell.exe not found"

        # The text goes in base64 so quotes and $(...) in it can't break the script
        def b64(s: str) -> str:
            return base64.b64encode(s.encode("utf-8")).decode("ascii")

        script = (
            "$d = { param($s) [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($s)) }\n"
            # 0 = no timeout; 4160 = information icon (64) + always on top (4096)
            f"(New-Object -ComObject WScript.Shell).Popup((& $d '{b64(message)}'), 0, "
            f"(& $d '{b64(title)}'), 4160) > $null\n"
        )
        encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        cmd = [ps, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
        cwd = "/mnt/c" if os.path.isdir("/mnt/c") else None  # Windows can't use a Linux cwd
    else:
        notify_send = shutil.which("notify-send", path=path_env)
        if not notify_send:
            return "notify-send not found (install libnotify-bin)"
        # Cron doesn't set the session bus address that notify-send needs
        env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{os.getuid()}/bus")
        cmd = [notify_send, "--", title, message]

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,  # a pop-up waiting for the user mustn't hold up the job
        )
    except OSError as e:
        return str(e)
    try:
        code = proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        return ""  # still open: the pop-up is waiting to be dismissed
    if code != 0:
        err = proc.stderr.read().decode("utf-8", errors="replace").strip()
        return f"exit {code}: {err[-300:]}"
    return ""


def run_agent(job: dict, job_dir: Path) -> int:
    cmd = [job["sandbox"]]
    if job.get("env_file"):
        cmd += ["--env-file", job["env_file"]]
    if job.get("restrict_network", True):
        cmd.append("--restrict-network")
        for url in job.get("allow_urls") or []:
            cmd += ["--allow-url", url]
    cmd += ["-v", f"{job_dir}:/job:ro", "--", "autopilot", "--prompt-file", "/job/prompt.md"]
    cmd += ["--max-iterations", str(job.get("max_iterations", 3))]
    if job.get("model"):
        cmd += ["--model", job["model"]]

    env = os.environ.copy()
    env["PATH"] = job.get("path_env") or env.get("PATH", "/usr/bin:/bin")
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")  # rootless Podman under cron
    env["PATCHPAL_AUTOPILOT_CONFIRMED"] = "true"

    print(f"$ {shlex.join(cmd)}", flush=True)
    proc = subprocess.Popen(
        cmd, cwd=job["repo"], env=env, stdin=subprocess.DEVNULL, start_new_session=True
    )
    try:
        return proc.wait(timeout=job.get("timeout_minutes", 60) * 60)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
        return 124


def cmd_run(args) -> None:
    job = load_job(args.id)
    job_dir = state_dir() / args.id
    now = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    print(f"=== {now} run {args.id}", flush=True)

    with open(job_dir / "lock", "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("skipped: the previous run is still going")
            return

        path_env = job.get("path_env") or os.environ.get("PATH", "/usr/bin:/bin")
        notify = job.get("notify", True)
        if job["kind"] == "reminder":
            path = append_entry(job, f"{now}: Reminder", job["text"])
            print(f"reminder written to {path}")
            status = "ok"
            if notify:
                err = desktop_notify("PatchPal reminder", job["text"], path_env)
                print(f"desktop notification: {err or 'shown'}")
            if job.get("notify_cmd"):
                r = subprocess.run(job["notify_cmd"] + [job["text"]], timeout=60)
                status = "ok" if r.returncode == 0 else f"notify failed ({r.returncode})"
        else:
            code = run_agent(job, job_dir)
            status = (
                "ok" if code == 0 else ("timed out" if code == 124 else f"failed (exit {code})")
            )
            if code != 0:
                append_entry(
                    job,
                    f"{now}: {args.id} FAILED",
                    f"The scheduled job {args.id} {status}. Its output is in "
                    f"`{job_dir / 'runs.log'}`.",
                )
                if notify:
                    err = desktop_notify(
                        f"PatchPal: {args.id} {status}",
                        f"The scheduled job {args.id} {status} at {now}. "
                        f"See {Path(job['repo']) / job['log_file']}.",
                        path_env,
                    )
                    print(f"desktop notification: {err or 'shown'}")
        print(f"status: {status}")

    job.update(last_run=now, last_status=status)
    save_job(job)
    if job.get("once"):
        write_crontab(without_job(read_crontab(), args.id))
        print("one-off job: removed from crontab (its folder is kept; `remove` deletes it)")


# --- CLI ----------------------------------------------------------------------------------


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)

    a = sub.add_parser("add", help="schedule a reminder or agent job")
    a.add_argument("id", help="short name, e.g. daily-issues")
    when = a.add_mutually_exclusive_group(required=True)
    when.add_argument("--cron", help="5-field cron expression in local time, or @daily etc.")
    when.add_argument("--at", help='one-off, local time: "YYYY-MM-DD HH:MM"')
    a.add_argument("--repo", default=".", help="repo the job works in (default: current dir)")
    what = a.add_mutually_exclusive_group(required=True)
    what.add_argument("--remind", help="reminder text (no agent runs)")
    what.add_argument("--prompt", help="task for the agent")
    what.add_argument("--prompt-file", help="file holding the task for the agent")
    a.add_argument(
        "--log-file", help="results file, relative to the repo (default: notebook or SCHEDULED.md)"
    )
    a.add_argument(
        "--no-notify",
        action="store_true",
        help="no desktop notification (by default reminders always notify, agent jobs on failure)",
    )
    a.add_argument("--notify-cmd", help="reminders: also run this, with the text as last argument")
    a.add_argument("--model", help="agent jobs: LiteLLM model (default: $PATCHPAL_MODEL)")
    a.add_argument("--env-file", help="agent jobs: API keys etc. (default: <state dir>/.env)")
    a.add_argument("--allow-url", action="append", default=[], help="agent jobs: extra URL")
    a.add_argument(
        "--open-network", action="store_true", help="agent jobs: don't restrict the network"
    )
    a.add_argument("--max-iterations", type=int, default=3, help="agent jobs (default: 3)")
    a.add_argument("--timeout", type=int, default=60, help="agent jobs: minutes (default: 60)")
    a.add_argument("--replace", action="store_true", help="overwrite a job with the same ID")
    a.set_defaults(func=cmd_add)

    sub.add_parser("list", help="list jobs").set_defaults(func=cmd_list)
    r = sub.add_parser("remove", help="remove a job")
    r.add_argument("id")
    r.set_defaults(func=cmd_remove)
    n = sub.add_parser("run", help="run a job now (cron calls this)")
    n.add_argument("id")
    n.set_defaults(func=cmd_run)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
