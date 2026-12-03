"""Configuration de l'agent comptable : fournie par l'agent chef, jamais par un fichier .env.

L'agent comptable tourne dans le processus de l'agent chef (bibliothèque). L'agent chef garde ces réglages
chiffrés dans son coffre (configuration.py, clé CONFIG_MASTER_KEY) et les donne à l'agent de l'une de ces façons :
1. de préférence, `agent_comptable.configurer(valeurs, enregistrer=..., classer=...)` : les valeurs restent dans
   la mémoire de ce module, hors de os.environ (les sous-processus de l'agent chef ne voient donc pas la clé privée) ;
2. à défaut, les variables d'environnement du processus de l'agent chef (chargées depuis son coffre).

Les valeurs passées à `configurer` priment sur l'environnement. Aucun réglage n'est écrit sur disque par ce module.
La session Enable Banking (ENABLE_BANKING_SESSION) est la seule valeur que l'agent écrit lui-même : après ton
autorisation à la banque, il la remet à l'agent chef par la fonction `enregistrer(nom, valeur)` fournie à
`configurer`, qui la range dans son coffre.
"""
import json
import os
import re
from decimal import Decimal, InvalidOperation

from agent_comptable.erreurs import ErreurComptable

API = "https://api.enablebanking.com"
PSU_TYPE = "personal"
ASPSP_DEFAUT = "La Banque Postale"
PAYS_DEFAUT = "FR"
DUREE_CONSENTEMENT_DEFAUT = 180    # jours ; plafonnée par la banque (maximum_consent_validity)

# Réglages attendus, sans valeur : l'agent chef en tire son formulaire (carte « Configuration » > Agent comptable)
SCHEMA = {
    "agent": "comptable",
    "description": ("Réglages de l'agent comptable (lecture seule des comptes de La Banque Postale par Enable "
                    "Banking). L'application Enable Banking se crée dans son panneau de contrôle, en mode restreint, "
                    "avec tes propres comptes liés."),
    "champs": {
        "ENABLE_BANKING_APP_ID": {
            "libelle": "Enable Banking : identifiant de l'application", "secret": False, "obligatoire": True,
            "aide": "Panneau de contrôle d'Enable Banking > Applications. Sert de « kid » du jeton JWT."},
        "ENABLE_BANKING_PRIVATE_KEY": {
            "libelle": "Enable Banking : clé privée RSA (PEM)", "secret": True, "obligatoire": True,
            "aide": "Fichier .pem téléchargé à la création de l'application, collé en entier (« -----BEGIN PRIVATE KEY----- »)."},
        "ENABLE_BANKING_REDIRECT_URL": {
            "libelle": "Enable Banking : URL de retour (HTTPS)", "secret": False, "obligatoire": True,
            "aide": "Exactement l'URL déclarée dans l'application Enable Banking ; elle mène à la page de retour de l'agent chef."},
        "ENABLE_BANKING_ASPSP": {
            "libelle": "Banque (nom de l'ASPSP)", "secret": False, "defaut": ASPSP_DEFAUT},
        "ENABLE_BANKING_PAYS": {
            "libelle": "Pays de la banque", "secret": False, "defaut": PAYS_DEFAUT},
        "ENABLE_BANKING_SESSION": {
            "libelle": "Session Enable Banking (écrite par l'agent après ton autorisation)", "secret": True,
            "aide": "Rien à saisir : l'agent comptable l'enregistre lui-même quand tu reviens de la banque."},
        "COMPTABLE_SEUIL_SOLDE_BAS": {
            "libelle": "Seuil d'alerte de solde bas (euros)", "secret": False, "defaut": "0",
            "aide": "Une alerte est levée quand le solde d'un compte passe sous ce montant."},
        "COMPTABLE_BUDGETS": {
            "libelle": "Budgets mensuels par catégorie (euros)", "secret": False,
            "aide": "JSON, par exemple {\"alimentation\": 400, \"transport\": 120}, ou « alimentation=400; transport=120 »."},
        "COMPTABLE_DUREE_CONSENTEMENT_JOURS": {
            "libelle": "Durée demandée pour le consentement (jours)", "secret": False,
            "defaut": str(DUREE_CONSENTEMENT_DEFAUT)},
    },
}

_memoire = {"valeurs": {}, "enregistrer": None, "classer": None}


class ErreurConfiguration(ErreurComptable):
    pass


def configurer(valeurs=None, enregistrer=None, classer=None):
    """Remplace la configuration en mémoire. valeurs : {NOM: valeur} ; enregistrer(nom, valeur) range une valeur
    dans le coffre de l'agent chef (valeur vide = suppression) ; classer(consigne) -> JSON, modèle de langage."""
    propres = {}
    for nom, valeur in (valeurs or {}).items():
        if isinstance(valeur, str) and (nom in SCHEMA["champs"] or nom == "COMPTABLE_DB"):
            propres[nom] = valeur
    _memoire["valeurs"] = propres
    _memoire["enregistrer"] = enregistrer if callable(enregistrer) else None
    _memoire["classer"] = classer if callable(classer) else None
    return {"resume": f"Configuration de l'agent comptable chargée : {len(propres)} réglage(s).",
            "reglages": sorted(propres)}


