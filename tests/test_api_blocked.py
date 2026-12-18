"""Arrêt du run quand l'API échoue en continu (ex. 403 : IP bloquée)."""
import pmu_extraction.pmu_client as pc
from pmu_extraction.pmu_client import PmuApiError, PmuClient
def test_failing_minutes_demarre_puis_se_reinitialise(monkeypatch):
    t = [1000.0]
    monkeypatch.setattr(pc._time, "monotonic", lambda: t[0])
    monkeypatch.setattr(pc._time, "sleep", lambda s: None)
    client = PmuClient(bases=["http://x"], retries=0)
    mode = {"ok": False}
    def fake_once(path):
        if not mode["ok"]:
            raise PmuApiError("403")
        return {}
    monkeypatch.setattr(client, "_get_once", fake_once)
    assert client.failing_minutes() == 0
    try:
        client._get("/a")
    except PmuApiError:
        pass
    t[0] += 11 * 60
    try:
        client._get("/a")
    except PmuApiError:
        pass
    assert client.failing_minutes() >= 10
    mode["ok"] = True
    client._get("/a")
    assert client.failing_minutes() == 0
