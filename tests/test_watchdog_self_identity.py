"""Сторож: этот ли процесс отвечает на своём порту (зомби-разбор 22.11.2026).

Экземпляр перестал слушать порт, но жил: держал ssh-туннель serveo, крутил фон,
писал состояние параллельно с новым экземпляром. Гарантии:
* ответил ЧУЖОЙ экземпляр → on_superseded (выход без сброса состояния);
* соединение отклонено N раз подряд → on_dead_socket (штатный самоперезапуск);
* таймаут/ошибка зомби не считается и счётчик не двигает;
* свой ответ сбрасывает счётчик; в стартовой паузе проверок нет.
"""
import time

import pytest

import ripster.watchdog as WD


@pytest.fixture
def ident(monkeypatch):
    calls = {"dead": 0, "sup": 0}
    monkeypatch.setattr(WD, "_say", _noop_say)
    WD.set_self_identity("me123", 7799,
                         on_dead_socket=lambda: calls.__setitem__("dead", calls["dead"] + 1),
                         on_superseded=lambda: calls.__setitem__("sup", calls["sup"] + 1))
    WD._self["grace_until"] = 0
    return calls


async def _noop_say(*a, **k):
    return None


def _probe(seq, monkeypatch):
    it = iter(seq)
    monkeypatch.setattr(WD, "_probe_self", lambda port, timeout=5.0: next(it))


@pytest.mark.asyncio
async def test_foreign_instance_means_superseded(ident, monkeypatch):
    _probe([("ok", "other999")], monkeypatch)
    await WD._self_check(time.time())
    assert ident == {"dead": 0, "sup": 1}


@pytest.mark.asyncio
async def test_refused_n_times_means_dead_socket(ident, monkeypatch):
    _probe([("refused", "")] * WD._SELF_REFUSED_LIMIT, monkeypatch)
    for _ in range(WD._SELF_REFUSED_LIMIT):
        await WD._self_check(time.time())
    assert ident == {"dead": 1, "sup": 0}


@pytest.mark.asyncio
async def test_timeouts_and_own_answer_do_not_trigger(ident, monkeypatch):
    _probe([("refused", ""), ("timeout", ""), ("error", "x"), ("ok", "me123"),
            ("refused", ""), ("refused", "")], monkeypatch)
    for _ in range(6):
        await WD._self_check(time.time())
    assert ident == {"dead": 0, "sup": 0}                 # свой ответ обнулил счётчик


@pytest.mark.asyncio
async def test_grace_period_skips(ident, monkeypatch):
    WD._self["grace_until"] = time.time() + 100
    _probe([], monkeypatch)                               # next() упал бы, если бы позвали
    await WD._self_check(time.time())
    assert ident == {"dead": 0, "sup": 0}


def test_probe_against_closed_port_is_refused():
    import socket
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    assert WD._probe_self(port, timeout=5.0)[0] == "refused"   # Windows отказывает только через ~2 с
