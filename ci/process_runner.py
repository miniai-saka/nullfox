# SPDX-License-Identifier: MIT
"""Timestamped build logs with bounded execution and process-tree cleanup."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import subprocess
import threading
import time


class BuildCommandError(RuntimeError):
    pass


def process_tree(pid):
    """Return process names and resource counters, never arguments or environments."""
    try:
        if os.name == 'nt':
            command = (
                '[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new(); '
                'Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,'
                'Name,WorkingSetSize,KernelModeTime,UserModeTime,ReadTransferCount,'
                'WriteTransferCount | ConvertTo-Json -Compress'
            )
            result = subprocess.run(['powershell', '-NoProfile', '-NonInteractive', '-Command', command],
                                    capture_output=True, text=True, encoding='utf-8', errors='replace',
                                    timeout=8, creationflags=subprocess.CREATE_NO_WINDOW)
            rows = json.loads(result.stdout)
            rows = rows if isinstance(rows, list) else [rows]
            entries = [{
                'pid': int(row['ProcessId']), 'parent': int(row['ParentProcessId']), 'name': row['Name'],
                'rss_mib': round(int(row.get('WorkingSetSize') or 0) / 1024**2, 1),
                'cpu_s': round((int(row.get('KernelModeTime') or 0) + int(row.get('UserModeTime') or 0)) / 10**7, 1),
                'read_mib': round(int(row.get('ReadTransferCount') or 0) / 1024**2, 1),
                'write_mib': round(int(row.get('WriteTransferCount') or 0) / 1024**2, 1),
            } for row in rows]
        else:
            result = subprocess.run(['ps', '-eo', 'pid=,ppid=,comm=,time=,rss='],
                                    capture_output=True, text=True, timeout=5)
            entries = []
            for line in result.stdout.splitlines():
                fields = line.split()
                if len(fields) != 5:
                    continue
                entries.append({'pid': int(fields[0]), 'parent': int(fields[1]), 'name': fields[2],
                                'cpu': fields[3], 'rss_mib': round(int(fields[4]) / 1024, 1)})
        selected = {pid}
        while True:
            expanded = selected | {entry['pid'] for entry in entries if entry['parent'] in selected}
            if expanded == selected:
                break
            selected = expanded
        return [entry for entry in entries if entry['pid'] in selected][:16]
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return [{'pid': pid, 'resource_snapshot': 'unavailable'}]


def terminate_tree(process):
    if process.poll() is not None:
        return
    if os.name == 'nt':
        try:
            subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            process.kill()
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=15)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def run_logged(command, *, label, cwd, env, log_dir, timeout_s, idle_timeout_s,
               heartbeat_s=30, snapshots=True):
    log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    last_output = [started]
    lock = threading.Lock()
    stopped = threading.Event()
    log_path = log_dir / f'{label}.log'
    summary_path = log_dir / f'{label}.json'
    child_env = dict(env)
    child_env.update(PYTHONUNBUFFERED='1', PYTHONIOENCODING='utf-8', GIT_TERMINAL_PROMPT='0')
    displayed = subprocess.list2cmdline([str(arg) for arg in command]) if os.name == 'nt' else shlex.join([str(arg) for arg in command])
    process = None
    reader = None
    reason = None
    with log_path.open('w', encoding='utf-8', buffering=1) as logfile:
        def emit(message):
            stamp = datetime.now(timezone.utc).isoformat(timespec='seconds')
            line = f'{stamp} [{label}] {message}'
            with lock:
                print(line, flush=True)
                logfile.write(line + '\n')

        emit(f'START cwd={cwd} timeout={timeout_s}s idle_timeout={idle_timeout_s}s')
        emit(f'COMMAND {displayed}')
        try:
            options = {'creationflags': subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW} if os.name == 'nt' else {'start_new_session': True}
            process = subprocess.Popen(command, cwd=cwd, env=child_env, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                       encoding='utf-8', errors='replace', bufsize=1, **options)

            def forward():
                try:
                    for line in process.stdout:
                        if stopped.is_set():
                            break
                        last_output[0] = time.monotonic()
                        emit(line.rstrip('\r\n'))
                except (OSError, ValueError):
                    pass

            reader = threading.Thread(target=forward, daemon=True)
            reader.start()
            next_heartbeat = started + heartbeat_s
            while process.poll() is None:
                now = time.monotonic()
                idle = now - last_output[0]
                if now - started >= timeout_s or idle >= idle_timeout_s:
                    reason = 'total timeout' if now - started >= timeout_s else 'no-output timeout'
                    emit(f'TIMEOUT {reason}; elapsed={now-started:.1f}s silent={idle:.1f}s')
                    if snapshots:
                        emit('PROCESS_TREE ' + json.dumps(process_tree(process.pid), ensure_ascii=True))
                    terminate_tree(process)
                    break
                if now >= next_heartbeat:
                    free = shutil.disk_usage(cwd).free / 1024**3
                    emit(f'HEARTBEAT pid={process.pid} elapsed={now-started:.1f}s silent={idle:.1f}s disk_free={free:.1f}GiB')
                    if snapshots:
                        emit('PROCESS_TREE ' + json.dumps(process_tree(process.pid), ensure_ascii=True))
                    next_heartbeat = time.monotonic() + heartbeat_s
                time.sleep(min(1, max(0.05, heartbeat_s / 4)))
            process.wait()
            reader.join(timeout=5)
            if reader.is_alive():
                emit('Reader pipe remained open after command exit')
            elapsed = time.monotonic() - started
            emit(f'END exit={process.returncode} elapsed={elapsed:.1f}s reason={reason or "completed"}')
            summary_path.write_text(json.dumps({'phase': label, 'exit_code': process.returncode,
                                               'elapsed_s': round(elapsed, 2), 'timeout': reason}, indent=2), encoding='utf-8')
            if reason or process.returncode:
                raise BuildCommandError(f'{label}: {reason or "exit " + str(process.returncode)}; see {log_path}')
        finally:
            if process is not None:
                terminate_tree(process)
            stopped.set()
            if reader is not None:
                reader.join(timeout=5)
            if process is not None and process.stdout is not None and (reader is None or not reader.is_alive()):
                process.stdout.close()
