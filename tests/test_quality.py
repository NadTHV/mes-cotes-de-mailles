"""Tests des indicateurs de complétude (qualite / qualite_jour / runs)."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pmu_extraction.quality import day_quality, race_quality
from test_extractor_flow import DAY, DEPART, FakeClient, TZ

from pmu_extraction.extractor import Extractor
from pmu_extraction.storage import DayState


def _race(snap_minutes_before, finished=True, **extra):
    race = {
        "heure_depart": DEPART.isoformat(), "statut": "ARRIVEE_DEFINITIVE", "finished": finished,
        "snapshots": [
            {"slot": (DEPART - timedelta(minutes=m)).isoformat(),
             "taken_at": (DEPART - timedelta(minutes=m)).isoformat(), "odds": {"1": 5.0}}
            for m in snap_minutes_before
        ],
        "final_odds": {"1": 5.0}, "arrivee": {"1": 1}, "rapports": {"SIMPLE_GAGNANT": {"1": 3.1}},
    }
    race.update(extra)
    return race


def _slots(minutes):
    return [DEPART - timedelta(minutes=m) for m in minutes]


def test_complete_race():
    mins = [240, 120, 60, 30, 10, 5, 1]
    q = race_quality(_race(mins), _slots(mins))
    assert q["statut_extraction"] == "COMPLET" and q["complet"] is True
    assert q["couverture_pct"] == 100.0 and q["premier_releve_min_avant_depart"] == 240
    assert q["releves_en_retard"] == 0 and q["raisons"] == []


def test_partial_race_when_started_late_and_no_rapports():
    expected = [240, 120, 60, 30, 10, 5, 1]
    q = race_quality(_race([20, 10, 5, 1], rapports=None), _slots(expected))
    assert q["statut_extraction"] == "PARTIEL" and q["complet"] is False
    assert {"releves_insuffisants", "premier_releve_trop_tardif", "rapports_absents"} <= set(q["raisons"])


def test_late_snapshots_and_cancelled_and_in_progress():
    race = _race([120, 60])
    race["snapshots"][1]["taken_at"] = (DEPART - timedelta(minutes=57)).isoformat()  # 3 min de retard
    q = race_quality(race, _slots([120, 60]))
    assert q["releves_en_retard"] == 1 and q["retard_max_s"] == 180
    assert race_quality({"statut": "ANNULEE", "heure_depart": DEPART.isoformat()}, [])["complet"] is None
    assert race_quality(_race([120], finished=False), _slots([120]))["statut_extraction"] == "EN_COURS"


def test_day_quality():
    races = {
        "R1C1": {"qualite": {"statut_extraction": "COMPLET"}},
        "R1C2": {"qualite": {"statut_extraction": "PARTIEL"}},
        "R1C3": {"qualite": {"statut_extraction": "ANNULEE"}},
    }
    d = day_quality(races)
    assert d["courses"] == 3 and d["annulees"] == 1 and d["taux_complet_pct"] == 50.0 and d["jour_complet"] is False
    assert day_quality({"R1C1": {"qualite": {"statut_extraction": "COMPLET"}}})["jour_complet"] is True


def test_quality_written_in_state_file(tmp_path):
    client = FakeClient()
    state = DayState(DAY, tmp_path / "2026_06_01_etat.json")
    clock = {"now": datetime(2026, 6, 1, 10, 0, tzinfo=TZ)}
    ext = Extractor(DAY, client, state, clock=lambda: clock["now"])
    ext.refresh_programme(clock["now"], force=True)
    ext._register_run()
    ext.tick()
    clock["now"] = DEPART + timedelta(minutes=2)
    client.finished = True
    ext.tick()
    saved = DayState.load(DAY, tmp_path / "2026_06_01_etat.json")
    assert saved.data["runs"][0]["debut"].startswith("2026-06-01T10:00")
    assert "qualite_jour" in saved.data and saved.races["R1C1"]["qualite"]["arrivee"] is True
    assert saved.races["R1C1"]["qualite"]["statut_extraction"] in ("COMPLET", "PARTIEL")

def test_no_betting_race_is_not_partial():
    mins = [240, 120, 60, 30, 10, 5, 1]
    q = race_quality(_race(mins, final_odds={}, rapports={}), _slots(mins))
    assert q["statut_extraction"] == "SANS_PARIS" and q["complet"] is None and q["raisons"] == ["sans_paris_pmu"]
def test_first_snapshot_relative_to_window_start():
    # Course partant 40 min après l'ouverture : 1er relevé à T-40 suffit (au lieu de T-120).
    mins = [40, 30, 10, 5, 1]
    start = DEPART - timedelta(minutes=40)
    q = race_quality(_race(mins), _slots(mins), window_start=start)
    assert q["statut_extraction"] == "COMPLET" and q["raisons"] == []
    # Sans la fenêtre, l'ancienne règle (T-120) s'applique.
    assert "premier_releve_trop_tardif" in race_quality(_race(mins), _slots(mins))["raisons"]
    # Démarrage vraiment tardif (T-10 alors que la fenêtre ouvrait à T-40) : partiel.
    late = race_quality(_race([10, 5, 1]), _slots(mins), window_start=start)
    assert late["statut_extraction"] == "PARTIEL" and "premier_releve_trop_tardif" in late["raisons"]
def test_out_of_window_race():
    q = race_quality(_race([]), [], window_start=DEPART + timedelta(hours=1))
    assert q["statut_extraction"] == "HORS_FENETRE" and q["complet"] is None
    q = race_quality(_race([]), [], window_end=DEPART - timedelta(hours=1))
    assert q["statut_extraction"] == "HORS_FENETRE"
def test_day_quality_ignores_no_betting_and_out_of_window():
    races = {
        "R1C1": {"qualite": {"statut_extraction": "COMPLET"}},
        "R1C2": {"qualite": {"statut_extraction": "SANS_PARIS"}},
        "R1C3": {"qualite": {"statut_extraction": "HORS_FENETRE"}},
    }
    d = day_quality(races)
    assert d["sans_paris"] == 1 and d["hors_fenetre"] == 1 and d["taux_complet_pct"] == 100.0 and d["jour_complet"] is True


def test_resultat_exploitable_indicator():
    mins = [240, 120, 60, 30, 10, 5, 1]
    assert race_quality(_race(mins), _slots(mins))["resultat_exploitable"] is True
    # Partielle (relevés manquants) mais résultat présent : exploitable pour l'historique.
    assert race_quality(_race([5, 1], rapports=None), _slots(mins))["resultat_exploitable"] is True
    # Sans paris PMU, hors fenêtre : exploitable si terminée avec arrivée.
    assert race_quality(_race(mins, final_odds={}, rapports={}), _slots(mins))["resultat_exploitable"] is True
    assert race_quality(_race([]), [], window_start=DEPART + timedelta(hours=1))["resultat_exploitable"] is True
    # Pas d'arrivée, en cours ou annulée : non exploitable.
    assert race_quality(_race(mins, arrivee={}), _slots(mins))["resultat_exploitable"] is False
    assert race_quality(_race(mins, finished=False), _slots(mins))["resultat_exploitable"] is False
    assert race_quality({"statut": "ANNULEE", "heure_depart": DEPART.isoformat()}, [])["resultat_exploitable"] is False