"""Orchestration de l'extraction : relevés de cotes, résultats, écriture du fichier du jour.

Aucune statistique, aucune alerte : ce module ne fait que collecter et enregistrer.
Les logs ne contiennent volontairement aucune donnée de course (nombres et erreurs seulement).
"""
import logging
import time as _time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import config as cfg
from .pmu_client import PmuApiError, PmuClient
from .pmu_parser import (parse_course_details, parse_participants, parse_performances, parse_programme,
                         parse_pronostics, parse_rapports, parse_rapports_autres)
from .quality import day_quality, race_quality
from .schedule import due_slots, snapshot_slots
from .storage import DayState

log = logging.getLogger(__name__)
TZ = ZoneInfo(cfg.TIMEZONE)


def now_paris() -> datetime:
    return datetime.now(TZ)


class Extractor:
    def __init__(self, day: date, client: PmuClient, state: DayState, clock=now_paris):
        self.day, self.client, self.state, self.clock = day, client, state, clock
        self.window_start = datetime.combine(day, cfg.MONITOR_START, TZ)
        self.window_end = datetime.combine(day, cfg.MONITOR_END, TZ)
        self.opening = datetime.combine(day, cfg.OPENING_SNAPSHOT_TIME, TZ)
        self.results_deadline = self.window_end + timedelta(minutes=cfg.RESULTS_GRACE_MINUTES)
        self._last_programme = None
        self._dirty = True
        self._push_done: set[str] = set()
        self._push_pending = False
    def refresh_programme(self, now: datetime, force: bool = False) -> None:
        if not force and self._last_programme and now - self._last_programme < timedelta(
            minutes=cfg.PROGRAMME_REFRESH_MINUTES
        ):
            return
        try:
            parsed = parse_programme(self.client.programme(self.day))
        except PmuApiError as exc:
            log.error("Programme indisponible : %s", exc)
            return
        for key, meta in parsed.items():
            race = self.state.races.setdefault(
                key, {"horses": {}, "snapshots": [], "done_slots": [], "final_odds": None,
                      "arrivee": {}, "finished": False}
            )
            race.update(meta)
            if "ANNUL" in meta["statut"]:
                race["finished"] = True
        self._last_programme = now
        self._dirty = True
        log.info("Programme chargé : %d courses", len(parsed))

    # ------------------------------------------------------------------ helpers
    def _merge_horses(self, race: dict, parts: dict) -> None:
        for number, info in parts.items():
            race["horses"][number] = {k: v for k, v in info.items() if k not in ("cote", "arrivee")}

    @staticmethod
    def _odds(parts: dict) -> dict:
        return {n: p["cote"] for n, p in parts.items() if p["cote"] is not None}

    def _race_slots(self, race: dict) -> list[datetime]:
        depart = datetime.fromisoformat(race["heure_depart"])
        return snapshot_slots(depart, cfg.SCHEDULE_PHASES, self.window_start, self.window_end, self.opening)

    # ------------------------------------------------------------------ tâches
    def _fetch_participants(self, key: str):
        race = self.state.races[key]
        return parse_participants(self.client.participants(self.day, race["reunion"], race["course"]))

    def _fetch_result(self, key: str):
        race = self.state.races[key]
        course = self.client.course(self.day, race["reunion"], race["course"])
        parts = parse_participants(self.client.participants(self.day, race["reunion"], race["course"]))
        rapports, autres = None, None
        if (course.get("arriveeDefinitive") or str(course.get("statut", "")).startswith("ARRIVEE_DEFINITIVE")) \
                and not race.get("rapports"):
            try:  # les rapports sont un bonus : leur absence ne doit pas bloquer l'arrivée
                raw = self.client.rapports(self.day, race["reunion"], race["course"])
                rapports, autres = parse_rapports(raw), parse_rapports_autres(raw)
            except Exception as exc:  # noqa: BLE001
                log.warning("Rapports %s indisponibles : %s", key, exc)
        return course, parts, rapports, autres

    def _fetch_extras(self, key: str) -> dict:
        """Données collectées une fois par course (historique des chevaux, pronostic expert)."""
        race = self.state.races[key]
        extras = {}
        if "performances" not in race:
            try:
                extras["performances"] = parse_performances(
                    self.client.performances(self.day, race["reunion"], race["course"]))
            except Exception as exc:  # noqa: BLE001 - donnée bonus
                log.warning("Historique %s indisponible : %s", key, exc)
        if not race.get("pronostics") and race.get("pronostics_tries", 0) < cfg.PRONOSTICS_MAX_TRIES:
            extras["pronostics_tries"] = race.get("pronostics_tries", 0) + 1
            try:
                extras["pronostics"] = parse_pronostics(
                    self.client.pronostics(self.day, race["reunion"], race["course"]))
            except Exception as exc:  # noqa: BLE001
                log.warning("Pronostic %s indisponible : %s", key, exc)
        return extras

    def _apply_extras(self, key: str, extras: dict) -> None:
        if extras:
            self.state.races[key].update(extras)
            self._dirty = True

    def _apply_snapshot(self, key: str, slots_due: list, parts: dict, now: datetime) -> None:
        race = self.state.races[key]
        self._merge_horses(race, parts)
        race["snapshots"].append(
            {"slot": slots_due[-1].isoformat(), "taken_at": now.isoformat(), "odds": self._odds(parts)}
        )
        race["done_slots"].extend(s.isoformat() for s in slots_due)
        depart = datetime.fromisoformat(race["heure_depart"])
        if key not in self._push_done and slots_due[-1] >= depart - timedelta(minutes=cfg.PUSH_BEFORE_DEPART_MINUTES):
            self._push_done.add(key)  # relevé « T-5 » (ou le premier après si le T-5 a été manqué)
            self._push_pending = True
        self._dirty = True

    def _apply_result(self, key: str, course: dict, parts: dict, rapports: dict | None,
                      autres: dict | None, now: datetime) -> None:
        race = self.state.races[key]
        self._merge_horses(race, parts)
        race.update(parse_course_details(course))
        if rapports:
            race["rapports"] = rapports
        if autres:
            race["rapports_autres"] = autres
        race["last_result_poll"] = now.isoformat()
        if race["final_odds"] is None:  # 1re lecture après le départ = cotes finales
            race["final_odds"] = self._odds(parts)
        race["arrivee"] = {n: p["arrivee"] for n, p in parts.items() if p["arrivee"]}
        race["statut"] = course.get("statut", race["statut"])
        if course.get("arriveeDefinitive") or race["statut"].startswith("ARRIVEE_DEFINITIVE"):
            if not race.get("rapports"):
                race["rapports_tries"] = race.get("rapports_tries", 0) + 1
            # on attend (quelques relevés) la publication des rapports avant de clore la course
            if race.get("rapports") or race.get("rapports_tries", 0) >= cfg.RAPPORTS_MAX_TRIES:
                race["finished"] = True
                log.info("Arrivée définitive %s", key)
        self._dirty = True

    # ------------------------------------------------------------------ boucle
    def tick(self, now: datetime | None = None) -> None:
        now = now or self.clock()
        self.refresh_programme(now)
        snapshot_tasks, result_tasks = {}, []
        for key, race in self.state.races.items():
            if race["finished"]:
                continue
            depart = datetime.fromisoformat(race["heure_depart"])
            if self.window_start <= now <= self.window_end:
                due = due_slots(self._race_slots(race), set(race["done_slots"]), now)
                if due:
                    snapshot_tasks[key] = due
            if now >= depart + timedelta(seconds=cfg.RESULT_START_DELAY_SECONDS):
                last = race.get("last_result_poll")
                if not last or now - datetime.fromisoformat(last) >= timedelta(seconds=cfg.RESULT_POLL_SECONDS):
                    result_tasks.append(key)

        with ThreadPoolExecutor(max_workers=cfg.HTTP_MAX_WORKERS) as pool:
            snap_futures = {k: pool.submit(self._fetch_participants, k) for k in snapshot_tasks}
            res_futures = {k: pool.submit(self._fetch_result, k) for k in result_tasks}
            extra_futures = {k: pool.submit(self._fetch_extras, k) for k in snapshot_tasks}
            for key, fut in extra_futures.items():
                try:
                    self._apply_extras(key, fut.result())
                except Exception as exc:  # noqa: BLE001
                    log.warning("Données complémentaires %s impossibles : %s", key, exc)
            for key, fut in snap_futures.items():
                try:
                    self._apply_snapshot(key, snapshot_tasks[key], fut.result(), now)
                except Exception as exc:  # noqa: BLE001 - une course en erreur ne bloque pas les autres
                    log.warning("Relevé %s impossible : %s", key, exc)
            for key, fut in res_futures.items():
                try:
                    self._apply_result(key, *fut.result(), now)
                except Exception as exc:  # noqa: BLE001
                    log.warning("Résultat %s impossible : %s", key, exc)

        self.save_if_needed()

    def save_if_needed(self, force: bool = False) -> None:
        """Écrit le fichier du jour (le seul fichier produit par le projet)."""
        self._write_next_departure()
        if self._dirty or force:
            self.update_quality()
            self.state.save()
            self._dirty = False
            if self._push_pending:
                self._push_pending = False
                self._signal_push()

    def _write_next_departure(self) -> None:
        """Écrit (epoch) le prochain départ à venir dans `<signal>.next` : filet de sécurité du workflow,
        qui force une publication si le signal T-5 min a été perdu."""
        if not cfg.PUSH_SIGNAL_FILE:
            return
        now = self.clock()
        upcoming = []
        for race in self.state.races.values():
            try:
                dep = datetime.fromisoformat(race["heure_depart"])
            except (KeyError, TypeError, ValueError):
                continue
            if dep > now:
                upcoming.append(dep)
        if not upcoming:
            return
        try:
            nxt = cfg.PUSH_SIGNAL_FILE.with_name(cfg.PUSH_SIGNAL_FILE.name + ".next")
            nxt.parent.mkdir(parents=True, exist_ok=True)
            nxt.write_text(str(int(min(upcoming).timestamp())))
        except OSError as exc:
            log.warning("Ecriture du prochain depart impossible : %s", exc)

    def _signal_push(self) -> None:
        """Demande la publication immédiate du fichier du jour (fichier signal surveillé par le workflow)."""
        if cfg.PUSH_SIGNAL_FILE:
            try:
                cfg.PUSH_SIGNAL_FILE.parent.mkdir(parents=True, exist_ok=True)
                cfg.PUSH_SIGNAL_FILE.touch()
            except OSError as exc:
                log.warning("Signal de publication impossible : %s", exc)

    def update_quality(self) -> None:
        """Ajoute au fichier du jour les indicateurs de complétude (par course et pour la journée)."""
        for race in self.state.races.values():
            try:
                race["qualite"] = race_quality(race, self._race_slots(race), self.window_start, self.window_end)
            except Exception:  # noqa: BLE001 - un indicateur ne doit jamais empêcher l'écriture des données
                log.exception("Calcul de qualité impossible")
        self.state.data["qualite_jour"] = day_quality(self.state.races)

    def _register_run(self) -> None:
        runs = self.state.data.setdefault("runs", [])
        runs.append({"debut": self.clock().isoformat()})
        del runs[: -cfg.QUALITY_MAX_RUNS_KEPT]
        self._dirty = True

    def all_finished(self) -> bool:
        return bool(self.state.races) and all(r["finished"] for r in self.state.races.values())

    def too_early(self, now: datetime | None = None) -> bool:
        """Vrai si on est à plus de 10 min avant le début de la fenêtre (inutile de bloquer un job)."""
        return (now or self.clock()) < self.window_start - timedelta(minutes=10)

    def should_relay(self, now: datetime | None = None) -> bool:
        """Vrai si une nouvelle exécution doit prendre le relais (journée non terminée)."""
        now = now or self.clock()
        return not self.too_early(now) and now < self.results_deadline and not self.all_finished()

    def run(self, max_runtime_minutes: float | None = None) -> None:
        started = _time.monotonic()
        if self.too_early():
            log.info("Avant %s (Paris) : rien à faire, arrêt immédiat.", cfg.MONITOR_START)
            return
        self.refresh_programme(self.clock(), force=True)
        self._register_run()
        log.info("Extraction du %s (de %s à %s)", self.day, cfg.MONITOR_START, cfg.MONITOR_END)
        while True:
            now = self.clock()
            try:
                self.tick(now)
            except Exception:  # noqa: BLE001 - la boucle ne doit jamais s'arrêter sur une erreur ponctuelle
                log.exception("Erreur inattendue pendant le cycle")
            if now > self.results_deadline or (now > self.window_end and self.all_finished()):
                log.info("Fin de journée : arrêt.")
                break
            if self.all_finished():
                log.info("Toutes les courses sont terminées : arrêt.")
                break
            failing = getattr(self.client, "failing_minutes", lambda: 0.0)()
            if failing >= cfg.API_BLOCKED_ABORT_MINUTES:
                log.error("API PMU en échec continu depuis %.0f min (blocage de l'IP ?) : arrêt, "
                          "le relais redémarrera sur un autre runner.", failing)
                break
            if max_runtime_minutes and (_time.monotonic() - started) / 60 >= max_runtime_minutes:
                log.info("Durée maximale atteinte : arrêt (le relais reprendra le fichier sauvegardé).")
                break
            _time.sleep(cfg.LOOP_INTERVAL_SECONDS)
        self.save_if_needed(force=True)
