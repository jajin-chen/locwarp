"""
LocWarp 一鍵啟動器
雙擊此檔案即可啟動 LocWarp
"""

import subprocess
import sys
import os
import time
import shutil
import json
import tempfile
import hashlib
from contextlib import contextmanager
from http.client import HTTPException
import webbrowser
import urllib.request
import socket
import signal
import uuid

# 路徑設定
ROOT = os.path.dirname(os.path.abspath(__file__))
BACKEND = os.path.join(ROOT, "backend")
FRONTEND = os.path.join(ROOT, "frontend")

BACKEND_PORT = 8777
FRONTEND_PORT = 5173
FRONTEND_FALLBACK_PORT = 3001
FRONTEND_FALLBACK_SCAN_LIMIT = 20

procs = []
backend_proc = None
_stop_handle = None


def _stop_event_name():
    key = hashlib.sha256(os.path.normcase(os.path.realpath(ROOT)).encode()).hexdigest()[:16]
    return f"Local\\LocWarpStop-{key}"


def _event_api():
    import ctypes
    from ctypes import wintypes

    api = ctypes.WinDLL("kernel32", use_last_error=True)
    api.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    api.CreateEventW.restype = wintypes.HANDLE
    api.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
    api.OpenEventW.restype = wintypes.HANDLE
    for name in ("SetEvent", "ResetEvent", "CloseHandle"):
        getattr(api, name).argtypes = [wintypes.HANDLE]
        getattr(api, name).restype = wintypes.BOOL
    api.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    api.WaitForSingleObject.restype = wintypes.DWORD
    return api


@contextmanager
def stop_control():
    """Expose a workspace-specific stop signal, independent of the console window."""
    global _stop_handle
    if os.name != "nt":
        yield
        return
    import ctypes

    api = _event_api()
    handle = api.CreateEventW(None, True, False, _stop_event_name())
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if not api.ResetEvent(handle):
            raise ctypes.WinError(ctypes.get_last_error())
        _stop_handle = handle
        yield
    finally:
        _stop_handle = None
        api.CloseHandle(handle)


def request_stop():
    if os.name != "nt":
        return False
    import ctypes

    api = _event_api()
    handle = api.OpenEventW(0x0002, False, _stop_event_name())  # EVENT_MODIFY_STATE
    if not handle:
        error = ctypes.get_last_error()
        if error == 2:
            return False
        raise ctypes.WinError(error)
    try:
        if not api.SetEvent(handle):
            raise ctypes.WinError(ctypes.get_last_error())
        return True
    finally:
        api.CloseHandle(handle)


def stop_requested():
    if _stop_handle is None:
        return False
    result = _event_api().WaitForSingleObject(_stop_handle, 0)
    if result not in (0, 258):  # WAIT_OBJECT_0, WAIT_TIMEOUT
        raise OSError("無法讀取 LocWarp 停止訊號")
    return result == 0


@contextmanager
def launcher_lock(path=None):
    """Keep simultaneous launchers from starting or stopping each other's services."""
    if path is None:
        key = hashlib.sha256(os.path.normcase(os.path.realpath(ROOT)).encode()).hexdigest()[:16]
        path = os.path.join(tempfile.gettempdir(), f"locwarp-{key}.lock")
    with open(path, "a+b") as lock_file:
        if os.fstat(lock_file.fileno()).st_size == 0:
            lock_file.write(b"\0")
            lock_file.flush()
        lock_file.seek(0)
        if os.name == "nt":
            import msvcrt

            lock = lambda: msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            unlock = lambda: msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            lock = lambda: fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            unlock = lambda: fcntl.flock(lock_file, fcntl.LOCK_UN)
        try:
            lock()
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            lock_file.seek(0)
            unlock()


def print_banner():
    print()
    print("  ╔══════════════════════════════════════════╗")
    print("  ║   LocWarp — iOS 虛擬定位模擬器 v0.1     ║")
    print("  ╚══════════════════════════════════════════╝")
    print()


def check_tool(name, hint):
    if shutil.which(name):
        print(f"  [✓] 已找到 {name}")
        return True
    else:
        print(f"  [✗] 找不到 {name}，請先安裝：{hint}")
        return False


def is_port_open(port):
    """檢查 port 是否有服務在監聽"""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=1):
            return True
    except (ConnectionRefusedError, OSError, TimeoutError):
        return False


