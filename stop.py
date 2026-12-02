"""Stop this checkout's LocWarp even when its original console is unavailable."""

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import time

import psutil

import start

ROOT = Path(__file__).resolve().parent


def _path(path, cwd):
    return os.path.normcase(os.path.realpath(os.path.join(cwd, path)))


def process_role(process):
    """Match exact workspace entrypoints, never a port or a command substring."""
    name = process.name().lower()
    if not (name.startswith("python") or name in ("node", "node.exe")):
        return None
    args = process.cmdline()
    if len(args) < 2:
        return None
    cwd = process.cwd()
    backend = _path("backend", ROOT)
    if name.startswith("python"):
        arguments = args[1:]
        while arguments and arguments[0] in ("-u", "-B", "-E", "-I", "-s", "-S", "-O", "-OO"):
            arguments = arguments[1:]
        if not arguments:
            return None
        script = _path(arguments[0], cwd)
        if script == _path("start.py", ROOT):
            return "launcher"
        if script == _path("backend/main.py", ROOT):
            return "backend"
        if _path(cwd, ROOT) == backend and arguments[0] == "-m" and len(arguments) > 1:
            if arguments[1] == "uvicorn" and len(arguments) > 2 and arguments[2] == "main:app":
                return "backend"
            if arguments[1] == "core.userspace_worker":
                return "worker"
    elif (
        _path(cwd, ROOT) == _path("frontend", ROOT)
        and _path(args[1], cwd) == _path("frontend/node_modules/vite/bin/vite.js", ROOT)
    ):
        return "frontend"
    return None


@dataclass
class Target:
    process: psutil.Process
    role: str
    created: float


def discover_targets():
    targets, denied = [], []
    for process in psutil.process_iter(["pid", "name"]):
        if process.pid == os.getpid():
            continue
        name = (process.info["name"] or "").lower()
        if not (name.startswith("python") or name in ("node", "node.exe")):
            continue
        try:
            created = process.create_time()
            role = process_role(process)
            if role is not None:
                targets.append(Target(process, role, created))
        except psutil.NoSuchProcess:
            continue
        except psutil.AccessDenied:
            denied.append(process.pid)
    return targets, denied


def stop_target(target):
    process = target.process
    try:
        if not process.is_running() or process.create_time() != target.created:
            return True
        if process_role(process) != target.role:
            print(f"  [失敗] PID {process.pid} 身分已改變，略過。")
            return False
        print(f"  停止 {target.role}（PID {process.pid}）...")
        process.terminate()
        try:
            process.wait(timeout=5)
        except psutil.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        return True
    except psutil.NoSuchProcess:
        return True
    except psutil.Error as exc:
        print(f"  [失敗] 無法停止 PID {process.pid}：{exc}")
        return False


def main():
    print("  正在停止 LocWarp...")
    try:
        targets, denied = discover_targets()
        requested = start.request_stop()
        if requested:
            print("  已通知啟動器正常關閉，等待清理裝置與服務...")
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                targets, denied = discover_targets()
                if not targets:
                    break
                time.sleep(0.25)
        # Stop a verified old launcher first so it cannot spawn more services.
        if targets:
            print("  清理舊版或尚未退出的本專案程序...")
        success = True
        order = {"launcher": 0, "backend": 1, "worker": 2, "frontend": 3}
        for target in sorted(targets, key=lambda item: order[item.role]):
            if not stop_target(target):
                success = False
        remaining, denied = discover_targets()
        if remaining:
            print("  [失敗] 尚有 LocWarp 程序未停止：" + ", ".join(str(item.process.pid) for item in remaining))
            success = False
        # Protected legacy instances cannot be identified from an unelevated
        # Python console. A live LocWarp API must never be reported as stopped.
        identity = start.read_local_service(start.BACKEND_PORT)
        if identity:
            try:
                data = json.loads(identity)
            except ValueError:
                data = None
            if isinstance(data, dict) and data.get("name") == "LocWarp":
                print("  [失敗] LocWarp API 仍在執行。請雙擊 Stop_LocWarp.bat 並允許管理員權限。")
                success = False
        if denied:
            print("  [注意] 部分 Python/Node 程序無權讀取；請以 Stop_LocWarp.bat 執行以完整確認。")
            success = False
        if success:
            print("  LocWarp 已停止。" if targets or requested else "  沒有發現執行中的 LocWarp。")
        return 0 if success else 1
    except (OSError, psutil.Error) as exc:
        print(f"  [失敗] 無法確認 LocWarp 狀態：{exc}\n  請雙擊 Stop_LocWarp.bat 並允許管理員權限。")
        return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-pause", action="store_true", help="由批次檔處理暫停")
    options = parser.parse_args()
    code = main()
    if not options.no_pause:
        try:
            input("  按 Enter 離開...")
        except (EOFError, KeyboardInterrupt):
            pass
    raise SystemExit(code)
