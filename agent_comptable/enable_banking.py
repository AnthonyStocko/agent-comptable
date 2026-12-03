"""Client de l'API d'Enable Banking, limité à l'accès aux informations de compte (AIS), en lecture seule.

Documentation vérifiée : https://enablebanking.com/docs/api/reference/
- authentification : JWT RS256 (agent_comptable/signature.py) dans « Authorization: Bearer … » ;
- GET /aspsps : banques disponibles (nom, pays, maximum_consent_validity en secondes) ;
- POST /auth : début de l'autorisation (access.valid_until, aspsp, state, redirect_url, psu_type) -> url ;
- POST /sessions : échange du code reçu au retour de la banque -> session_id, accounts (uid…), access ;
- GET /sessions/{id} : état de la session ; DELETE /sessions/{id} : fin de la session et du consentement ;
- GET /accounts/{uid}/balances, /transactions (date_from, continuation_key), /details.

LISTE BLANCHE. Seules les routes de ROUTES peuvent être appelées ; toute autre route, et toute route qui contient
« payment », est refusée avant le moindre appel réseau. Aucun endpoint de paiement n'est jamais appelé.
"""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from agent_comptable import config, signature
from agent_comptable.erreurs import ErreurComptable
from agent_comptable.masquage import journal

_ID = r"[A-Za-z0-9-]{1,64}"
ROUTES = (
    ("GET", re.compile(r"/aspsps")),
    ("POST", re.compile(r"/auth")),
    ("POST", re.compile(r"/sessions")),
    ("GET", re.compile(r"/sessions/" + _ID)),
    ("DELETE", re.compile(r"/sessions/" + _ID)),
    ("GET", re.compile(r"/accounts/" + _ID + r"/balances")),
    ("GET", re.compile(r"/accounts/" + _ID + r"/transactions")),
    ("GET", re.compile(r"/accounts/" + _ID + r"/details")),
)
DELAI = 30
TAILLE_MAX = 5_000_000


class ErreurBanque(ErreurComptable):
    """Appel refusé ou en échec. Le message ne contient ni jeton, ni clé, ni donnée bancaire."""

    def __init__(self, message, statut=None, code=""):
        super().__init__(message)
        self.statut = statut
        self.code = code


def route_autorisee(methode, chemin):
    if "payment" in chemin.lower():
        return False
    return any(m == methode and r.fullmatch(chemin) for m, r in ROUTES)


def _envoyer(methode, url, entetes, corps, delai):
    """Transport HTTP (remplacé par un simulateur dans les tests). Renvoie (statut, octets)."""
    req = urllib.request.Request(url, data=corps, method=methode, headers=entetes)
    try:
        with urllib.request.urlopen(req, timeout=delai) as r:
            return r.status, r.read(TAILLE_MAX + 1)
    except urllib.error.HTTPError as e:
        try:
            contenu = e.read(65536)
        except Exception:
            contenu = b""
        return e.code, contenu


def _code_erreur(contenu):
    """Code d'erreur texte d'Enable Banking (champ « error »), seulement s'il a la forme d'un code."""
    try:
        donnees = json.loads(contenu.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, AttributeError):
        return ""
    code = donnees.get("error") if isinstance(donnees, dict) else None
    return code if isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{2,60}", code) else ""


def appeler(methode, chemin, params=None, corps=None):
    """Appel authentifié à l'API. Refuse toute route hors liste blanche, avant de signer quoi que ce soit."""
    methode = methode.upper()
    if not route_autorisee(methode, chemin):
        raise ErreurBanque("Appel refusé : cette route d'Enable Banking n'est pas autorisée (lecture seule des comptes).")
    if not config.app_id() or not config.cle_privee():
        raise ErreurBanque("Enable Banking n'est pas configuré (identifiant de l'application ou clé privée absents).")
    try:
        jwt = signature.jeton(config.app_id(), config.cle_privee())
    except signature.ErreurCle as e:
        raise ErreurBanque(f"Clé privée Enable Banking inutilisable : {e}.") from None
    url = config.API + chemin
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
    entetes = {"Authorization": "Bearer " + jwt, "Accept": "application/json", "User-Agent": "agent-comptable"}
    donnees = None
    if corps is not None:
        donnees = json.dumps(corps).encode("utf-8")
        entetes["Content-Type"] = "application/json"
    try:
        statut, contenu = _envoyer(methode, url, entetes, donnees, DELAI)
    except (urllib.error.URLError, OSError, TimeoutError) as e:
        journal().warning("Enable Banking injoignable (%s %s) : %s", methode, chemin.split("/")[1], type(e).__name__)
        raise ErreurBanque("Enable Banking est injoignable pour le moment.") from None
    if statut >= 400:
        code = _code_erreur(contenu)
        journal().warning("Enable Banking : %s /%s -> %s %s", methode, chemin.split("/")[1], statut, code)
        if statut == 429:
            message = ("La banque limite les consultations sans ta présence (quelques-unes par jour) : "
                       "réessaie plus tard.")
        elif statut in (401, 403):
            message = ("Accès refusé par Enable Banking : vérifie l'application (identifiant, clé, comptes liés en "
                       "mode restreint) ou reconnecte la banque.")
        else:
            message = f"Enable Banking a répondu {statut}."
        raise ErreurBanque(message + (f" ({code})" if code else ""), statut, code)
    if len(contenu or b"") > TAILLE_MAX:
        raise ErreurBanque("Réponse d'Enable Banking trop volumineuse.")
    if not contenu:
        return {}
    try:
        reponse = json.loads(contenu.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise ErreurBanque("Réponse d'Enable Banking illisible.") from None
    return reponse if isinstance(reponse, dict) else {}


# ---------- appels utilisés par l'agent ----------
def banque(nom, pays):
    """L'ASPSP demandée, depuis GET /aspsps?country=…&psu_type=personal, ou None si elle n'y est pas."""
    reponse = appeler("GET", "/aspsps", params={"country": pays, "psu_type": config.PSU_TYPE})
    for a in reponse.get("aspsps") or []:
        if isinstance(a, dict) and str(a.get("name", "")).casefold() == nom.casefold() \
                and str(a.get("country", "")).upper() == pays:
            return a
    return None


def demarrer_autorisation(aspsp, valide_jusqu_au, state, url_retour):
    """POST /auth : renvoie l'adresse de la banque où donner ton consentement (accès aux comptes seulement)."""
    corps = {"access": {"valid_until": valide_jusqu_au}, "aspsp": aspsp, "state": state,
             "redirect_url": url_retour, "psu_type": config.PSU_TYPE}
    return appeler("POST", "/auth", corps=corps)


def creer_session(code):
    """POST /sessions avec le code reçu au retour de la banque."""
    return appeler("POST", "/sessions", corps={"code": code})


def lire_session(session_id):
    return appeler("GET", "/sessions/" + session_id)


def fermer_session(session_id):
    return appeler("DELETE", "/sessions/" + session_id)


def soldes(uid):
    return appeler("GET", f"/accounts/{uid}/balances").get("balances") or []


def transactions(uid, date_from, pages_max=50):
    """Toutes les opérations depuis date_from, page par page (continuation_key)."""
    sortie, cle = [], None
    for _ in range(pages_max):
        reponse = appeler("GET", f"/accounts/{uid}/transactions",
                          params={"date_from": date_from, "continuation_key": cle})
        sortie.extend(t for t in reponse.get("transactions") or [] if isinstance(t, dict))
        cle = reponse.get("continuation_key")
        if not cle:
            break
    return sortie