def can_bind_port(port):
    """Check wildcard IPv4 binding, including Windows port reservations."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if os.name == "nt":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("0.0.0.0", port))
        return True
    except OSError:
        return False


def choose_frontend_port():
    """Choose a usable frontend port, including Windows-reserved-port fallback."""
    candidates = [
        FRONTEND_PORT,
        *range(
            FRONTEND_FALLBACK_PORT,
            FRONTEND_FALLBACK_PORT + FRONTEND_FALLBACK_SCAN_LIMIT,
        ),
    ]
    for port in candidates:
        if can_bind_port(port):
            return port
    return None


def read_local_service(port, path="/"):
    """Probe local HTTP without sending loopback traffic through proxy settings."""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{port}{path}", timeout=1) as response:
            return response.read(65536).decode("utf-8")
    except (OSError, ValueError, UnicodeError, HTTPException):
        return None


def find_existing_instance():
    """Reuse an existing app only when both its API and frontend identify LocWarp."""
    try:
        identity = json.loads(read_local_service(BACKEND_PORT) or "null")
    except ValueError:
        return None
    if not isinstance(identity, dict):
        return None
    if identity.get("name") != "LocWarp" or identity.get("status") != "running":
        return None
    candidates = [
        FRONTEND_PORT,
        *range(FRONTEND_FALLBACK_PORT, FRONTEND_FALLBACK_PORT + FRONTEND_FALLBACK_SCAN_LIMIT),
    ]
    for port in candidates:
        html = read_local_service(port)
        if html and "<title>LocWarp</title>" in html and "/@vite/client" in html:
            return f"http://localhost:{port}"
    return None


def open_existing_instance():
    url = find_existing_instance()
    if url is None:
        return False
    print(f"  LocWarp 已在執行，開啟既有畫面：{url}")
    webbrowser.open(url)
    return True


def get_vite_command(port):
    """Build a command for the project's local Vite CLI without npx shims."""
    node_executable = shutil.which("node")
    if node_executable is None:
        raise RuntimeError("找不到 Node.js，無法啟動前端")

    vite_cli = os.path.join(FRONTEND, "node_modules", "vite", "bin", "vite.js")
    if not os.path.isfile(vite_cli):
        raise RuntimeError("找不到本機 Vite，請先安裝前端依賴")

    return [
        node_executable,
        vite_cli,
        "--host",
        "--port",
        str(port),
        "--strictPort",
    ]


def is_service_ready(port, launch_id, service):
    """Verify this launch over HTTP, including Windows venv redirector children."""
    if not launch_id:
        return False
    try:
        identity = json.loads(read_local_service(port, "/__locwarp_ready__") or "null")
    except ValueError:
        return False
    return (
        isinstance(identity, dict)
        and identity.get("name") == "LocWarp"
        and identity.get("service") == service
        and identity.get("launch_id") == launch_id
    )


def wait_for_port(
    port,
    label,
    timeout=60,
    process=None,
    watched_processes=(),
    launch_id=None,
    service="backend",
):
    print(f"      等待{label}啟動中", end="", flush=True)
    start = time.monotonic()
    while time.monotonic() - start < timeout:
        if stop_requested():
            print(" 已收到停止要求")
            return False
        if process is not None:
            return_code = process.poll()
            if return_code is not None:
                print(f" 失敗（程序已退出，exit code {return_code}）")
                return False
        for watched_label, watched_process in watched_processes:
            return_code = watched_process.poll()
            if return_code is not None:
                print(
                    f" 失敗（{watched_label}程序已退出，"
                    f"exit code {return_code}）"
                )
                return False
        try:
            ready = (
                is_service_ready(port, launch_id, service)
                if process is not None else is_port_open(port)
            )
        except RuntimeError as exc:
            print(f" 失敗（{exc}）")
            return False
        if ready:
            if process is not None and process.poll() is not None:
                continue
            print(" OK ✓")
            return True
        print(".", end="", flush=True)
        time.sleep(2)
    print(" 超時！")
    return False


