"""Base locale de l'agent comptable (SQLite, sur le serveur) : la seule place des données bancaires.

Un compte est désigné par une clé stable (`cle` : empreinte d'identification donnée par Enable Banking, ou à
défaut empreinte SHA-256 de l'IBAN) : l'uid d'Enable Banking change à chaque nouvelle session.

Les opérations, libellés et soldes restent ici ; l'agent chef ne reçoit que des agrégats. Par minimisation,
l'IBAN complet n'est jamais enregistré (seulement sa forme masquée « FR76 •••• 0143 »), et les libellés sont
masqués (IBAN, numéros de carte ou de compte) avant d'être écrits. Fichier lisible par son seul propriétaire.
"""
import os
import sqlite3
import threading
from contextlib import contextmanager

from agent_comptable import config

_verrou = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS comptes (
    cle TEXT PRIMARY KEY,
    uid TEXT NOT NULL,
    libelle TEXT NOT NULL,
    devise TEXT NOT NULL DEFAULT 'EUR',
    ajoute_le TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS soldes (
    compte TEXT PRIMARY KEY,
    centimes INTEGER NOT NULL,
    devise TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT '',
    date_ref TEXT NOT NULL DEFAULT '',
    lu_le TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS operations (
    id TEXT PRIMARY KEY,
    compte TEXT NOT NULL,
    date TEXT NOT NULL,
    centimes INTEGER NOT NULL,
    devise TEXT NOT NULL,
    libelle TEXT NOT NULL,
    categorie TEXT NOT NULL,
    source TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS operations_date ON operations(date);
CREATE TABLE IF NOT EXISTS autorisations (
    state TEXT PRIMARY KEY,
    cree_le TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (
    cle TEXT PRIMARY KEY,
    valeur TEXT NOT NULL
);
"""


@contextmanager
def connexion():
    chemin = config.chemin_base()
    dossier = os.path.dirname(os.path.abspath(chemin))
    with _verrou:
        os.makedirs(dossier, mode=0o700, exist_ok=True)
        nouvelle = not os.path.exists(chemin)
        con = sqlite3.connect(chemin, timeout=10)
        try:
            if nouvelle:
                try:
                    os.chmod(chemin, 0o600)
                except OSError:
                    pass
            con.row_factory = sqlite3.Row
            con.executescript(SCHEMA)
            yield con
            con.commit()
        finally:
            con.close()


def lire_meta(cle, defaut=""):
    with connexion() as con:
        r = con.execute("SELECT valeur FROM meta WHERE cle = ?", (cle,)).fetchone()
    return r["valeur"] if r else defaut


def ecrire_meta(cle, valeur):
    with connexion() as con:
        con.execute("INSERT INTO meta(cle, valeur) VALUES(?, ?) ON CONFLICT(cle) DO UPDATE SET valeur = excluded.valeur",
                    (cle, valeur))
