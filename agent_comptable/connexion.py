"""Connexion à La Banque Postale par Enable Banking : consentement d'accès aux comptes (AIS), en lecture seule.

Parcours :
1. `preparer_connexion()` : vérifie la configuration et dit ce qui sera demandé. Aucun appel, aucun effet.
2. `connecter()` (après ton « oui ») : POST /auth ; renvoie le lien de la banque où tu donnes ton consentement.
3. La banque te renvoie sur ENABLE_BANKING_REDIRECT_URL (page de l'agent chef) avec `code` et `state` ;
   l'agent chef appelle `finaliser_connexion(code, state)` : POST /sessions. Ton consentement à la banque vaut
   confirmation. La session (identifiant, uid des comptes, date de fin) est remise à l'agent chef, qui la range
   chiffrée dans son coffre ; les comptes (libellé et IBAN masqués) vont dans la base locale.
4. `preparer_deconnexion()` puis `deconnecter()` : DELETE /sessions/{id}, fin du consentement.

Le `state` est à usage unique et expire au bout d'une heure : un retour qui ne vient pas d'une demande de l'agent
est refusé.
"""
import datetime as dt
import hashlib
import json
import secrets

from agent_comptable import base, config, enable_banking
from agent_comptable.erreurs import ErreurComptable
from agent_comptable.masquage import journal, masquer_iban, masquer_texte

VALIDITE_STATE = 3600   # secondes


def maintenant():
    return dt.datetime.now(dt.timezone.utc)


def date_fr(iso):
    """« 2027-06-01T10:00:00+00:00 » -> « 01/06/2027 » (texte d'origine si illisible)."""
    try:
        return dt.date.fromisoformat(str(iso)[:10]).strftime("%d/%m/%Y")
    except ValueError:
        return str(iso)[:10] or "date inconnue"


def _verifier_configuration():
    manquants = config.manquants()
    if manquants:
        raise ErreurComptable("Configuration incomplète de l'agent comptable : " + ", ".join(manquants)
                              + " (carte « Configuration » du tableau de bord de l'agent chef).")
    config.url_retour()   # refuse une adresse non HTTPS


def _fin_demandee(max_secondes=None):
    secondes = config.duree_consentement() * 86400
    if isinstance(max_secondes, (int, float)) and max_secondes > 0:
        secondes = min(secondes, int(max_secondes))
    return (maintenant() + dt.timedelta(seconds=secondes)).replace(microsecond=0)


def preparer_connexion():
    """Ce qui sera demandé à la banque. Aucun appel réseau, aucune écriture."""
    _verifier_configuration()
    banque = config.banque()
    fin = _fin_demandee()
    return {
        "resume": (f"Je vais demander à {banque['name']}, par Enable Banking, un accès en LECTURE SEULE à tes comptes "
                   f"(soldes et opérations), valable jusqu'au {date_fr(fin.isoformat())} au plus (la banque peut "
                   "raccourcir cette durée). Aucun paiement ni virement n'est possible avec cet accès. "
                   "Tu recevras un lien pour donner ton consentement sur le site de la banque. On y va ?"),
        "banque": banque["name"],
        "valide_jusqu_au": fin.isoformat(),
    }


def connecter():
    """POST /auth : démarre l'autorisation et renvoie le lien de la banque. À appeler après ton « oui »."""
    _verifier_configuration()
    banque = config.banque()
    aspsp = enable_banking.banque(banque["name"], banque["country"])
    if aspsp is None:
        raise ErreurComptable(f"Banque introuvable chez Enable Banking : « {banque['name']} » ({banque['country']}). "
                              "Vérifie son nom exact (réglage ENABLE_BANKING_ASPSP).")
    if config.PSU_TYPE not in (aspsp.get("psu_types") or [config.PSU_TYPE]):
        raise ErreurComptable("Cette banque n'accepte pas les comptes de particuliers chez Enable Banking.")
    fin = _fin_demandee(aspsp.get("maximum_consent_validity"))
    state = secrets.token_urlsafe(24)
    limite = (maintenant() - dt.timedelta(seconds=VALIDITE_STATE)).isoformat()
    with base.connexion() as con:
        con.execute("DELETE FROM autorisations WHERE cree_le < ?", (limite,))
        con.execute("INSERT INTO autorisations(state, cree_le) VALUES(?, ?)", (state, maintenant().isoformat()))
    reponse = enable_banking.demarrer_autorisation(
        {"name": aspsp.get("name") or banque["name"], "country": banque["country"]},
        fin.isoformat(), state, config.url_retour())
    url = reponse.get("url")
    if not isinstance(url, str) or not url.startswith("https://"):
        raise ErreurComptable("Enable Banking n'a pas renvoyé de lien d'autorisation.")
    return {
        "resume": (f"Ouvre ce lien pour autoriser l'accès en lecture seule à tes comptes {banque['name']} "
                   f"(valable une heure) : {url}"),
        "url": url,
        "valide_jusqu_au": fin.isoformat(),
    }


def _cle_compte(compte):
    """Clé stable du compte : empreinte d'identification d'Enable Banking, sinon SHA-256 de l'IBAN, sinon uid."""
    ident = compte.get("identification_hash")
    if isinstance(ident, str) and ident:
        return "eb:" + hashlib.sha256(ident.encode()).hexdigest()[:32]
    iban = ((compte.get("account_id") or {}).get("iban") or "").replace(" ", "").upper()
    if iban:
        return "iban:" + hashlib.sha256(iban.encode()).hexdigest()[:32]
    return "uid:" + hashlib.sha256(str(compte.get("uid")).encode()).hexdigest()[:32]


