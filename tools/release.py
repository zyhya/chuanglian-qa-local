"""Build and serve the platform from an identified Git commit."""

import argparse
from contextlib import contextmanager
from datetime import datetime
import fcntl
from ipaddress import IPv4Address
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory, NamedTemporaryFile
import time
from urllib.request import build_opener, ProxyHandler
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
INTERNAL_PORT_OFFSET = 10
INTERNAL_PORT_COUNT = 100


class ReleaseError(Exception):
    pass


def resolve_commit(repository, revision):
    result = subprocess.run(
        ["git", "rev-parse", "--verify", "--end-of-options", revision + "^{commit}"],
        cwd=repository, capture_output=True, text=True,
    )
    commit = result.stdout.strip()
    if result.returncode or not COMMIT.fullmatch(commit):
        raise ReleaseError(f"找不到可发布的 Git 提交 {revision}")
    return commit


def write_json(path, value):
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as file:
        pending = Path(file.name)
        try:
            json.dump(value, file, ensure_ascii=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
            file.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


@contextmanager
def lock(directory, name):
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / name).open("a", encoding="utf-8") as file:
        try:
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ReleaseError("已有发布任务占用该目录") from None
        yield


def pid_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def terminate_pid(pid, timeout=20):
    if not pid_alive(pid):
        return
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)
    if pid_alive(pid):
        os.kill(pid, signal.SIGKILL)


def active_work(data):
    """Return active platform work without opening a writable database."""
    database = Path(data) / "platform.sqlite3"
    if not database.is_file():
        return []
    try:
        db = sqlite3.connect(f"file:{database}?mode=ro", uri=True, timeout=2)
    except sqlite3.Error as exc:
        raise ReleaseError(f"无法检查活动任务：{exc}") from exc
    try:
        tickets = [
            f"提测单#{row[0]}({row[1]})" for row in db.execute(
                "SELECT id,status FROM tickets WHERE status IN ('queued','running') OR lease IS NOT NULL ORDER BY id"
            )
        ]
        runs = [
            f"批次#{row[0]}(提测单#{row[1]},{row[2]})" for row in db.execute(
                "SELECT id,ticket_id,status FROM case_runs WHERE status IN ('queued','running') ORDER BY id"
            )
        ]
        return tickets + runs
    except sqlite3.Error as exc:
        raise ReleaseError(f"无法检查活动任务：{exc}") from exc
    finally:
        db.close()


def internal_port(port):
    start = port + INTERNAL_PORT_OFFSET if port + INTERNAL_PORT_OFFSET < 65536 else 1024
    for candidate in range(start, min(start + INTERNAL_PORT_COUNT, 65536)):
        try:
            with socket.create_server(("127.0.0.1", candidate)):
                return candidate
        except OSError:
            continue
    raise ReleaseError("没有可用的内部服务端口")


def read_json_file(path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def gateway_info(releases, port):
    info = read_json_file(releases / "gateway.json")
    if not isinstance(info, dict):
        return None
    pid = info.get("pid")
    if not isinstance(pid, int) or pid <= 0 or info.get("port") != port or not pid_alive(pid):
        return None
    return info


def spawn_gateway(releases, port, lan_ip):
    releases.mkdir(parents=True, exist_ok=True)
    log_path = releases / "gateway.log"
    command = [sys.executable, str(ROOT / "tools" / "gateway.py"), "--route", str(releases / "gateway-route.json"), "--port", str(port)]
    if lan_ip:
        command += ["--lan-ip", str(lan_ip)]
    log = log_path.open("ab")
    try:
        process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                   start_new_session=True, close_fds=True)
    finally:
        log.close()
    write_json(releases / "gateway.json", {
        "pid": process.pid, "port": port, "lanIp": str(lan_ip) if lan_ip else "",
        "route": str(releases / "gateway-route.json"),
    })
    return process


