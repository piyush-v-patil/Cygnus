"""Windows Task Scheduler integration (§16).

Registers `autoapply run --limit <schedule.limit>` at schedule.times with "Wake the computer to run this
task", run-only-when-logged-on (the browser window is visible) and a time
limit. A missed run (PC off) is not caught up: the ledger carries everything
to the next run.
"""
from __future__ import annotations

import subprocess
import sys

from .context import Context

TASK_NAME = "Cygnus AutoApply"


def _ps_quote(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def install_script(times: list[str], python: str | None, profile_dir: str | None, hours: int,
                   limit: int | None = None) -> str:
    python, before = program() if python is None else (python, "-m autoapply ")
    args = before + "run"
    if limit:
        args += f" --limit {int(limit)}"
    if profile_dir:
        args += f' --profile-dir "{profile_dir}"'
    triggers = ", ".join(f"(New-ScheduledTaskTrigger -Daily -At {_ps_quote(t)})" for t in times)
    return "\n".join([
        f"$action = New-ScheduledTaskAction -Execute {_ps_quote(python)} -Argument {_ps_quote(args)}",
        f"$triggers = @({triggers})",
        f"$settings = New-ScheduledTaskSettingsSet -WakeToRun -ExecutionTimeLimit (New-TimeSpan -Hours {hours})"
        " -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries",
        '$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\\$env:USERNAME" -LogonType Interactive',
        f"Register-ScheduledTask -TaskName {_ps_quote(TASK_NAME)} -Action $action -Trigger $triggers "
        "-Settings $settings -Principal $principal -Force | Out-Null",
        f"Write-Output 'Registered {TASK_NAME}'",
    ])


def program() -> tuple[str, str]:
    """What the task starts: (program, arguments before `run`). The installed app's launcher
    always starts the version in use, also after an update."""
    from .updates import install_root, launcher
    root = install_root()
    if root is None:
        return sys.executable, "-m autoapply "
    exe, *script = launcher(root)
    return exe, "".join(f'"{s}" ' for s in script)


def remove_script() -> str:
    return (f"Unregister-ScheduledTask -TaskName {_ps_quote(TASK_NAME)} -Confirm:$false -ErrorAction SilentlyContinue; "
            f"Write-Output 'Removed {TASK_NAME}'")


def installed() -> bool:
    r = subprocess.run(["schtasks", "/Query", "/TN", TASK_NAME], capture_output=True, timeout=60,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.returncode == 0


def show_script() -> str:
    return (f"$t = Get-ScheduledTask -TaskName {_ps_quote(TASK_NAME)} -ErrorAction SilentlyContinue; "
            "if (-not $t) { Write-Output 'Not installed' } else { "
            "$i = $t | Get-ScheduledTaskInfo; "
            "Write-Output ('State: ' + $t.State); Write-Output ('Next run: ' + $i.NextRunTime); "
            "Write-Output ('Last run: ' + $i.LastRunTime + ' (result ' + $i.LastTaskResult + ')'); "
            "Write-Output ('Wake to run: ' + $t.Settings.WakeToRun) }")


def _powershell(script: str) -> int:
    return subprocess.call(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script])


def run_schedule(action: str, ctx: Context) -> tuple[bool, str]:
    """install / remove / show from the review app: (worked, what to tell you)."""
    sched = ctx.profile.schedule
    if action == "install" and sched.mode == "manual":
        return False, "The schedule is off (Settings → Schedule). Pick once or twice a day first."
    if sys.platform != "win32":
        return False, "Task Scheduler is Windows-only; on this computer schedule `autoapply run` with cron or launchd."
    if action == "install":
        script = install_script(sched.times, None, str(ctx.paths.root), sched.time_limit_hours, sched.limit)
    elif action == "remove":
        script = remove_script()
    else:
        script = show_script()
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"PowerShell did not run ({type(e).__name__})."
    err = (r.stderr or "").strip().splitlines()
    out = (r.stdout or "").strip() or (err[0] if err else "")
    if action == "install" and r.returncode == 0:
        out = (f"Overnight fill is on: {', '.join(sched.times)} every day, up to "
               f"{sched.limit or 'all'} applications, waking the PC if it sleeps. Nothing is sent: "
               "you approve them here.")
    return r.returncode == 0, out or ""


def schedule_command(action: str, ctx: Context, profile_dir: str | None) -> int:
    sched = ctx.profile.schedule
    if action == "refresh":               # the installer, after the launcher moved: only a schedule that is there
        if sys.platform != "win32" or sched.mode == "manual" or not installed():
            return 0
        action = "install"
    if action == "install" and sched.mode == "manual":
        print("schedule.mode is manual - nothing to install. Set daily or twice_daily in profile.yaml.")
        return 0
    if action == "install":
        script = install_script(sched.times, None, profile_dir or str(ctx.paths.root),
                                sched.time_limit_hours, sched.limit)
    elif action == "remove":
        script = remove_script()
    else:
        script = show_script()
    if sys.platform != "win32":
        print("Task Scheduler is Windows-only. On this system, schedule `autoapply run` with cron/launchd.\n"
              "The PowerShell this command would run on Windows:\n")
        print(script)
        return 0 if action == "show" else 1
    return _powershell(script)
