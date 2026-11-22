"""Invalid CKC в окне, когда сторож поднимает враппер, — не отказ, а повтор.

22.11.2026, гость бота: рестарт сервера уронил враппер, задача получила Invalid
CKC в 08:26:54 и в 08:27:00 была объявлена ошибкой «сессия протухла —
перелогинься», а враппер поднялся в 08:27:10, и повтор скачал 16/16.

Гарантии `_run_engine_wrapper_aware`:
* сторож поднимал враппер и тот ожил → задача повторяется ОДИН раз;
* сторож не поднимал → _NeedAppleFallback сразу (без ожидания), лестница как раньше;
* повтор снова без ключа → _NeedAppleFallback дальше, второго повтора нет;
* не zhaarey → не трогаем.
"""
import pytest

import ripster.runner as RN
import ripster.watchdog as WD


@pytest.fixture
def wired(monkeypatch):
    calls = {"run": 0, "alive": 0}
    plan = {"fail_runs": 1, "alive_after": 1, "recent": True}

    async def fake_run(task, engine, url, qid):
        calls["run"] += 1
        if calls["run"] <= plan["fail_runs"]:
            task["_in_retry"] = True
            raise RN._NeedAppleFallback()

    def fake_alive(*a, **k):
        calls["alive"] += 1
        return calls["alive"] > plan["alive_after"]

    async def no_bc(msg):
        return None

    async def fast_sleep(_s):
        return None

    import ripster.apple_router as AR
    monkeypatch.setattr(RN, "_run_engine_task", fake_run)
    monkeypatch.setattr(RN, "_broadcast", no_bc)
    monkeypatch.setattr(RN, "_revive_task", lambda t: None)
    monkeypatch.setattr(RN, "_advance_task", lambda t, s: None)
    monkeypatch.setattr(RN, "_queue_snapshot", lambda: [])
    monkeypatch.setattr(AR, "local_wrapper_session_alive", fake_alive)
    monkeypatch.setattr(WD, "revive_recent", lambda *a, **k: plan["recent"])
    monkeypatch.setattr(RN.asyncio, "sleep", fast_sleep)
    return calls, plan


@pytest.mark.asyncio
async def test_retries_once_when_watchdog_revived_wrapper(wired):
    calls, _ = wired
    task = {"id": "t1", "log": []}
    await RN._run_engine_wrapper_aware(task, "zhaarey", "u", None)
    assert calls["run"] == 2 and task["_wrapper_wait_retried"] is True


@pytest.mark.asyncio
async def test_no_wait_when_watchdog_did_not_revive(wired):
    calls, plan = wired
    plan["recent"] = False
    with pytest.raises(RN._NeedAppleFallback):
        await RN._run_engine_wrapper_aware({"id": "t", "log": []}, "zhaarey", "u", None)
    assert calls["run"] == 1 and calls["alive"] == 0


@pytest.mark.asyncio
async def test_second_failure_goes_to_ladder(wired):
    calls, plan = wired
    plan["fail_runs"] = 5
    with pytest.raises(RN._NeedAppleFallback):
        await RN._run_engine_wrapper_aware({"id": "t", "log": []}, "zhaarey", "u", None)
    assert calls["run"] == 2


@pytest.mark.asyncio
async def test_other_engines_untouched(wired):
    calls, _ = wired
    with pytest.raises(RN._NeedAppleFallback):
        await RN._run_engine_wrapper_aware({"id": "t", "log": []}, "gamdl", "u", None)
    assert calls["run"] == 1


def test_revive_recent_window(monkeypatch):
    monkeypatch.setattr(WD, "_state", {"Apple-враппер": {"reviving_at": WD.time.time() - 10}})
    assert WD.revive_recent()
    monkeypatch.setattr(WD, "_state", {"Apple-враппер": {"reviving_at": WD.time.time() - 999}})
    assert not WD.revive_recent()
    monkeypatch.setattr(WD, "_state", {})
    assert not WD.revive_recent()
