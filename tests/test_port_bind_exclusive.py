"""Один порт — один владелец (ripster/port_bind.py), 22.11.2026.

На Windows uvicorn ставил SO_REUSEADDR, и второй экземпляр садился слушателем на
тот же порт рядом с живым первым (ОС делила соединения), а проба «свободен?»
с тем же флагом всегда видела порт свободным. Гарантии:
* эксклюзивная проба видит занятый порт занятым;
* второй bind_exclusive не занимает порт, пока первый слушает, и ждёт до wait_s;
* как только первый отпустил — второй занимает (рестарт строго по очереди);
* настоящий uvicorn на этом сокете обслуживает запросы; второй процесс-uvicorn
  рядом не садится, а выходит/ждёт.
"""
import socket
import subprocess
import sys
import textwrap
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from ripster.port_bind import bind_exclusive, can_bind

ROOT = Path(__file__).resolve().parents[1]


def _free_port() -> int:
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()
    return p


def test_probe_sees_busy_port_even_if_holder_uses_reuseaddr():
    a = socket.socket(); a.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    a.bind(("127.0.0.1", 0)); a.listen(); port = a.getsockname()[1]
    try:
        assert can_bind("127.0.0.1", port) is False
    finally:
        a.close()
    assert can_bind("127.0.0.1", port) is True


def test_second_waits_and_takes_over_after_release():
    port = _free_port()
    first = bind_exclusive("127.0.0.1", port, wait_s=0)
    assert first is not None
    assert bind_exclusive("127.0.0.1", port, wait_s=0.5) is None      # занят — не садимся
    got = {}

    def _second():
        got["s"] = bind_exclusive("127.0.0.1", port, wait_s=5)
    t = threading.Thread(target=_second); t.start()
    time.sleep(0.6)
    first.close()                                                      # первый ушёл
    t.join(6)
    assert got.get("s") is not None
    got["s"].close()


_SERVER = textwrap.dedent('''
    import sys, uvicorn
    sys.path.insert(0, r"{root}")
    from fastapi import FastAPI
    from ripster.port_bind import bind_exclusive
    app = FastAPI()
    @app.get("/who")
    def who(): return {{"tag": sys.argv[2]}}
    s = bind_exclusive("127.0.0.1", int(sys.argv[1]), wait_s=float(sys.argv[3]))
    if s is None:
        sys.exit(3)
    uvicorn.Server(uvicorn.Config(app, log_level="error")).run(sockets=[s])
''')


def _who(port):
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/who", timeout=3) as r:
        return r.read().decode()


@pytest.mark.timeout(60) if hasattr(pytest.mark, "timeout") else (lambda f: f)
def test_real_uvicorn_never_shares_the_port(tmp_path):
    script = tmp_path / "srv.py"
    script.write_text(_SERVER.format(root=str(ROOT)), encoding="utf-8")
    port = _free_port()
    py = sys.executable
    a = subprocess.Popen([py, str(script), str(port), "A", "0"])
    try:
        for _ in range(60):
            try:
                assert "A" in _who(port); break
            except Exception:
                time.sleep(0.25)
        # второй с коротким ожиданием: порт занят — выходит с кодом 3, рядом не садится
        b = subprocess.run([py, str(script), str(port), "B", "1"], timeout=30)
        assert b.returncode == 3
        assert all("A" in _who(port) for _ in range(10))               # отвечает только A
        # третий ждёт; убиваем A — третий занимает порт (рестарт по очереди)
        c = subprocess.Popen([py, str(script), str(port), "C", "20"])
        time.sleep(1.0)
        assert "A" in _who(port)
        a.terminate(); a.wait(10)
        for _ in range(80):
            try:
                if "C" in _who(port):
                    break
            except Exception:
                pass
            time.sleep(0.25)
        assert "C" in _who(port)
        c.terminate(); c.wait(10)
    finally:
        for p in (a,):
            if p.poll() is None:
                p.kill()