def spawn_backend(source, data, commit, port, *, lan_ip, status, drain, hold):
    env = os.environ.copy()
    env["CHUANGLIAN_DATA_DIR"] = str(data)
    env["CHUANGLIAN_RELEASE_COMMIT"] = commit
    env["CHUANGLIAN_RELEASE_PORT"] = str(port)
    env["CHUANGLIAN_RELEASE_STATUS"] = str(status)
    env["CHUANGLIAN_RELEASE_DRAIN"] = str(drain)
    env["CHUANGLIAN_RELEASE_HOLD"] = str(hold)
    env.pop("PYTHONPATH", None)
    env.pop("CHUANGLIAN_SKILL_PATH", None)
    if lan_ip:
        command = [str(python_at(source)), "-m", "backend.lan", str(lan_ip), "--port", str(port)]
    else:
        command = [str(python_at(source)), "-m", "uvicorn", "backend.app:app", "--host", "127.0.0.1", "--port", str(port)]
    log_dir = Path(data) / "releases" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log = (log_dir / f"backend-{port}.log").open("ab")
    try:
        return subprocess.Popen(command, cwd=source, env=env, stdin=subprocess.DEVNULL,
                                stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True, close_fds=True)
    finally:
        log.close()


def spawn_reaper(releases, pid, status, drain):
    command = [sys.executable, str(Path(__file__).resolve()), "reap", "--pid", str(pid),
               "--status", str(status), "--drain", str(drain)]
    log = (releases / "gateway.log").open("ab")
    try:
        return subprocess.Popen(command, cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                start_new_session=True, close_fds=True)
    finally:
        log.close()


def python_at(source):
    return source / ".venv" / "bin" / "python"


def prepared(source, commit):
    marker = source / "dist" / "release.json"
    return (
        marker.is_file()
        and json.loads(marker.read_text(encoding="utf-8")).get("commit") == commit
        and (source / "dist" / "index.html").is_file()
        and python_at(source).is_file()
    )


def export_source(repository, commit, source):
    with TemporaryDirectory(dir=source.parent) as temp:
        archive = Path(temp) / "source.tar"
        subprocess.run(
            ["git", "archive", "--format=tar", "-o", str(archive), commit],
            cwd=repository, check=True,
        )
        with tarfile.open(archive) as tar:
            tar.extractall(source, filter="data")
    changelog = source / "CHANGELOG.md"
    if not changelog.is_file() or not changelog.read_text(encoding="utf-8").strip():
        raise ReleaseError("发布提交缺少变更记录 CHANGELOG.md")


def build(repository, releases, commit):
    with lock(releases, f"build-{commit}.lock"):
        source = releases / commit
        if source.is_symlink():
            raise ReleaseError("发布目录必须是由工具创建的独立目录")
        if prepared(source, commit):
            return source
        if source.exists():
            # An interrupted build has no marker. It only contains a Git export
            # and generated dependencies for the same commit.
            shutil.rmtree(source)
        source.mkdir()
        try:
            export_source(repository, commit, source)
            subprocess.run([sys.executable, "-m", "venv", ".venv"], cwd=source, check=True)
            subprocess.run(
                [str(python_at(source)), "-m", "pip", "install", "-r", "requirements.txt"],
                cwd=source, check=True,
            )
            subprocess.run(["npm", "ci"], cwd=source / "frontend", check=True)
            subprocess.run(["npm", "run", "build"], cwd=source / "frontend", check=True)
            if not (source / "dist" / "index.html").is_file():
                raise ReleaseError("前端构建缺少 dist/index.html")
            write_json(source / "dist" / "release.json", {"commit": commit})
        except BaseException:
            shutil.rmtree(source)
            raise
    return source


def verify_service(addresses, source, commit, process=None):
    http = build_opener(ProxyHandler({}))
    index = (source / "dist" / "index.html").read_bytes()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process is not None and process.poll() is not None:
            raise ReleaseError("发布服务在校验完成前已退出")
        try:
            for address in addresses:
                with http.open(address + "/release.json", timeout=2) as reply:
                    if json.load(reply).get("commit") != commit:
                        raise ReleaseError(f"线上提交号与发布提交不一致 {address}")
                with http.open(address + "/", timeout=2) as reply:
                    if reply.read() != index:
                        raise ReleaseError(f"线上页面与发布构建不一致 {address}")
                with http.open(address + "/api/auth/session", timeout=2) as reply:
                    if "user" not in json.load(reply):
                        raise ReleaseError(f"发布服务的登录会话接口校验失败 {address}")
            return
        except OSError:
            time.sleep(0.25)
    raise ReleaseError("发布服务启动或访问校验超时")


