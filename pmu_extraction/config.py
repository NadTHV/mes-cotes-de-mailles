"""
CONFIGURATION CENTRALE - TOUT ce qui est modifiable se trouve ICI.

Ce projet ne fait QUE l'extraction des données PMU : aucune statistique, aucune alerte.
Il ne contient aucun secret : le dossier de sortie est fourni par la variable d'environnement
OUTPUT_DIR (ou le fichier `.env`, voir `.env.example`).
"""
import os
from datetime import time
from pathlib import Path

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
load_dotenv(ROOT_DIR / ".env")

# --------------------------------------------------------------------------
# Fuseau horaire et plage de surveillance
# --------------------------------------------------------------------------
TIMEZONE = "Europe/Paris"
MONITOR_START = time(10, 0)  # début de l'extraction (heure de Paris)
MONITOR_END = time(22, 0)  # fin de l'extraction des cotes (heure de Paris)
OPENING_SNAPSHOT_TIME = time(10, 0)  # relevé de TOUTES les courses du jour à cette heure
RESULTS_GRACE_MINUTES = 90  # après MONITOR_END, on continue à récupérer les arrivées pendant X min

# --------------------------------------------------------------------------
# Calendrier des relevés de cotes, par course (minutes avant le départ)
# Chaque tuple = (minutes_avant_départ_début, minutes_avant_départ_fin, pas_en_minutes)
#   - 2h avant le départ puis toutes les 4 min jusqu'à 60 min avant
#   - puis toutes les 2 min jusqu'à 30 min avant
#   - puis toutes les minutes jusqu'au départ
# --------------------------------------------------------------------------
SCHEDULE_PHASES = [
    (120, 60, 4),
    (60, 30, 2),
    (30, 0, 1),
]

# --------------------------------------------------------------------------
# Source des données : API publique "turfinfo" du PMU (celle du site pmu.fr/turf)
# Les hôtes sont essayés dans l'ordre (repli automatique en cas d'échec).
# --------------------------------------------------------------------------
PMU_API_BASES = [
    "https://online.turfinfo.api.pmu.fr/rest/client/7",
    "https://offline.turfinfo.api.pmu.fr/rest/client/7",
]
HTTP_TIMEOUT_SECONDS = 15
HTTP_RETRIES = 2
# Si l'API échoue en continu (ex. 403 : adresse IP du runner bloquée) pendant cette durée, le run s'arrête
# pour que le relais redémarre sur un nouveau runner (autre adresse IP).
API_BLOCKED_ABORT_MINUTES = 10

HTTP_MAX_WORKERS = 8  # requêtes parallèles maximum
USER_AGENT = "Mozilla/5.0 (mes-cotes-de-mailles)"

# --------------------------------------------------------------------------
# Boucle d'extraction
# --------------------------------------------------------------------------
LOOP_INTERVAL_SECONDS = 15  # fréquence de réveil de la boucle principale
PROGRAMME_REFRESH_MINUTES = 30  # relecture du programme (horaires, nouvelles courses...)
RESULT_START_DELAY_SECONDS = 60  # 1re interrogation du résultat X s après l'heure de départ
RESULT_POLL_SECONDS = 120  # puis toutes les X s jusqu'à l'arrivée définitive
PRONOSTICS_MAX_TRIES = 6  # nb de tentatives max pour récupérer le pronostic expert d'une course
RAPPORTS_MAX_TRIES = 5  # nb de relevés max pour attendre les rapports définitifs avant de clore la course

# --------------------------------------------------------------------------
# Fichier de sortie : UN SEUL fichier par jour, qui contient toutes les données extraites
# (courses, chevaux, relevés de cotes, cotes finales, arrivée, rapports).
#   -> <OUTPUT_DIR>/aaaa_mm_jj_etat.json
# Même nom et même format que dans le projet privé pmu-suivi-cotes (dossier data/state) :
# il suffit de pointer OUTPUT_DIR vers ce dossier pour que le projet privé le relise.
# --------------------------------------------------------------------------
OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR") or ROOT_DIR / "data" / "extraction")
OUTPUT_FILE_SUFFIX = "etat"

# Publication immédiate : quand le relevé « T-5 min » d'une course est écrit, un fichier signal est créé
# (le workflow le surveille et pousse aussitôt le fichier du jour vers le dépôt de données).
PUSH_SIGNAL_FILE = Path(os.environ["PUSH_SIGNAL_FILE"]) if os.getenv("PUSH_SIGNAL_FILE") else None
PUSH_BEFORE_DEPART_MINUTES = 5

# --------------------------------------------------------------------------
# Libellés
# --------------------------------------------------------------------------
COUNTRY_FRANCE_CODE = "FRA"
LABEL_FRANCE = "France"
LABEL_ABROAD = "Étranger"
DISCIPLINE_LABELS = {
    "ATTELE": "Trot attelé",
    "MONTE": "Trot monté",
    "PLAT": "Plat",
    "HAIE": "Obstacle",
    "STEEPLECHASE": "Obstacle",
    "CROSS": "Obstacle",
}
SEX_LABELS = {"MALES": "Mâle", "FEMELLES": "Femelle", "HONGRES": "Hongre"}

# --------------------------------------------------------------------------
# Qualité / complétude des données. Indicateurs ajoutés au fichier du jour :
# "qualite" par course, "qualite_jour" pour la journée, "runs" = heures de démarrage des relais.
# Ils servent à filtrer les statistiques : une course est "COMPLET" si tous les critères sont remplis.
# --------------------------------------------------------------------------
QUALITY_MIN_COVERAGE_PCT = 80  # % minimum de relevés pris avant le départ (vs calendrier théorique)
QUALITY_MIN_FIRST_SNAPSHOT_MINUTES = 120  # le 1er relevé doit avoir lieu au moins X min avant le départ
QUALITY_FIRST_SNAPSHOT_TOLERANCE_MINUTES = 15  # tolérance sur le 1er relevé (démarrage un peu tardif)
QUALITY_MAX_LAG_SECONDS = 90  # un relevé pris plus de X s après son horaire théorique est "en retard"
QUALITY_REQUIRE_RAPPORTS = True  # exiger les rapports (Simple Gagnant/Placé) pour déclarer une course complète
QUALITY_MAX_RUNS_KEPT = 50  # nb max de démarrages de relais conservés dans "runs"