def install_backend() -> bool:
    print("  [1/4] 檢查後端依賴...", end=" ", flush=True)
    req = os.path.join(BACKEND, "requirements.txt")
    with tempfile.TemporaryDirectory(prefix="locwarp-pip-") as temp_dir:
        report_path = os.path.join(temp_dir, "install-report.json")
        dry = subprocess.run(
            [
                sys.executable, "-m", "pip", "install", "-r", req,
                "--dry-run", "--report", report_path, "-q",
            ],
            cwd=BACKEND,
            capture_output=True,
            text=True,
        )
        if dry.returncode != 0:
            detail = "\n".join(
                stream.strip() for stream in (dry.stderr, dry.stdout) if stream.strip()
            )
            print("檢查失敗")
            if detail:
                print(f"      {detail[-2000:]}")
            return False

        try:
            with open(report_path, encoding="utf-8") as report_file:
                install_plan = json.load(report_file).get("install", [])
        except (OSError, json.JSONDecodeError) as exc:
            print(f"檢查失敗（無法讀取 pip 安裝報告：{exc}）")
            return False

    if not install_plan:
        print("已就緒 ✓")
        return True

    print("安裝中...")
    install = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-r", req, "-q"],
        cwd=BACKEND,
    )
    if install.returncode != 0:
        print(f"        失敗（pip exit code {install.returncode}）")
        return False
    print("        完成 ✓")
    return True


def install_frontend():
    print("  [2/4] 檢查前端依賴...", end=" ", flush=True)
    nm = os.path.join(FRONTEND, "node_modules")
    if os.path.isdir(nm):
        print("已就緒 ✓")
    else:
        print("安裝中...")
        subprocess.run(["npm", "install"], cwd=FRONTEND, shell=True)
        print("        完成 ✓")


def start_backend():
    global backend_proc
    print(f"  [3/4] 啟動後端服務 (port {BACKEND_PORT})...")

    if not can_bind_port(BACKEND_PORT):
        print(
            f"      Port {BACKEND_PORT} 已被其他服務使用或由 Windows 保留。\n"
            "      若 LocWarp 已在執行，請使用原本的視窗；否則請先關閉佔用服務再重試。"
        )
        return None

    launch_id = uuid.uuid4().hex
    p = subprocess.Popen(
        [sys.executable, "main.py"],
        cwd=BACKEND,
        env={**os.environ, "LOCWARP_LAUNCH_ID": launch_id},
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
    )
    procs.append(p)
    backend_proc = p
    if not wait_for_port(BACKEND_PORT, "後端", process=p, launch_id=launch_id):
        return None
    return p


def start_frontend(backend_process=None):
    global FRONTEND_PORT

    requested_port = FRONTEND_PORT
    print(f"  [4/4] 啟動前端服務 (port {requested_port})...")

    selected_port = choose_frontend_port()
    if selected_port is None:
        print("      找不到可用的前端 port（已檢查預設與 fallback 埠）")
        return None
    FRONTEND_PORT = selected_port
    if selected_port != requested_port:
        print(
            f"      Port {requested_port} 無法綁定，改用 port {selected_port}"
        )

    # 直接執行本機 Vite CLI，避免管理員環境找不到 npx.cmd。
    try:
        command = get_vite_command(FRONTEND_PORT)
    except RuntimeError as exc:
        print(f"      [錯誤] {exc}")
        return None

    # 用 --port 強制指定 port，避免 Vite 跳到其他 port。
    launch_id = uuid.uuid4().hex
    p = subprocess.Popen(
        command,
        cwd=FRONTEND,
        env={**os.environ, "LOCWARP_LAUNCH_ID": launch_id},
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
    )
    procs.append(p)
    watched_processes = (
        (("後端", backend_process),) if backend_process is not None else ()
    )
    if not wait_for_port(
        FRONTEND_PORT,
        "前端",
        process=p,
        watched_processes=watched_processes,
        launch_id=launch_id,
        service="frontend",
    ):
        return None
    return p


def _enter_pressed():
    """Consume one console key and report whether it was Enter."""
    if os.name == "nt":
        import msvcrt

        if not msvcrt.kbhit():
            return False
        return msvcrt.getwch() in ("\r", "\n")

    import select

    ready, _, _ = select.select([sys.stdin], [], [], 0)
    if not ready:
        return False
    return sys.stdin.readline() in ("\n", "\r\n", "")


def services_alive(backend_process, frontend_process=None):
    for label, process in (("後端", backend_process), ("前端", frontend_process)):
        if process is None:
            continue
        return_code = process.poll()
        if return_code is not None:
            print(f"\n  [錯誤] {label}服務意外停止（exit code {return_code}）；LocWarp 將關閉。")
            return False
    return True


