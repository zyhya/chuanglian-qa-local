"""Small TCP gateway allowing rolling platform releases without dropping work."""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
from ipaddress import IPv4Address
from pathlib import Path


async def read_route(path: Path) -> int | None:
    try:
        value = json.loads(await asyncio.to_thread(path.read_text, encoding="utf-8"))
        port = int(value.get("port", 0))
        return port if 0 < port < 65536 else None
    except (OSError, ValueError, TypeError):
        return None


async def pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, OSError, asyncio.CancelledError):
        pass
    finally:
        try:
            writer.write_eof()
        except (AttributeError, OSError, RuntimeError):
            pass


async def close(writer: asyncio.StreamWriter) -> None:
    writer.close()
    try:
        await writer.wait_closed()
    except (ConnectionError, OSError):
        pass


async def handle(route_path: Path, client_reader: asyncio.StreamReader,
                 client_writer: asyncio.StreamWriter) -> None:
    upstream_writer = None
    try:
        port = await read_route(route_path)
        if port is None:
            return
        upstream_reader, upstream_writer = await asyncio.open_connection("127.0.0.1", port)
        await asyncio.gather(
            pipe(client_reader, upstream_writer),
            pipe(upstream_reader, client_writer),
        )
    except (ConnectionError, OSError):
        pass
    finally:
        if upstream_writer is not None:
            await close(upstream_writer)
        await close(client_writer)


async def serve(lan_ip: IPv4Address | None, port: int, route_path: Path) -> None:
    hosts = ["127.0.0.1"] + ([str(lan_ip)] if lan_ip else [])
    servers = [
        await asyncio.start_server(
            lambda reader, writer: handle(route_path, reader, writer),
            host, port, reuse_address=True,
        )
        for host in hosts
    ]
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stopped.set)
        except NotImplementedError:
            pass
    try:
        await stopped.wait()
    finally:
        for server in servers:
            server.close()
        await asyncio.gather(*(server.wait_closed() for server in servers), return_exceptions=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route", required=True, type=Path)
    parser.add_argument("--lan-ip", type=IPv4Address)
    parser.add_argument("--port", type=int, default=5186)
    args = parser.parse_args()
    asyncio.run(serve(args.lan_ip, args.port, args.route.resolve()))


if __name__ == "__main__":
    main()
