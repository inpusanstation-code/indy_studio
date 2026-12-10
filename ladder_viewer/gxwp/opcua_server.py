"""OPC UA 서버: 소프트 PLC의 장치를 OPC UA 태그로 내보낸다.

Factory IO의 'OPC Client DA/UA' 드라이버(또는 Node-RED·SCADA 등 아무 OPC UA 클라이언트)가 여기에 붙는다.
  주소   : opc.tcp://<host>:<port>/gxw-ladder/
  태그   : Objects/PLC/<장치>   NodeId = ns=2;s=<장치>   (X0, Y1, M10 → Boolean, D100 → Int16)
  쓰기   : 클라이언트가 태그에 값을 쓰면 다음 동기화 때 PLC 장치에 들어간다(센서 → X).
           PLC 값이 바뀌면 태그에 반영된다(Y/M/D → 액추에이터).

asyncua는 asyncio 기반이라 전용 스레드에서 자기 이벤트 루프로 돈다(창·PLC 스캔을 막지 않음).
"""
from __future__ import annotations

import asyncio
import logging
import threading
from typing import Callable

URI = "urn:gxw-ladder"
PATH = "/gxw-ladder/"


class OpcUaBridge:
    def __init__(self, get_plc: Callable, host: str = "127.0.0.1", port: int = 4840,
                 period_ms: int = 50, names: Callable[[], dict] | None = None):
        self.get_plc = get_plc                 # 프로그램을 바꿔도(편집) 지금 PLC를 따라가게 함수로 받는다
        self.host, self.port, self.period = host, int(port), max(period_ms, 10) / 1000.0
        self.names = names or (lambda: {})
        self.endpoint = f"opc.tcp://{host}:{port}{PATH}"
        self.running = False
        self.error = ""
        self.tags = 0
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------ 바깥(동기)에서 부르는 것
    def start(self, timeout: float = 10.0) -> bool:
        self._thread = threading.Thread(target=lambda: asyncio.run(self._main()), daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        return self.running

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self.running = False

    def status(self) -> dict:
        return {"endpoint": self.endpoint, "running": self.running, "error": self.error, "tags": self.tags}

    # ------------------------------------------------------------ 서버
    async def _main(self) -> None:
        try:
            from asyncua import Server, ua
        except ImportError:
            self.error = "asyncua 패키지가 없습니다 — run.bat으로 실행하면 설치됩니다"
            self._ready.set()
            return
        for name in ("asyncua", "asyncua.server", "asyncua.server.address_space"):
            logging.getLogger(name).setLevel(logging.WARNING)
        server = Server()
        try:
            await server.init()
            server.set_endpoint(self.endpoint)
            server.set_server_name("GXW Ladder soft PLC")
            server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
            idx = await server.register_namespace(URI)
            folder = await server.nodes.objects.add_object(ua.NodeId("PLC", idx), ua.QualifiedName("PLC", idx))
            nodes: dict[str, tuple] = {}         # 장치 → (노드, 형식, 마지막으로 서로 맞춘 값)

            async def ensure(plc):
                names = self.names()
                with plc.lock:
                    devs = [(d, bool(v)) for d, v in plc.bits.items() if not d.startswith("SM")] + \
                           [(d, int(v)) for d, v in plc.words.items()]
                for dev, val in devs:
                    if dev in nodes:
                        continue
                    vt = ua.VariantType.Boolean if isinstance(val, bool) else ua.VariantType.Int16
                    node = await folder.add_variable(ua.NodeId(dev, idx), ua.QualifiedName(dev, idx), ua.Variant(val, vt))
                    await node.set_writable()
                    if names.get(dev):
                        await node.write_attribute(ua.AttributeIds.Description,
                                                   ua.DataValue(ua.Variant(ua.LocalizedText(names[dev]), ua.VariantType.LocalizedText)))
                    nodes[dev] = (node, vt, val)
                self.tags = len(nodes)

            async with server:
                self.running, self.error = True, ""
                self._ready.set()
                while not self._stop.is_set():
                    plc = self.get_plc()
                    if plc is not None:
                        await ensure(plc)
                        for dev, (node, vt, last) in list(nodes.items()):
                            cur_tag = await node.read_value()
                            if cur_tag != last:                       # 클라이언트가 썼다 → PLC로
                                plc.write(dev, cur_tag)
                                nodes[dev] = (node, vt, cur_tag)
                                continue
                            try:
                                cur_plc = plc.read(dev)
                            except ValueError:
                                continue
                            cur_plc = bool(cur_plc) if vt == ua.VariantType.Boolean else int(cur_plc)
                            if cur_plc != last:                       # PLC가 바꿨다 → 태그로
                                await node.write_value(ua.Variant(cur_plc, vt))
                                nodes[dev] = (node, vt, cur_plc)
                    await asyncio.sleep(self.period)
        except OSError as e:
            self.error = f"포트 {self.port}를 열지 못했습니다 (이미 쓰는 프로그램이 있나요?): {e}"
        except Exception as e:  # noqa: BLE001 - 상태로 화면에 알린다
            self.error = f"{type(e).__name__}: {e}"
        finally:
            self.running = False
            self._ready.set()