def serve(releases, data, commit, lan_ip, port, *, publish):
    source = releases / commit
    if source.is_symlink() or not prepared(source, commit):
        raise ReleaseError(f"请先构建该提交 {commit}")
    hosts = ["127.0.0.1"]
    addresses = [f"http://127.0.0.1:{port}"]
    command = [str(python_at(source)), "-m", "uvicorn", "backend.app:app", "--host", "127.0.0.1"]
    if lan_ip:
        command = [str(python_at(source)), "-m", "backend.lan", str(lan_ip)]
        hosts.append(str(lan_ip))
        addresses.append(f"http://{lan_ip}:{port}")
    env = os.environ.copy()
    env["CHUANGLIAN_DATA_DIR"] = str(data)
    env.pop("PYTHONPATH", None)
    env.pop("CHUANGLIAN_SKILL_PATH", None)
    with lock(releases, "service.lock"):
        for host in hosts:
            try:
                with socket.create_server((host, port)):
                    pass
            except OSError as exc:
                raise ReleaseError(f"无法监听 {host}:{port}，请检查网卡及当前服务 {exc}") from exc
        child = subprocess.Popen(command + ["--port", str(port)], cwd=source, env=env)
        old_handler = signal.signal(signal.SIGTERM, lambda signum, frame: child.terminate())
        try:
            verify_service(addresses, source, commit, child)
            if publish:
                record = {
                    "commit": commit,
                    "published_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
                    "addresses": addresses,
                    "workspaces": ["team", "demo"],
                }
                with (releases / "history.jsonl").open("a", encoding="utf-8") as history:
                    history.write(json.dumps(record, ensure_ascii=False) + "\n")
                    history.flush()
                    os.fsync(history.fileno())
                write_json(releases / "current.json", record)
            print(f"发布版本已校验 {commit}", flush=True)
            return child.wait()
        except KeyboardInterrupt:
            return 130
        finally:
            signal.signal(signal.SIGTERM, old_handler)
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


def publish_record(releases, commit, addresses, *, active_port=None, gateway=False):
    record = {
        "commit": commit,
        "published_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(timespec="seconds"),
        "addresses": addresses,
        "workspaces": ["team", "demo"],
    }
    if active_port is not None:
        record.update(rolling=True, activePort=active_port, gateway=gateway)
    with (releases / "history.jsonl").open("a", encoding="utf-8") as history:
        history.write(json.dumps(record, ensure_ascii=False) + "\n")
        history.flush()
        os.fsync(history.fileno())
    write_json(releases / "current.json", record)


def rollout(repository, releases, data, commit, lan_ip, port):
    """Start a new backend, switch the stable gateway, then drain the old one."""
    source = releases / commit
    if source.is_symlink() or not prepared(source, commit):
        raise ReleaseError(f"请先构建该提交 {commit}")
    with lock(releases, "service.lock"):
        gateway = gateway_info(releases, port)
        route_path = releases / "gateway-route.json"
        old_route = read_json_file(route_path) if gateway else None
        hosts = ["127.0.0.1"] + ([str(lan_ip)] if lan_ip else [])
        addresses = [f"http://{host}:{port}" for host in hosts]
        if gateway is None:
            busy = active_work(data)
            if busy:
                raise ReleaseError("首次切换滚动网关前仍有活动任务，请等待结束后再发布：" + "、".join(busy[:6]))
            for host in hosts:
                try:
                    with socket.create_server((host, port)):
                        pass
                except OSError as exc:
                    raise ReleaseError(f"公网端口 {host}:{port} 尚未释放，无法启用滚动发布：{exc}") from exc
        active_port = internal_port(port)
        instances = releases / "instances"
        instances.mkdir(parents=True, exist_ok=True)
        status_path = instances / f"{active_port}.json"
        drain_path = instances / f"{active_port}.drain"
        hold_path = instances / f"{active_port}.hold"
        status_path.unlink(missing_ok=True)
        drain_path.unlink(missing_ok=True)
        hold_path.write_text(commit, encoding="utf-8")
        child = spawn_backend(
            source, data, commit, active_port, lan_ip=lan_ip,
            status=status_path, drain=drain_path, hold=hold_path,
        )
        try:
            verify_service([f"http://127.0.0.1:{active_port}"], source, commit, child)
        except BaseException:
            terminate_pid(child.pid)
            hold_path.unlink(missing_ok=True)
            raise

        if isinstance(old_route, dict) and old_route.get("drain"):
            Path(old_route["drain"]).write_text("drain\n", encoding="utf-8")
        new_route = {
            "port": active_port, "commit": commit, "pid": child.pid,
            "lanIp": str(lan_ip) if lan_ip else "",
            "status": str(status_path), "drain": str(drain_path), "hold": str(hold_path),
        }
        write_json(route_path, new_route)
        hold_path.unlink(missing_ok=True)
        gateway_process = None
        try:
            if gateway is None:
                gateway_process = spawn_gateway(releases, port, lan_ip)
                verify_service(addresses, source, commit, gateway_process)
            else:
                verify_service(addresses, source, commit)
        except BaseException:
            hold_path.write_text("rollback\n", encoding="utf-8")
            if isinstance(old_route, dict):
                write_json(route_path, old_route)
                old_drain = Path(old_route.get("drain", ""))
                if old_route.get("drain"):
                    old_drain.unlink(missing_ok=True)
            if gateway_process is not None:
                terminate_pid(gateway_process.pid)
            terminate_pid(child.pid)
            raise

        publish_record(releases, commit, addresses, active_port=active_port, gateway=True)
        if isinstance(old_route, dict) and old_route.get("pid") and old_route.get("status") and old_route.get("drain"):
            spawn_reaper(releases, old_route["pid"], old_route["status"], old_route["drain"])
        return {"commit": commit, "activePort": active_port, "pid": child.pid}