def _libelle_compte(compte):
    """« Compte courant •••• 0143 » : nom du compte et 4 derniers caractères de l'IBAN, jamais l'IBAN complet."""
    nom = ""
    for champ in ("name", "product", "details"):
        valeur = compte.get(champ)
        if isinstance(valeur, str) and valeur.strip():
            nom = valeur.strip()[:60]
            break
    nom = nom or "Compte"
    iban = (compte.get("account_id") or {}).get("iban") or ""
    if iban:
        nom += " " + masquer_iban(iban)[4:].strip()
    return masquer_texte(nom)


def _enregistrer_session(valeur):
    """Range la session dans le coffre de l'agent chef (fonction fournie à configurer), et en mémoire."""
    config.retenir("ENABLE_BANKING_SESSION", valeur)
    enregistrer = config.enregistreur()
    if not enregistrer:
        return False
    try:
        enregistrer("ENABLE_BANKING_SESSION", valeur)
        return True
    except Exception as e:
        journal().warning("Enregistrement de la session dans le coffre impossible : %s", type(e).__name__)
        return False


def finaliser_connexion(code, state):
    """Retour de la banque : vérifie state, échange code contre une session (POST /sessions) et l'enregistre."""
    code, state = str(code or "").strip(), str(state or "").strip()
    if not code or len(code) > 2000 or not state or len(state) > 200:
        raise ErreurComptable("Retour de la banque incomplet : recommence la connexion.")
    limite = (maintenant() - dt.timedelta(seconds=VALIDITE_STATE)).isoformat()
    with base.connexion() as con:
        trouve = con.execute("SELECT cree_le FROM autorisations WHERE state = ?", (state,)).fetchone()
        con.execute("DELETE FROM autorisations WHERE state = ? OR cree_le < ?", (state, limite))
    if not trouve or trouve["cree_le"] < limite:
        raise ErreurComptable("Ce retour de la banque ne correspond à aucune demande en cours (ou elle a expiré) : "
                              "recommence la connexion.")
    reponse = enable_banking.creer_session(code)
    session_id = reponse.get("session_id")
    if not isinstance(session_id, str) or not session_id:
        raise ErreurComptable("Enable Banking n'a pas ouvert de session.")
    comptes = [c for c in reponse.get("accounts") or [] if isinstance(c, dict) and isinstance(c.get("uid"), str)]
    fin = str((reponse.get("access") or {}).get("valid_until") or "")
    lu = maintenant().isoformat()
    with base.connexion() as con:
        # Un compte qui n'est plus dans le consentement ne garde pas de solde affiché (son historique reste)
        cles = [_cle_compte(c) for c in comptes]
        con.execute("DELETE FROM soldes WHERE compte NOT IN (" + ",".join("?" * len(cles)) + ")", cles)
        for c in comptes:
            con.execute("INSERT INTO comptes(cle, uid, libelle, devise, ajoute_le) VALUES(?, ?, ?, ?, ?) "
                        "ON CONFLICT(cle) DO UPDATE SET uid = excluded.uid, libelle = excluded.libelle, "
                        "devise = excluded.devise",
                        (_cle_compte(c), c["uid"], _libelle_compte(c), str(c.get("currency") or "EUR")[:3], lu))
    session = {"session_id": session_id, "comptes": [c["uid"] for c in comptes], "valide_jusqu_au": fin}
    enregistree = _enregistrer_session(json.dumps(session))
    resume = (f"Connexion à {config.banque()['name']} réussie : {len(comptes)} compte(s) en lecture seule, "
              f"accès valable jusqu'au {date_fr(fin)}.")
    if not enregistree:
        resume += (" Attention : la session n'a pas pu être rangée dans le coffre de l'agent chef ; elle sera perdue "
                   "au prochain redémarrage.")
    if not comptes:
        resume += (" Aucun compte n'a été renvoyé : en mode restreint, seuls les comptes liés à l'application dans le "
                   "panneau d'Enable Banking sont visibles.")
    return {"resume": resume, "comptes": len(comptes), "valide_jusqu_au": fin, "session_enregistree": enregistree}


def preparer_deconnexion():
    """Ce que fera la déconnexion. Aucun appel, aucune écriture."""
    if not config.session():
        raise ErreurComptable("Aucune connexion bancaire active.")
    return {"resume": (f"Je vais fermer la session Enable Banking et mettre fin au consentement donné à "
                       f"{config.banque()['name']}. L'historique déjà enregistré reste dans la base locale de "
                       "l'agent comptable. On y va ?")}


def deconnecter():
    """DELETE /sessions/{id}, puis effacement de la session dans le coffre. À appeler après ton « oui »."""
    session = config.session()
    if not session:
        raise ErreurComptable("Aucune connexion bancaire active.")
    try:
        enable_banking.fermer_session(session["session_id"])
    except enable_banking.ErreurBanque as e:
        if e.statut not in (404, 410):   # session déjà fermée ou expirée : on efface quand même
            raise
    _enregistrer_session("")
    return {"resume": "Connexion bancaire fermée : l'agent comptable n'a plus accès à tes comptes."}
