"""单实例。

第二次双击 exe 不该再起一个托盘图标，而应该把已有窗口叫到前面
（重构前的 v1.2 行为）。实现走 QLocalServer：第一个进程占名字，
后来的连上去发一句 show 就退出。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QLocalServer, QLocalSocket

from .config import CFG
from .paths import log

_TIMEOUT_MS = 300


def _key() -> str:
    """两个 app 必须用不同名字，否则播放器会被当成第二个 bibitu 直接退出。"""
    return f"{CFG.app_id}.Instance"


class SingleInstance(QObject):
    activated = Signal()          # 收到「另一个实例让我显示」

    def __init__(self) -> None:
        super().__init__()
        self._server: QLocalServer | None = None
        self._sockets: list[QLocalSocket] = []

    def try_start(self) -> bool:
        """True = 拿到了主身份，继续启动；False = 已有实例，已通知它显示。"""
        probe = QLocalSocket()
        probe.connectToServer(_key())
        if probe.waitForConnected(_TIMEOUT_MS):
            probe.write(b"show\n")
            probe.flush()
            probe.waitForBytesWritten(_TIMEOUT_MS)
            probe.disconnectFromServer()
            log("已有实例在跑，已请求它显示主窗口，本次退出")
            return False

        # 上次异常退出可能留下名字，先清掉，否则 listen 会失败
        QLocalServer.removeServer(_key())
        self._server = QLocalServer(self)
        if not self._server.listen(_key()):
            log(f"单实例服务监听失败: {self._server.errorString()} —— 允许多开")
            self._server = None
            return True

        self._server.newConnection.connect(self._on_connection)
        return True

    def _on_connection(self) -> None:
        if self._server is None:
            return
        while (sock := self._server.nextPendingConnection()) is not None:
            sock.readyRead.connect(lambda s=sock: self._read(s))
            sock.disconnected.connect(lambda s=sock: self._drop(s))
            self._sockets.append(sock)
            self.activated.emit()

    def _read(self, sock: QLocalSocket) -> None:
        sock.readAll()          # 内容不关心，连上就代表「叫一下」

    def _drop(self, sock: QLocalSocket) -> None:
        if sock in self._sockets:
            self._sockets.remove(sock)
        sock.deleteLater()

    def stop(self) -> None:
        for s in list(self._sockets):
            s.disconnectFromServer()
        if self._server is not None:
            self._server.close()
            self._server = None
        QLocalServer.removeServer(_key())