def reap(pid, status_path, drain_path, settle_seconds=4):
    """Stop a drained backend only after its active task count reaches zero."""
    zero_since = None
    while pid_alive(pid):
        info = read_json_file(status_path)
        if (
            Path(drain_path).exists() and isinstance(info, dict)
            and info.get("pid") == pid and info.get("draining") is True
            and info.get("active") == 0
        ):
            zero_since = zero_since or time.monotonic()
            if time.monotonic() - zero_since >= settle_seconds:
                terminate_pid(pid, timeout=30)
                return 0
        else:
            zero_since = None
        time.sleep(1)
    return 0


def port_number(value):
    port = int(value)
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("端口须在 1 到 65535 之间")
    return port


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    build_args = actions.add_parser("build", help="从 Git 提交独立构建")
    build_args.add_argument("revision")
    serve_args = actions.add_parser("serve", help="启动已构建的提交，或重启上次记录的版本")
    serve_args.add_argument("revision", nargs="?")
    serve_args.add_argument("--lan-ip", type=IPv4Address)
    serve_args.add_argument("--port", type=port_number, default=5186)
    roll_args = actions.add_parser("roll", help="滚动发布：切换网关流量并等待旧版本任务排空")
    roll_args.add_argument("revision")
    roll_args.add_argument("--lan-ip", type=IPv4Address)
    roll_args.add_argument("--port", type=port_number, default=5186)
    reap_args = actions.add_parser("reap", help=argparse.SUPPRESS)
    reap_args.add_argument("--pid", type=int, required=True)
    reap_args.add_argument("--status", type=Path, required=True)
    reap_args.add_argument("--drain", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "reap":
        return reap(args.pid, args.status, args.drain)
    data = Path(os.environ.get("CHUANGLIAN_DATA_DIR") or ROOT / ".runtime").resolve()
    releases = data / "releases"
    try:
        if args.revision:
            commit = resolve_commit(ROOT, args.revision)
        else:
            current = releases / "current.json"
            if not current.is_file():
                raise ReleaseError("尚无已发布版本。请先提交、构建，再指定提交号启动。")
            commit = json.loads(current.read_text(encoding="utf-8")).get("commit", "")
            if not COMMIT.fullmatch(commit):
                raise ReleaseError("当前发布记录的提交号无效")
        if args.action == "build":
            build(ROOT, releases, commit)
            print(f"发布构建完成 {commit}", flush=True)
            return 0
        if args.lan_ip and (args.lan_ip.is_unspecified or args.lan_ip.is_loopback or args.lan_ip.is_multicast):
            raise ReleaseError("请指定本机局域网网卡的 IPv4 地址")
        if args.action == "roll":
            result = rollout(ROOT, releases, data, commit, args.lan_ip, args.port)
            print(f"滚动发布完成 {result['commit']}，当前后端端口 {result['activePort']}", flush=True)
            return 0
        return serve(releases, data, commit, args.lan_ip, args.port, publish=bool(args.revision))
    except (OSError, ValueError, subprocess.CalledProcessError, ReleaseError) as exc:
        print(f"发布失败 {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
