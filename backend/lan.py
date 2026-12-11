"""Serve the team workspace on both loopback and a selected LAN interface."""

import argparse
import socket
from contextlib import ExitStack
from ipaddress import IPv4Address

import uvicorn

from .app import create_app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("address", type=IPv4Address, help="本机局域网网卡的 IPv4 地址")
    parser.add_argument("--port", type=int, default=5186, choices=range(1, 65536), metavar="PORT")
    args = parser.parse_args()
    if args.address.is_unspecified or args.address.is_loopback or args.address.is_multicast:
        parser.error("请指定本机局域网网卡的 IPv4 地址")
    lan_host = str(args.address)
    port = args.port
    with ExitStack() as stack:
        sockets = [
            stack.enter_context(socket.create_server((host, port)))
            for host in ("127.0.0.1", lan_host)
        ]
        server = uvicorn.Server(uvicorn.Config(create_app(lan_host=lan_host), port=port, timeout_graceful_shutdown=8))
        server.run(sockets=sockets)


if __name__ == "__main__":
    main()
