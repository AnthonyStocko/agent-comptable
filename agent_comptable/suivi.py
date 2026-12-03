"""Synchronisation des comptes (lecture seule) et agrégats renvoyés à l'agent chef.

`synchroniser` lit soldes et opérations chez Enable Banking (GET seulement) et les range dans la base locale :
c'est la seule écriture, et elle reste chez l'agent comptable, d'où l'absence de confirmation (comme les écritures
d'agent-emploi dans sa propre base). Les banques limitent les consultations faites sans toi (DSP2 : quelques-unes
par jour et par compte) : une nouvelle lecture n'est faite que si la précédente a plus de INTERVALLE_MIN heures,
sauf `forcer=True`.

`soldes`, `budget`, `alertes` et `etat` ne lisent que la base locale et ne renvoient que des agrégats : solde par
compte (nom et 4 derniers caractères), totaux par catégorie, alertes. Jamais une opération, un libellé ni un IBAN.
"""
import datetime as dt
import hashlib
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from agent_comptable import base, categories, config, enable_banking
from agent_comptable.connexion import date_fr, maintenant
from agent_comptable.erreurs import ErreurComptable
from agent_comptable.masquage import journal, masquer_texte

INTERVALLE_MIN = 6        # heures entre deux lectures automatiques
JOURS_INITIAUX = 90       # historique lu à la première synchronisation
RECOUVREMENT = 10         # jours relus avant la dernière opération connue (opérations comptabilisées en retard)
ALERTE_CONSENTEMENT = 14  # jours avant la fin du consentement
ALERTE_SYNCHRO = 3        # jours sans synchronisation
# Types de solde préférés (ISO 20022) : disponible en cours de journée, disponible clôturé, prévisionnel, comptable
TYPES_SOLDE = ("ITAV", "CLAV", "XPCD", "ITBD", "CLBD", "OPAV", "OPBD")


def montant_fr(centimes, devise="EUR"):
    """123456 -> « 1 234,56 € »."""
    signe = "-" if centimes < 0 else ""
    entier, cents = divmod(abs(int(centimes)), 100)
    groupes = f"{entier:,}".replace(",", " ")
    symbole = "€" if devise == "EUR" else devise
    return f"{signe}{groupes},{cents:02d} {symbole}"


