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
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory, NamedTemporaryFile
import time
from urllib.request import build_opener, ProxyHandler
from zoneinfo import ZoneInfo


ROOT = Path(__file__).resolve().parents[1]
COMMIT = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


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


def verify_service(addresses, source, commit, process):
    http = build_opener(ProxyHandler({}))
    index = (source / "dist" / "index.html").read_bytes()
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if process.poll() is not None:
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
    args = parser.parse_args()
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
        return serve(releases, data, commit, args.lan_ip, args.port, publish=bool(args.revision))
    except (OSError, ValueError, subprocess.CalledProcessError, ReleaseError) as exc:
        print(f"发布失败 {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
