"""Indicateurs de complétude des données extraites (par course et pour la journée).

Objectif : permettre au projet de statistiques de filtrer les courses / journées dont l'extraction est
incomplète (run lancé en retard, cron sauté, relevés manquants, arrivée ou rapports absents).
Module pur (aucun appel réseau) : il ne fait que lire les données déjà extraites.
"""
from datetime import datetime

from . import config as cfg

STATUS_CANCELLED = "ANNULEE"
STATUS_IN_PROGRESS = "EN_COURS"
STATUS_COMPLETE = "COMPLET"
STATUS_PARTIAL = "PARTIEL"
STATUS_NO_BETTING = "SANS_PARIS"  # course sans paris PMU (ni rapports ni cotes finales publiés par l'API)
STATUS_OUT_OF_WINDOW = "HORS_FENETRE"  # course partant avant l'ouverture ou après la fermeture de la fenêtre



def race_quality(race: dict, expected_slots: list[datetime], window_start: datetime | None = None,
                 window_end: datetime | None = None) -> dict:
    """Indicateurs de qualité d'une course.

    `expected_slots` : horaires de relevé théoriques de la course (cf. schedule.snapshot_slots).
    """
    if "ANNUL" in race.get("statut", ""):
        return {"statut_extraction": STATUS_CANCELLED, "complet": None, "resultat_exploitable": False}

    # Résultat exploitable (historique des chevaux, sans les cotes) : course terminée avec arrivée présente.
    usable = bool(race.get("finished")) and bool(race.get("arrivee"))
    depart = datetime.fromisoformat(race["heure_depart"])
    if (window_start and depart < window_start) or (window_end and depart > window_end):
        return {"statut_extraction": STATUS_OUT_OF_WINDOW, "complet": None, "raisons": ["hors_fenetre"],
                "resultat_exploitable": usable}

    expected = [s for s in expected_slots if s <= depart]
    snaps = [s for s in race.get("snapshots", []) if datetime.fromisoformat(s["taken_at"]) <= depart]

    lags = []
    for snap in snaps:
        lag = (datetime.fromisoformat(snap["taken_at"]) - datetime.fromisoformat(snap["slot"])).total_seconds()
        lags.append(max(0.0, lag))
    late = sum(1 for lag in lags if lag > cfg.QUALITY_MAX_LAG_SECONDS)

    coverage = 100.0 if not expected else min(100.0, 100.0 * len(snaps) / len(expected))
    first_min = None
    if snaps:
        first = min(datetime.fromisoformat(s["taken_at"]) for s in snaps)
        first_min = round((depart - first).total_seconds() / 60)

    has_final = bool(race.get("final_odds"))
    has_arrivee = bool(race.get("arrivee"))
    has_rapports = bool(race.get("rapports"))

    reasons = []
    if coverage < cfg.QUALITY_MIN_COVERAGE_PCT:
        reasons.append("releves_insuffisants")
    # Premier relevé attendu : X min avant le départ, mais jamais avant l'ouverture de la fenêtre (avec tolérance).
    required_first = cfg.QUALITY_MIN_FIRST_SNAPSHOT_MINUTES
    if window_start:
        available = (depart - window_start).total_seconds() / 60
        required_first = min(required_first, max(0.0, available - cfg.QUALITY_FIRST_SNAPSHOT_TOLERANCE_MINUTES))
    if first_min is None or first_min < required_first:
        reasons.append("premier_releve_trop_tardif")
    if not has_final:
        reasons.append("cotes_finales_absentes")
    if not has_arrivee:
        reasons.append("arrivee_absente")
    if cfg.QUALITY_REQUIRE_RAPPORTS and not has_rapports:
        reasons.append("rapports_absents")

    # Course terminée avec arrivée mais sans rapports NI cotes finales : l'API ne publie pas de paris PMU dessus
    # (courses étrangères, par ex.). Ce n'est pas un défaut d'extraction : exclue des statistiques de complétude.
    if race.get("finished") and has_arrivee and not has_final and not has_rapports:
        return {
            "statut_extraction": STATUS_NO_BETTING, "complet": None, "raisons": ["sans_paris_pmu"], "resultat_exploitable": usable,
            "releves_attendus": len(expected), "releves_pris": len(snaps), "couverture_pct": round(coverage, 1),
            "premier_releve_min_avant_depart": first_min, "releves_en_retard": late,
            "retard_max_s": round(max(lags)) if lags else None,
            "cotes_finales": has_final, "arrivee": has_arrivee, "rapports": has_rapports,
        }

    if not race.get("finished"):
        status = STATUS_IN_PROGRESS
    else:
        status = STATUS_COMPLETE if not reasons else STATUS_PARTIAL
    return {
        "statut_extraction": status,
        "complet": (not reasons) if race.get("finished") else None,
        "resultat_exploitable": usable,
        "raisons": reasons,
        "releves_attendus": len(expected),
        "releves_pris": len(snaps),
        "couverture_pct": round(coverage, 1),
        "premier_releve_min_avant_depart": first_min,
        "releves_en_retard": late,
        "retard_max_s": round(max(lags)) if lags else None,
        "cotes_finales": has_final,
        "arrivee": has_arrivee,
        "rapports": has_rapports,
    }


def day_quality(races: dict) -> dict:
    """Synthèse de la journée à partir des indicateurs de chaque course (`race["qualite"]`)."""
    quals = [r.get("qualite", {}) for r in races.values()]
    status = [q.get("statut_extraction") for q in quals]
    active = [s for s in status if s in (STATUS_COMPLETE, STATUS_PARTIAL, STATUS_IN_PROGRESS)]
    complete = status.count(STATUS_COMPLETE)
    in_progress = status.count(STATUS_IN_PROGRESS)
    partial = status.count(STATUS_PARTIAL)
    return {
        "courses": len(quals),
        "annulees": status.count(STATUS_CANCELLED),
        "completes": complete,
        "partielles": partial,
        "en_cours": in_progress,
        "sans_paris": status.count(STATUS_NO_BETTING),
        "hors_fenetre": status.count(STATUS_OUT_OF_WINDOW),
        "taux_complet_pct": round(100.0 * complete / len(active), 1) if active else None,
        "jour_complet": bool(active) and complete == len(active),
    }

