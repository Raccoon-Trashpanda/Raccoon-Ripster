"""Эксклюзивная привязка порта: один порт — ровно один процесс-владелец.

22.11.2026, замер на ПК владельца (Windows): uvicorn ставит SO_REUSEADDR, и при
этом ВТОРОЙ процесс с тем же флагом успешно занимает порт, который первый ещё
слушает — ОС раздаёт соединения между ними как попало (два сервера, два
писателя состояния). Проверка «порт свободен?» в app.py тоже шла с SO_REUSEADDR
и на Windows ВСЕГДА видела порт свободным — защита от наложения не работала.

SO_EXCLUSIVEADDRUSE (Windows) запрещает второй bind на занятый порт; на POSIX
SO_REUSEADDR двойного прослушивания и так не даёт, поэтому там он остаётся
(быстрый повторный bind после TIME_WAIT). Преемник при рестарте не ломится в
занятый порт, а ЖДЁТ, пока предыдущий процесс его отпустит — строго по очереди.
"""
from __future__ import annotations

import socket
import sys
import time

_WIN = sys.platform == "win32"


def _new_socket() -> socket.socket:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if _WIN:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    return s


def can_bind(host: str, port: int) -> bool:
    """Свободен ли порт НА САМОМ ДЕЛЕ (эксклюзивная проба)."""
    s = _new_socket()
    try:
        s.bind((host, port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def bind_exclusive(host: str, port: int, wait_s: float = 30.0,
                   step_s: float = 0.25, backlog: int = 2048) -> "socket.socket | None":
    """Занять порт эксклюзивно; пока он занят — ждать до wait_s (предыдущий
    экземпляр уходит). None — так и не освободился: вызывающий выходит, а не
    садится вторым слушателем."""
    deadline = time.monotonic() + max(0.0, wait_s)
    while True:
        s = _new_socket()
        try:
            s.bind((host, port))
            s.listen(backlog)
            # НЕ наследуемый (дефолт Python): иначе дети (ssh, ffmpeg) держали бы
            # слушающий порт после выхода сервера — тот самый зомби.
            return s
        except OSError:
            s.close()
            if time.monotonic() >= deadline:
                return None
            time.sleep(step_s)