def wait_for_shutdown(backend_process, frontend_process=None, poll_interval=0.25):
    """Wait for Enter while monitoring both owned services."""
    while True:
        if stop_requested():
            print("\n  已收到停止要求。")
            return True
        if not services_alive(backend_process, frontend_process):
            return False
        if _enter_pressed():
            return True
        time.sleep(poll_interval)


def cleanup():
    print("\n  正在關閉所有服務...")
    remaining = []
    for p in procs:
        try:
            if p.poll() is not None:
                continue
            if os.name == "nt" and p is backend_proc:
                p.send_signal(signal.CTRL_BREAK_EVENT)
                p.wait(timeout=15)
            else:
                p.terminate()
                p.wait(timeout=5)
        except Exception:
            try:
                p.kill()
                p.wait(timeout=5)
            except Exception as exc:
                if p.poll() is None:
                    remaining.append(p)
                    print(f"  [錯誤] 無法停止程序 PID {p.pid}：{exc}")
    procs[:] = remaining
    if remaining:
        print("  部分服務尚未停止，請關閉原本的 LocWarp 視窗後再試。")
    else:
        print("  已停止。再見！")


def check_admin():
    """Check if running with administrator privileges."""
    import ctypes
    try:
        return ctypes.windll.shell32.IsUserAnAdmin()
    except Exception:
        return False


def main():
    with launcher_lock() as acquired:
        if not acquired:
            if not open_existing_instance():
                print("  LocWarp 已在啟動或執行中，請使用原本的 LocWarp 視窗。")
            return 0
        with stop_control():
            try:
                return _main()
            finally:
                if procs:
                    cleanup()


def _main():
    os.system("title LocWarp")
    print_banner()
    if open_existing_instance():
        return 0

    # 檢查管理員權限 (iOS 17+ 需要)
    if os.name == "nt" and not check_admin():
        print("  [!] 未以系統管理員身份執行")
        print("      iOS 17+ 裝置需要管理員權限才能建立通道")
        print("      請右鍵 LocWarp.bat → 以系統管理員身份執行")
        print()

    # 檢查環境
    ok = True
    ok = check_tool("python", "https://www.python.org/downloads/") and ok
    ok = check_tool("node", "https://nodejs.org/") and ok
    ok = check_tool("npm", "隨 Node.js 一起安裝") and ok
    print()

    if not ok:
        input("  缺少必要工具，請安裝後重試。按 Enter 離開...")
        return 1

    # 安裝依賴
    if install_backend() is False:
        print("  [錯誤] 後端依賴安裝失敗，請查看上方錯誤訊息")
        input("  按 Enter 離開...")
        return 1
    print()
    install_frontend()
    print()
    if stop_requested():
        print("  已取消啟動。")
        return 0

    # 啟動服務
    backend_process = start_backend()
    if backend_process is None:
        if stop_requested():
            cleanup()
            return 0
        print("  [錯誤] 後端啟動失敗，請查看上方錯誤訊息")
        cleanup()
        input("  按 Enter 離開...")
        return 1
    print()

    frontend_process = start_frontend(backend_process)
    if frontend_process is None:
        if stop_requested():
            cleanup()
            return 0
        print("  [錯誤] 前端啟動失敗")
        cleanup()
        input("  按 Enter 離開...")
        return 1
    print()

    # 等待 Vite 完成首次編譯後再開瀏覽器
    time.sleep(2)
    if stop_requested():
        cleanup()
        return 0
    if not services_alive(backend_process, frontend_process):
        cleanup()
        return 1
    url = f"http://localhost:{FRONTEND_PORT}"
    webbrowser.open(url)

    print("  ╔══════════════════════════════════════════╗")
    print("  ║          LocWarp 已就緒！                ║")
    print("  ╠══════════════════════════════════════════╣")
    print(f"  ║  前端畫面:  http://localhost:{FRONTEND_PORT}        ║")
    print(f"  ║  後端 API:  http://localhost:{BACKEND_PORT}        ║")
    print(f"  ║  API 文件:  http://localhost:{BACKEND_PORT}/docs   ║")
    print("  ╠══════════════════════════════════════════╣")
    print("  ║  按 Enter 停止所有服務                   ║")
    print("  ╚══════════════════════════════════════════╝")
    print()

    clean_exit = wait_for_shutdown(backend_process, frontend_process)
    cleanup()
    return 0 if clean_exit else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(130)
