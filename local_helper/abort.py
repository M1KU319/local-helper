"""停止一轮回答：马上断开正在等的 HTTP 请求（本地模型、云端），之后的步骤一查就停。

秘书网关在入口的后台线程里跑，请求是同步的 httpx。点停止时 fire()：对这一轮所有还开着的连接 shutdown，
阻塞在读上的请求马上报错返回（macOS 上 close 叫不醒另一个线程里的 recv，shutdown 叫得醒）。
连接靠 httpcore 的 trace 拿到：请求带 extensions={"trace": abort.trace(state)}，建好 TCP（或 TLS）连接时登记它的 socket。
所以用它的客户端都带 Connection: close：每个请求都新建连接（复用的连接不会再报一次“连上了”），本地模型在局域网里多 1 毫秒。
"""

from __future__ import annotations

import socket
import threading


class Cancelled(Exception):
    """点了停止。"""


class Abort:
    def __init__(self) -> None:
        self.event = threading.Event()
        self._lock = threading.Lock()
        self._socks: dict[int, socket.socket] = {}

    @property
    def fired(self) -> bool:
        return self.event.is_set()

    def check(self) -> None:
        if self.event.is_set():
            raise Cancelled("cancelled")

    def trace(self, state: dict | None = None):
        """给一个请求的 trace 回调。state：请求头写出去了就记 state["sent"] = True（算 cloud_called 用）。"""
        key = object()

        def on(name: str, info: dict) -> None:
            if name in ("connection.connect_tcp.complete", "connection.start_tls.complete"):
                sock = info["return_value"].get_extra_info("socket")
                with self._lock:
                    self._socks[id(key)] = sock          # TLS 时换成包好的那个（原来的 socket 已被它接管）
                if self.event.is_set():
                    sock.shutdown(socket.SHUT_RDWR)
            elif name.endswith("send_request_headers.complete") and state is not None:
                state["sent"] = True
            elif name.endswith("response_closed.complete"):
                with self._lock:
                    self._socks.pop(id(key), None)
        return on

    def fire(self) -> None:
        self.event.set()
        with self._lock:
            socks = list(self._socks.values())
        for s in socks:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:                          # 这时连接正好自己关了
                pass
