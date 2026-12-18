"""Client HTTP de l'API publique PMU (turfinfo)."""
import logging
import time as _time
from datetime import date

import requests

from . import config as cfg

log = logging.getLogger(__name__)


class PmuApiError(RuntimeError):
    pass


class PmuClient:
    def __init__(self, bases=None, timeout=None, retries=None):
        self.bases = bases or cfg.PMU_API_BASES
        self.timeout = timeout or cfg.HTTP_TIMEOUT_SECONDS
        self.retries = cfg.HTTP_RETRIES if retries is None else retries
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": cfg.USER_AGENT, "Accept": "application/json"})
        self._failing_since: float | None = None  # début de la série d'échecs en cours (None si tout va bien)

    def failing_minutes(self) -> float:
        """Durée (min) depuis laquelle toutes les requêtes échouent sans aucun succès entre-temps."""
        if self._failing_since is None:
            return 0.0
        return (_time.monotonic() - self._failing_since) / 60

    def _get(self, path: str):
        try:
            data = self._get_once(path)
        except PmuApiError:
            if self._failing_since is None:
                self._failing_since = _time.monotonic()
            raise
        self._failing_since = None
        return data

    def _get_once(self, path: str):
        last_error = None
        for base in self.bases:
            for attempt in range(self.retries + 1):
                try:
                    resp = self.session.get(f"{base}{path}", timeout=self.timeout)
                    resp.raise_for_status()
                    return resp.json()
                except (requests.RequestException, ValueError) as exc:
                    last_error = exc
                    _time.sleep(0.5 * (attempt + 1))
            log.warning("Hôte %s en échec pour %s : %s", base, path, last_error)
        raise PmuApiError(f"Échec de {path} : {last_error}")

    @staticmethod
    def _day(day: date) -> str:
        return day.strftime("%d%m%Y")

    def programme(self, day: date) -> dict:
        return self._get(f"/programme/{self._day(day)}")["programme"]

    def course(self, day: date, reunion: int, course: int) -> dict:
        return self._get(f"/programme/{self._day(day)}/R{reunion}/C{course}")

    def participants(self, day: date, reunion: int, course: int) -> list:
        data = self._get(f"/programme/{self._day(day)}/R{reunion}/C{course}/participants")
        return data.get("participants", [])

    def performances(self, day: date, reunion: int, course: int) -> dict:
        """Dernières courses courues par chaque partant (historique détaillé)."""
        return self._get(f"/programme/{self._day(day)}/R{reunion}/C{course}/performances-detaillees/pretty")

    def pronostics(self, day: date, reunion: int, course: int) -> dict:
        """Pronostic expert (sélection classée)."""
        return self._get(f"/programme/{self._day(day)}/R{reunion}/C{course}/pronostics")

    def rapports(self, day: date, reunion: int, course: int) -> list:
        """Rapports définitifs (disponibles après l'arrivée définitive)."""
        data = self._get(f"/programme/{self._day(day)}/R{reunion}/C{course}/rapports-definitifs")
        return data if isinstance(data, list) else []