def _centimes(montant):
    try:
        valeur = Decimal(str(montant))
    except (InvalidOperation, ValueError):
        return None
    if not valeur.is_finite():
        return None
    return int((valeur * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _session_valide():
    session = config.session()
    if not session:
        raise ErreurComptable("Aucune connexion bancaire active : demande d'abord « connecte La Banque Postale ».")
    if not session["comptes"]:
        raise ErreurComptable("La connexion bancaire ne donne accès à aucun compte : en mode restreint, lie tes comptes "
                              "à l'application dans le panneau d'Enable Banking, puis reconnecte la banque.")
    fin = session["valide_jusqu_au"]
    if fin and fin[:10] < maintenant().date().isoformat():
        raise ErreurComptable(f"Le consentement donné à la banque a expiré le {date_fr(fin)} : reconnecte la banque.")
    return session


# ---------- lecture chez Enable Banking ----------
def _choisir_solde(soldes):
    valides = [s for s in soldes if isinstance(s, dict) and _centimes((s.get("balance_amount") or {}).get("amount")) is not None]
    if not valides:
        return None
    rang = {t: i for i, t in enumerate(TYPES_SOLDE)}
    return min(valides, key=lambda s: rang.get(s.get("balance_type"), len(rang)))


def _operation(t):
    """Transaction Enable Banking -> {date, centimes, devise, libelle} masquée, ou None (non comptabilisée)."""
    if t.get("status") not in (None, "", "BOOK"):
        return None
    montant = t.get("transaction_amount") or {}
    centimes = _centimes(montant.get("amount"))
    date = t.get("booking_date") or t.get("value_date") or t.get("transaction_date")
    if centimes is None or not isinstance(date, str):
        return None
    centimes = abs(centimes)
    if t.get("credit_debit_indicator") == "DBIT" or (t.get("credit_debit_indicator") is None
                                                       and str(montant.get("amount", "")).startswith("-")):
        centimes = -centimes
    morceaux = [r for r in t.get("remittance_information") or [] if isinstance(r, str)]
    if not morceaux:
        partie = t.get("creditor") if centimes < 0 else t.get("debtor")
        if isinstance(partie, dict) and isinstance(partie.get("name"), str):
            morceaux = [partie["name"]]
    libelle = " ".join(" ".join(morceaux).split())[:200] or "Opération"
    return {"date": date[:10], "centimes": centimes, "devise": str(montant.get("currency") or "EUR")[:3],
            "libelle": masquer_texte(libelle), "reference": t.get("entry_reference") or t.get("transaction_id")}


def _identifiant(compte, op, vus):
    if isinstance(op["reference"], str) and op["reference"]:
        brut = f"{compte}|ref|{op['reference']}"
    else:
        brut = f"{compte}|{op['date']}|{op['centimes']}|{op['libelle']}"
        vus[brut] = vus.get(brut, 0) + 1      # deux opérations identiques le même jour restent distinctes
        brut += f"|{vus[brut]}"
    return hashlib.sha256(brut.encode()).hexdigest()


def synchroniser(forcer=False, jours=JOURS_INITIAUX):
    """Lit soldes et opérations de chaque compte et les range dans la base locale. Renvoie des compteurs."""
    session = _session_valide()
    derniere = base.lire_meta("derniere_synchro")
    if derniere and not forcer:
        try:
            ecart = maintenant() - dt.datetime.fromisoformat(derniere)
        except ValueError:
            ecart = dt.timedelta(days=1)
        if ecart < dt.timedelta(hours=INTERVALLE_MIN):
            return {"resume": (f"Comptes déjà lus il y a moins de {INTERVALLE_MIN} heures : la banque limite les "
                               "consultations, j'utilise les données enregistrées."),
                    "comptes": len(session["comptes"]), "nouvelles_operations": 0, "deja_a_jour": True}
    jours = max(1, min(int(jours), 730))
    with base.connexion() as con:
        cles = {r["uid"]: r["cle"] for r in con.execute("SELECT uid, cle FROM comptes")}
    nouvelles, lus, erreur = [], 0, None
    for uid in session["comptes"]:
        compte = cles.get(uid) or ("uid:" + hashlib.sha256(uid.encode()).hexdigest()[:32])
        try:
            solde = _choisir_solde(enable_banking.soldes(uid))
            with base.connexion() as con:
                r = con.execute("SELECT MAX(date) AS d FROM operations WHERE compte = ?", (compte,)).fetchone()
            debut = maintenant().date() - dt.timedelta(days=jours)
            if r and r["d"]:
                try:
                    debut = max(debut, dt.date.fromisoformat(r["d"]) - dt.timedelta(days=RECOUVREMENT))
                except ValueError:
                    pass
            brutes = enable_banking.transactions(uid, debut.isoformat())
        except enable_banking.ErreurBanque as e:
            erreur = e
            if e.statut == 429:
                break
            continue
        lus += 1
        ops, vus = [], {}
        for t in brutes:
            op = _operation(t)
            if op:
                op["id"], op["compte"] = _identifiant(compte, op, vus), compte
                ops.append(op)
        with base.connexion() as con:
            if solde:
                montant = solde.get("balance_amount") or {}
                con.execute("INSERT INTO soldes(compte, centimes, devise, type, date_ref, lu_le) VALUES(?, ?, ?, ?, ?, ?) "
                            "ON CONFLICT(compte) DO UPDATE SET centimes = excluded.centimes, devise = excluded.devise, "
                            "type = excluded.type, date_ref = excluded.date_ref, lu_le = excluded.lu_le",
                            (compte, _centimes(montant.get("amount")), str(montant.get("currency") or "EUR")[:3],
                             str(solde.get("balance_type") or "")[:8], str(solde.get("reference_date") or "")[:10],
                             maintenant().isoformat()))
            connus = set()
            for i in range(0, len(ops), 500):   # déjà enregistrées : ni recomptées, ni renvoyées au modèle
                lot = [o["id"] for o in ops[i:i + 500]]
                connus.update(r["id"] for r in con.execute(
                    "SELECT id FROM operations WHERE id IN (" + ",".join("?" * len(lot)) + ")", lot))
        nouvelles.extend(o for o in ops if o["id"] not in connus)
    categories.classer(nouvelles)
    with base.connexion() as con:
        con.executemany("INSERT OR IGNORE INTO operations(id, compte, date, centimes, devise, libelle, categorie, source) "
                        "VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
                        [(o["id"], o["compte"], o["date"], o["centimes"], o["devise"], o["libelle"], o["categorie"],
                          o["source"]) for o in nouvelles])
    if lus:
        base.ecrire_meta("derniere_synchro", maintenant().isoformat())
    if erreur and not lus:
        raise erreur
    journal().info("Synchronisation : %s compte(s) lu(s), %s nouvelle(s) opération(s).", lus, len(nouvelles))
    resume = f"Comptes à jour : {lus} compte(s) lu(s), {len(nouvelles)} nouvelle(s) opération(s) enregistrée(s)."
    if erreur:
        resume += f" Certains comptes n'ont pas pu être lus : {erreur}"
    return {"resume": resume, "comptes": lus, "nouvelles_operations": len(nouvelles), "deja_a_jour": False}


# ---------- agrégats (base locale seulement) ----------
def soldes():
    """Solde de chaque compte (nom et 4 derniers caractères) et total."""
    with base.connexion() as con:
        lignes = con.execute("SELECT c.libelle, s.centimes, s.devise, s.date_ref, s.lu_le FROM soldes s "
                             "JOIN comptes c ON c.cle = s.compte ORDER BY c.libelle").fetchall()
    if not lignes:
        return {"resume": "Aucun solde enregistré : connecte la banque puis lance une synchronisation.",
                "comptes": [], "total": None}
    comptes = [{"compte": r["libelle"], "solde": f"{r['centimes'] / 100:.2f}", "devise": r["devise"],
                "date": r["date_ref"] or r["lu_le"][:10]} for r in lignes]
    euros = [r["centimes"] for r in lignes if r["devise"] == "EUR"]
    lignes_texte = [f"- {r['libelle']} : {montant_fr(r['centimes'], r['devise'])}" for r in lignes]
    total = sum(euros)
    resume = "Soldes :\n" + "\n".join(lignes_texte)
    if len(euros) > 1:
        resume += f"\nTotal : {montant_fr(total)}"
    resume += f"\n(lus le {date_fr(max(r['lu_le'] for r in lignes))})"
    return {"resume": resume, "comptes": comptes, "total": f"{total / 100:.2f}"}


def _mois(mois):
    if not mois:
        return maintenant().strftime("%Y-%m")
    mois = str(mois).strip()
    try:
        dt.date.fromisoformat(mois + "-01")
    except ValueError:
        raise ErreurComptable("Mois attendu au format AAAA-MM (par exemple 2026-11).") from None
    return mois


def _totaux(mois):
    with base.connexion() as con:
        lignes = con.execute("SELECT categorie, SUM(centimes) AS total FROM operations "
                             "WHERE substr(date, 1, 7) = ? AND devise = 'EUR' GROUP BY categorie", (mois,)).fetchall()
    return {r["categorie"]: int(r["total"]) for r in lignes}


def budget(mois=None):
    """Dépenses du mois par catégorie, comparées aux budgets ; revenus du mois. Totaux seulement."""
    mois = _mois(mois)
    totaux = _totaux(mois)
    budgets = config.budgets()
    revenus = sum(v for v in totaux.values() if v > 0)
    depenses = {c: -v for c, v in totaux.items() if v < 0}
    lignes, alertes, detail = [], [], {}
    for cat in sorted(set(depenses) | set(budgets), key=lambda c: -depenses.get(c, 0)):
        depense = depenses.get(cat, 0)
        prevu = budgets.get(cat)
        info = {"depense": f"{depense / 100:.2f}"}
        texte = f"- {cat} : {montant_fr(depense)}"
        if prevu is not None:
            prevu_c = int(prevu * 100)
            info.update(budget=f"{prevu_c / 100:.2f}", reste=f"{(prevu_c - depense) / 100:.2f}")
            texte += f" sur {montant_fr(prevu_c)}"
            if prevu_c and depense > prevu_c:
                alertes.append(f"Budget « {cat} » dépassé de {montant_fr(depense - prevu_c)}.")
                texte += " ⚠️ dépassé"
            elif prevu_c and depense >= prevu_c * 0.9:
                alertes.append(f"Budget « {cat} » presque atteint ({depense * 100 // prevu_c} %).")
        detail[cat] = info
        lignes.append(texte)
    total = sum(depenses.values())
    if not totaux:
        resume = f"Aucune opération enregistrée pour {mois}."
    else:
        resume = (f"Budget {mois} : {montant_fr(total)} de dépenses, {montant_fr(revenus)} de revenus.\n"
                  + "\n".join(lignes))
    if alertes:
        resume += "\n" + "\n".join(alertes)
    return {"resume": resume, "mois": mois, "depenses": f"{total / 100:.2f}", "revenus": f"{revenus / 100:.2f}",
            "categories": detail, "alertes": alertes}


def alertes():
    """Solde bas, budgets dépassés du mois, consentement bientôt expiré, données anciennes."""
    liste = []
    seuil = int(config.seuil_solde_bas() * 100)
    with base.connexion() as con:
        bas = con.execute("SELECT c.libelle, s.centimes, s.devise FROM soldes s JOIN comptes c ON c.cle = s.compte "
                          "WHERE s.centimes < ? ORDER BY c.libelle", (seuil,)).fetchall()
    for r in bas:
        liste.append({"type": "solde_bas", "message": f"Solde bas sur {r['libelle']} : {montant_fr(r['centimes'], r['devise'])} "
                                                       f"(seuil {montant_fr(seuil)})."})
    for message in budget()["alertes"]:
        liste.append({"type": "budget", "message": message})
    session = config.session()
    if session and session["valide_jusqu_au"]:
        try:
            reste = (dt.date.fromisoformat(session["valide_jusqu_au"][:10]) - maintenant().date()).days
        except ValueError:
            reste = None
        if reste is not None and reste < 0:
            liste.append({"type": "consentement", "message": "Le consentement donné à la banque a expiré : reconnecte la banque."})
        elif reste is not None and reste <= ALERTE_CONSENTEMENT:
            liste.append({"type": "consentement", "message": f"Le consentement donné à la banque expire dans {reste} jour(s) "
                                                             f"({date_fr(session['valide_jusqu_au'])}) : pense à le renouveler."})
    derniere = base.lire_meta("derniere_synchro")
    if session and derniere:
        try:
            if maintenant() - dt.datetime.fromisoformat(derniere) > dt.timedelta(days=ALERTE_SYNCHRO):
                liste.append({"type": "synchronisation", "message": f"Comptes non relus depuis le {date_fr(derniere)}."})
        except ValueError:
            pass
    resume = "Aucune alerte sur tes comptes." if not liste else "Alertes :\n" + "\n".join("- " + a["message"] for a in liste)
    return {"resume": resume, "alertes": liste}


def etat():
    """Configuration, connexion et fraîcheur des données, sans aucune valeur secrète."""
    manquants = config.manquants()
    session = config.session()
    with base.connexion() as con:
        nb_comptes = con.execute("SELECT COUNT(*) AS n FROM soldes").fetchone()["n"]
        nb_ops = con.execute("SELECT COUNT(*) AS n FROM operations").fetchone()["n"]
    derniere = base.lire_meta("derniere_synchro")
    morceaux = []
    if manquants:
        morceaux.append("Configuration incomplète : " + ", ".join(manquants) + ".")
    else:
        morceaux.append(f"Configuration complète ({config.banque()['name']}).")
    if session:
        morceaux.append(f"Connecté à la banque : {len(session['comptes'])} compte(s), consentement valable jusqu'au "
                        f"{date_fr(session['valide_jusqu_au'])}.")
    else:
        morceaux.append("Pas de connexion bancaire active.")
    morceaux.append(f"Dernière lecture des comptes : {date_fr(derniere)}." if derniere else "Comptes jamais lus.")
    return {"resume": " ".join(morceaux), "configure": not manquants, "manquants": manquants,
            "connecte": bool(session), "valide_jusqu_au": session["valide_jusqu_au"] if session else "",
            "derniere_synchro": derniere, "comptes": nb_comptes, "operations": nb_ops}
