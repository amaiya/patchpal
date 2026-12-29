#!/usr/bin/env python3
"""Schedule reminders and unattended PatchPal agent jobs with cron, or start one now (Linux).

    schedule.py add ID (--cron EXPR | --at "YYYY-MM-DD HH:MM") --repo PATH
                       (--remind TEXT | --prompt TEXT | --prompt-file FILE) [options]
    schedule.py start ID --repo PATH (--prompt TEXT | --prompt-file FILE) [options]
    schedule.py list
    schedule.py stop ID       # end a running agent job
    schedule.py remove ID
    schedule.py run ID        # what cron calls; run it by hand to test a job now

Reminders append a dated entry to the repo's log file (its worklog if it has one) and show a
desktop notification. Agent jobs run `patchpal-autopilot` inside `patchpal-sandbox` with the
network restricted to the model's API, and the agent records its result in the log file.
Scheduled agent jobs notify when they fail; started jobs notify when they finish either way.

Job state lives in ~/.patchpal/schedule (or $PATCHPAL_SCHEDULE_DIR). Each job's folder is
mounted read-only into its container at /job, so a job's agent can't rewrite its prompt.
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
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve()
MARK = "# patchpal-schedule:"
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}$")
CRON_RE = re.compile(
    r"^(@(hourly|daily|weekly|monthly|yearly|annually)|[A-Za-z0-9*,/-]+( [A-Za-z0-9*,/-]+){4})$"
)
WORKLOG_NAMES = ("WORKLOG.md", "CLAW.md")
DEFAULT_LOG = "SCHEDULED.md"
WSL_POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
# (max autopilot iterations, timeout in minutes) for scheduled and started agent jobs
SCHEDULED_LIMITS = (3, 60)
STARTED_LIMITS = (10, 120)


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
            "cron and ~/.patchpal is read-only. Jobs must be set up on the host: run "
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


# --- job files -----------------------------------------------------------------------------


def load_job(job_id: str) -> dict:
    path = state_dir() / job_id / "job.json"
    if not ID_RE.match(job_id) or not path.is_file():
        die(f"no such job: {job_id}")
    return json.loads(path.read_text(encoding="utf-8"))


def save_job(job: dict) -> None:
    path = state_dir() / job["id"] / "job.json"
    path.write_text(json.dumps(job, indent=2) + "\n", encoding="utf-8")


def all_jobs() -> list[dict]:
    if not state_dir().is_dir():
        return []
    return [
        json.loads(p.read_text(encoding="utf-8")) for p in sorted(state_dir().glob("*/job.json"))
    ]


def is_running(job_id: str) -> bool:
    """A job is running while its `run` process holds the job's lock."""
    lock_path = state_dir() / job_id / "lock"
    if not lock_path.exists():
        return False
    with open(lock_path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(lock, fcntl.LOCK_UN)
    return False


def agent_running_in(repo: str, except_id: str) -> str | None:
    """ID of another agent job running in this repo, if any (they'd edit the same files)."""
    for job in all_jobs():
        if job["id"] != except_id and job.get("kind") == "agent" and job["repo"] == repo:
            if is_running(job["id"]):
                return job["id"]
    return None


# --- add / start ---------------------------------------------------------------------------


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
    for name in WORKLOG_NAMES:
        if (repo / name).is_file():
            return name
    return DEFAULT_LOG


def agent_prompt(job_id: str, task: str, log_file: str, started: bool) -> str:
    rules = f" Follow the rules in `{log_file}`." if log_file in WORKLOG_NAMES else ""
    what = "background job" if started else "scheduled job"
    return f"""{task.strip()}

---
This is the {what} "{job_id}". It runs unattended: nobody is watching and nobody can
answer questions, so don't ask any; make reasonable choices and say what you assumed.{rules}
When you're done, append a dated entry to the end of `{log_file}` (create it if it doesn't
exist), headed `### YYYY-MM-DD HH:MM: {job_id}`, saying what you did and what you found.
Then end your reply with COMPLETE.
"""


def new_job(args) -> tuple[dict, Path]:
    """Validate the options shared by add and start; return the job dict and its folder."""
    require_host()
    if not ID_RE.match(args.id):
        die("ID must be lowercase letters, digits and dashes (e.g. daily-issues)")
    repo = Path(args.repo).expanduser().resolve()
    if not repo.is_dir():
        die(f"repo not found: {repo}")
    log_file = args.log_file or default_log_file(repo)
    if Path(log_file).is_absolute() or ".." in Path(log_file).parts:
        die("--log-file must be a path inside the repo, relative to it")
    job_dir = state_dir() / args.id
    if job_dir.exists():
        if not args.replace:
            die(f"job {args.id} already exists (use --replace, or remove it first)")
        if is_running(args.id):
            die(f"job {args.id} is running; stop it first")
    job = {
        "id": args.id,
        "repo": str(repo),
        "log_file": log_file,
        "created": dt.datetime.now().isoformat(timespec="minutes"),
        "path_env": os.environ.get("PATH", "/usr/bin:/bin"),
        "notify": not args.no_notify,
    }
    return job, job_dir


def add_agent_fields(job: dict, args, started: bool) -> str:
    """Fill in an agent job's settings; return the task text."""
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
    env_file = Path(args.env_file).expanduser() if args.env_file else state_dir() / ".env"
    max_iterations, timeout = STARTED_LIMITS if started else SCHEDULED_LIMITS
    job.update(
        kind="agent",
        sandbox=sandbox,
        model=args.model or os.environ.get("PATCHPAL_MODEL"),
        env_file=str(env_file.resolve()) if env_file.is_file() else None,
        restrict_network=not args.open_network,
        allow_urls=args.allow_url,
        max_iterations=args.max_iterations or max_iterations,
        timeout_minutes=args.timeout or timeout,
    )
    if args.env_file and not job["env_file"]:
        die(f"env file not found: {env_file}")
    if not job["env_file"] and not started:
        print(
            f"warning: no env file ({env_file}). Cron jobs don't see your shell's API "
            "keys; put them there (chmod 600) or pass --env-file.",
            file=sys.stderr,
        )
    return task


def write_job_files(job: dict, job_dir: Path, task: str | None, started: bool) -> None:
    job_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(state_dir(), 0o700)
    for stale in ("stopped", "agent.pid"):
        (job_dir / stale).unlink(missing_ok=True)
    if task is not None:
        prompt = agent_prompt(job["id"], task, job["log_file"], started)
        (job_dir / "prompt.md").write_text(prompt, encoding="utf-8")
    save_job(job)


def cmd_add(args) -> None:
    job, job_dir = new_job(args)
    cron, once = parse_schedule(args)
    job.update(cron=cron, once=once)
    task = None
    if args.remind is not None:
        job["kind"] = "reminder"
        job["text"] = args.remind
        job["notify_cmd"] = shlex.split(args.notify_cmd) if args.notify_cmd else None
    else:
        task = add_agent_fields(job, args, started=False)

    line = (
        f"{cron} {shlex.quote(sys.executable)} {shlex.quote(str(SCRIPT))} run {args.id} "
        f">> {shlex.quote(str(job_dir / 'runs.log'))} 2>&1 {MARK}{args.id}"
    )
    if "%" in line or "\n" in line:  # cron treats % as a newline
        die("paths must not contain '%' or newlines")

    write_job_files(job, job_dir, task, started=False)
    write_crontab(without_job(read_crontab(), args.id) + [line])

    print(f"Scheduled {job['kind']} {args.id}: {cron}{' (once)' if once else ''}")
    print(f"  repo:     {job['repo']}")
    print(f"  results:  {Path(job['repo']) / job['log_file']}")
    print(f"  log:      {job_dir / 'runs.log'}")
    print(f"  job dir:  {job_dir}")
    if task is not None:
        print(f"  prompt:   {job_dir / 'prompt.md'}")


def cmd_start(args) -> None:
    job, job_dir = new_job(args)
    busy = agent_running_in(job["repo"], args.id)
    if busy:
        die(f"job {busy} is already running in {job['repo']}; wait for it or stop it first")
    job.update(cron=None, once=True, started=True, notify_success=True)
    task = add_agent_fields(job, args, started=True)
    write_job_files(job, job_dir, task, started=True)
    # With --replace, the ID may still have a crontab entry from an earlier `add`
    if args.replace:
        lines = read_crontab()
        if without_job(lines, args.id) != lines:
            write_crontab(without_job(lines, args.id))

    with open(job_dir / "runs.log", "a") as log:
        proc = subprocess.Popen(
            [sys.executable, str(SCRIPT), "run", args.id],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,  # keeps running after this command and its terminal exit
        )
    print(f"Started agent job {args.id} (pid {proc.pid})")
    print(f"  repo:     {job['repo']}")
    print(f"  results:  {Path(job['repo']) / job['log_file']}")
    print(f"  log:      {job_dir / 'runs.log'}")
    print(f"  limits:   {job['max_iterations']} iterations, {job['timeout_minutes']} minutes")
    notify = "when it finishes" if job["notify"] else "off"
    print(f"  notify:   {notify}")


# --- list / stop / remove ------------------------------------------------------------------


def cmd_list(args) -> None:
    require_host()
    installed = {line.rsplit(MARK, 1)[1] for line in read_crontab() if MARK in line}
    jobs = all_jobs()
    if not jobs and not installed:
        print("No jobs.")
        return
    seen = set()
    for job in jobs:
        seen.add(job["id"])
        what = job.get("text") if job["kind"] == "reminder" else "agent job"
        if is_running(job["id"]):
            status = "  [running]"
        elif job.get("started"):
            status = "  [done]" if job.get("last_run") else "  [starting]"
        elif job["id"] in installed:
            status = ""
        elif job.get("once") and job.get("last_run"):
            status = "  [done]"
        else:
            status = "  [NOT IN CRONTAB]"
        last = job.get("last_run")
        last = f"  last: {last} {job.get('last_status', '')}" if last else ""
        if job.get("started"):
            when = f"started {job['created'].replace('T', ' ')}"
        else:
            when = job["cron"] + (" (once)" if job.get("once") else "")
        print(f"{job['id']}: {when}  {job['kind']}  {job['repo']}{status}{last}")
        print(f"    {what}")
    for job_id in sorted(installed - seen):
        print(f"{job_id}: in crontab but has no job folder (remove it)")


def cmd_stop(args) -> None:
    require_host()
    load_job(args.id)
    job_dir = state_dir() / args.id
    if not is_running(args.id):
        die(f"job {args.id} isn't running")
    pid_file = job_dir / "agent.pid"
    if not pid_file.exists():
        die(f"job {args.id} is just starting; try again in a few seconds")
    pgid = int(pid_file.read_text().strip())
    (job_dir / "stopped").touch()
    stop_job(job_dir, pgid)
    for _ in range(20):
        if not is_running(args.id):
            print(f"Stopped {args.id}")
            return
        time.sleep(0.5)
    die(f"job {args.id} didn't stop; check `podman ps` and {job_dir / 'runs.log'}")


def cmd_remove(args) -> None:
    require_host()
    if ID_RE.match(args.id) and is_running(args.id):
        die(f"job {args.id} is running; stop it first")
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


# --- run (called by cron, or by start) ----------------------------------------------------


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


def job_containers(job_dir: Path) -> tuple[str | None, list[str]]:
    """The container runtime and the IDs of running containers that mount this job's folder."""
    runtime = shutil.which("podman") or shutil.which("docker")
    if not runtime:
        return None, []
    ids = subprocess.run([runtime, "ps", "-q"], capture_output=True, text=True).stdout.split()
    found = []
    for cid in ids:
        r = subprocess.run(
            [runtime, "inspect", "--format", "{{range .Mounts}}{{.Source}}\n{{end}}", cid],
            capture_output=True,
            text=True,
        )
        if str(job_dir) in r.stdout.splitlines():
            found.append(cid)
    return runtime, found


def stop_job(job_dir: Path, pgid: int | None) -> None:
    """Stop a job's container, then its patchpal-sandbox process group.

    Signalling patchpal-sandbox isn't enough on its own: Podman passes SIGTERM to the
    container's PID 1, which ignores it, so the container (and the agent in it) would keep
    running after the client was killed. `podman stop` sends SIGTERM, then SIGKILL.
    """
    runtime, containers = job_containers(job_dir)
    if containers:
        subprocess.run([runtime, "stop", "-t", "10", *containers], capture_output=True)
    if pgid is None:
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
        for _ in range(20):
            os.killpg(pgid, 0)  # raises once the group is gone
            time.sleep(0.5)
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def run_agent(job: dict, job_dir: Path) -> int:
    cmd = [job["sandbox"]]
    if job.get("env_file"):
        cmd += ["--env-file", job["env_file"]]
    if job.get("restrict_network", True):
        cmd.append("--restrict-network")
        for url in job.get("allow_urls") or []:
            cmd += ["--allow-url", url]
    cmd += ["-v", f"{job_dir}:/job:ro", "--", "autopilot", "--prompt-file", "/job/prompt.md"]
    cmd += ["--max-iterations", str(job.get("max_iterations", SCHEDULED_LIMITS[0]))]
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
    pid_file = job_dir / "agent.pid"
    pid_file.write_text(str(proc.pid))  # for `stop`; the group ID equals this PID
    try:
        return proc.wait(timeout=job.get("timeout_minutes", SCHEDULED_LIMITS[1]) * 60)
    except subprocess.TimeoutExpired:
        stop_job(job_dir, proc.pid)
        proc.wait()
        return 124
    finally:
        pid_file.unlink(missing_ok=True)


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
            busy = agent_running_in(job["repo"], args.id)
            if busy:
                print(f"skipped: job {busy} is running in the same repo")
                if job.get("started"):  # otherwise `list` would show it as starting forever
                    job.update(last_run=now, last_status=f"skipped ({busy} was running)")
                    save_job(job)
                return
            (job_dir / "stopped").unlink(missing_ok=True)
            code = run_agent(job, job_dir)
            if (job_dir / "stopped").exists():
                status = "stopped"
            elif code == 0:
                status = "ok"
            else:
                status = "timed out" if code == 124 else f"failed (exit {code})"
            results = Path(job["repo"]) / job["log_file"]
            if status == "stopped":
                append_entry(job, f"{now}: {args.id} stopped", f"Job {args.id} was stopped.")
            elif code != 0:
                append_entry(
                    job,
                    f"{now}: {args.id} FAILED",
                    f"The job {args.id} {status}. Its output is in `{job_dir / 'runs.log'}`.",
                )
                if notify:
                    err = desktop_notify(
                        f"PatchPal: {args.id} {status}",
                        f"The job {args.id} {status} (started {now}). See {results}.",
                        path_env,
                    )
                    print(f"desktop notification: {err or 'shown'}")
            elif notify and job.get("notify_success"):
                err = desktop_notify(
                    f"PatchPal: {args.id} done",
                    f"The job {args.id} (started {now}) has finished. See {results}.",
                    path_env,
                )
                print(f"desktop notification: {err or 'shown'}")
        print(f"status: {status}")

    job.update(last_run=now, last_status=status)
    save_job(job)
    if job.get("once") and not job.get("started"):
        write_crontab(without_job(read_crontab(), args.id))
        print("one-off job: removed from crontab (its folder is kept; `remove` deletes it)")


# --- CLI ----------------------------------------------------------------------------------


def add_common_options(p: argparse.ArgumentParser) -> None:
    p.add_argument("id", help="short name, e.g. daily-issues")
    p.add_argument("--repo", default=".", help="repo the job works in (default: current dir)")
    p.add_argument(
        "--log-file", help="results file, relative to the repo (default: worklog or SCHEDULED.md)"
    )
    p.add_argument("--replace", action="store_true", help="overwrite a job with the same ID")


def add_agent_options(p: argparse.ArgumentParser, limits: tuple[int, int]) -> None:
    p.add_argument("--model", help="agent jobs: LiteLLM model (default: $PATCHPAL_MODEL)")
    p.add_argument("--env-file", help="agent jobs: API keys etc. (default: <state dir>/.env)")
    p.add_argument("--allow-url", action="append", default=[], help="agent jobs: extra URL")
    p.add_argument(
        "--open-network", action="store_true", help="agent jobs: don't restrict the network"
    )
    p.add_argument("--max-iterations", type=int, help=f"agent jobs (default: {limits[0]})")
    p.add_argument("--timeout", type=int, help=f"agent jobs: minutes (default: {limits[1]})")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)

    a = sub.add_parser("add", help="schedule a reminder or agent job")
    add_common_options(a)
    when = a.add_mutually_exclusive_group(required=True)
    when.add_argument("--cron", help="5-field cron expression in local time, or @daily etc.")
    when.add_argument("--at", help='one-off, local time: "YYYY-MM-DD HH:MM"')
    what = a.add_mutually_exclusive_group(required=True)
    what.add_argument("--remind", help="reminder text (no agent runs)")
    what.add_argument("--prompt", help="task for the agent")
    what.add_argument("--prompt-file", help="file holding the task for the agent")
    a.add_argument(
        "--no-notify",
        action="store_true",
        help="no desktop notification (by default reminders always notify, agent jobs on failure)",
    )
    a.add_argument("--notify-cmd", help="reminders: also run this, with the text as last argument")
    add_agent_options(a, SCHEDULED_LIMITS)
    a.set_defaults(func=cmd_add)

    s = sub.add_parser("start", help="start an agent job now, in the background")
    add_common_options(s)
    task = s.add_mutually_exclusive_group(required=True)
    task.add_argument("--prompt", help="task for the agent")
    task.add_argument("--prompt-file", help="file holding the task for the agent")
    s.add_argument(
        "--no-notify", action="store_true", help="no desktop notification when it finishes"
    )
    add_agent_options(s, STARTED_LIMITS)
    s.set_defaults(func=cmd_start)

    sub.add_parser("list", help="list jobs").set_defaults(func=cmd_list)
    for name, func, help_text in (
        ("stop", cmd_stop, "stop a running agent job"),
        ("remove", cmd_remove, "remove a job"),
        ("run", cmd_run, "run a job now, in the foreground (cron calls this)"),
    ):
        c = sub.add_parser(name, help=help_text)
        c.add_argument("id")
        c.set_defaults(func=func)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