def lire(nom, defaut=""):
    if nom in _memoire["valeurs"]:
        valeur = _memoire["valeurs"][nom]
    else:
        valeur = os.environ.get(nom, "")
    valeur = (valeur or "").strip()
    return valeur if valeur else defaut


def enregistreur():
    return _memoire["enregistrer"]


def classeur():
    return _memoire["classer"]


def retenir(nom, valeur):
    """Met à jour la valeur en mémoire (la session, après l'autorisation ou la déconnexion)."""
    _memoire["valeurs"][nom] = valeur


# ---------- réglages ----------
def app_id():
    return lire("ENABLE_BANKING_APP_ID")


def cle_privee():
    return lire("ENABLE_BANKING_PRIVATE_KEY")


def url_retour():
    url = lire("ENABLE_BANKING_REDIRECT_URL")
    if url and not url.lower().startswith("https://"):
        raise ErreurConfiguration("ENABLE_BANKING_REDIRECT_URL doit être une adresse HTTPS.")
    return url


def banque():
    return {"name": lire("ENABLE_BANKING_ASPSP", ASPSP_DEFAUT), "country": lire("ENABLE_BANKING_PAYS", PAYS_DEFAUT).upper()}


def manquants():
    """Réglages obligatoires absents (noms seulement)."""
    return [n for n, c in SCHEMA["champs"].items() if c.get("obligatoire") and not lire(n)]


def duree_consentement():
    try:
        jours = int(lire("COMPTABLE_DUREE_CONSENTEMENT_JOURS", str(DUREE_CONSENTEMENT_DEFAUT)))
    except ValueError:
        jours = DUREE_CONSENTEMENT_DEFAUT
    return max(1, min(jours, 730))


def _montant(texte, nom):
    try:
        valeur = Decimal(str(texte).replace(",", ".").replace(" ", "").replace("€", ""))
    except InvalidOperation:
        raise ErreurConfiguration(f"{nom} : montant illisible.") from None
    if not valeur.is_finite():
        raise ErreurConfiguration(f"{nom} : montant illisible.")
    return valeur


def seuil_solde_bas():
    return _montant(lire("COMPTABLE_SEUIL_SOLDE_BAS", "0"), "COMPTABLE_SEUIL_SOLDE_BAS")


def budgets():
    """{catégorie: Decimal} depuis COMPTABLE_BUDGETS (JSON ou « cat=montant; cat=montant »)."""
    brut = lire("COMPTABLE_BUDGETS")
    if not brut:
        return {}
    if brut.startswith("{"):
        try:
            paires = json.loads(brut)
        except ValueError:
            raise ErreurConfiguration("COMPTABLE_BUDGETS : JSON illisible.") from None
        if not isinstance(paires, dict):
            raise ErreurConfiguration("COMPTABLE_BUDGETS : objet JSON attendu.")
        paires = list(paires.items())
    else:
        paires = [p.split("=", 1) for p in re.split(r"[;,\n]", brut) if "=" in p]
    sortie = {}
    for cat, montant in paires:
        cat = str(cat).strip().lower()
        if cat:
            sortie[cat] = abs(_montant(montant, "COMPTABLE_BUDGETS"))
    return sortie


def chemin_base():
    """Base locale de l'agent (données bancaires) : COMPTABLE_DB, sinon <DATA_DIR>/comptable/comptable.sqlite3.
    Sur le serveur P2, DATA_DIR vaut /data dans le conteneur de l'agent chef (volume donnees/agent-manager)."""
    chemin = lire("COMPTABLE_DB")
    if chemin:
        return chemin
    return os.path.join(os.environ.get("DATA_DIR") or "donnees", "comptable", "comptable.sqlite3")


# ---------- session Enable Banking ----------
def session():
    """{"session_id", "comptes": [uid…], "valide_jusqu_au": "AAAA-MM-JJ…"} ou None."""
    brut = lire("ENABLE_BANKING_SESSION")
    if not brut:
        return None
    try:
        donnees = json.loads(brut)
    except ValueError:
        return None
    if not isinstance(donnees, dict) or not isinstance(donnees.get("session_id"), str):
        return None
    comptes = [c for c in donnees.get("comptes") or [] if isinstance(c, str) and c]
    return {"session_id": donnees["session_id"], "comptes": comptes,
            "valide_jusqu_au": str(donnees.get("valide_jusqu_au") or "")}
