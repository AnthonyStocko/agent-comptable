"""Agent comptable : les comptes de La Banque Postale en lecture seule (Enable Banking, AIS) et le budget.

Bibliothèque appelée par l'agent chef dans son propre processus (pas de serveur). Chaque fonction renvoie un
dictionnaire avec une clé « resume », texte prêt à afficher ; seules des données agrégées en sortent (soldes,
totaux par catégorie, alertes), jamais une opération, un libellé ni un IBAN. En cas de refus ou d'impossibilité,
ErreurComptable est levée, avec un message prêt à afficher, sans secret.

    import agent_comptable

    # Au démarrage de l'agent chef, puis à chaque changement de sa configuration (valeurs tirées de son coffre) :
    agent_comptable.configurer(
        configuration.valeurs("comptable"),                                   # ENABLE_BANKING_APP_ID, …
        enregistrer=lambda nom, valeur: configuration.ecrire("comptable", nom, valeur),   # la session, après autorisation
        classer=llm.ask_json_economique,                                      # facultatif : classement par le modèle
    )

    print(agent_comptable.etat()["resume"])                 # configuration, connexion, dernière lecture

    demande = agent_comptable.preparer_connexion()          # ne fait rien : à montrer, puis attendre un « oui »
    lien = agent_comptable.connecter()                      # POST /auth : lien["url"], à ouvrir pour consentir
    # Retour de la banque sur ENABLE_BANKING_REDIRECT_URL (route de l'agent chef), avec ?code=…&state=… :
    agent_comptable.finaliser_connexion(code, state)        # POST /sessions ; la session part dans le coffre

    agent_comptable.synchroniser()                          # lecture seule chez la banque, écrit dans la base locale
    print(agent_comptable.soldes()["resume"])               # solde de chaque compte et total
    print(agent_comptable.budget("2026-11")["resume"])      # dépenses par catégorie et budgets du mois
    print(agent_comptable.alertes()["resume"])              # solde bas, budget dépassé, consentement qui expire

    demande = agent_comptable.preparer_deconnexion()        # ne fait rien : à montrer, puis attendre un « oui »
    agent_comptable.deconnecter()                           # DELETE /sessions/{id} : fin du consentement

Aucun endpoint de paiement n'est jamais appelé (liste blanche dans agent_comptable/enable_banking.py).
"""
from agent_comptable.config import SCHEMA as SCHEMA_CONFIGURATION
from agent_comptable.config import configurer
from agent_comptable.connexion import connecter, deconnecter, finaliser_connexion, preparer_connexion, preparer_deconnexion
from agent_comptable.erreurs import ErreurComptable
from agent_comptable.suivi import alertes, budget, etat, soldes, synchroniser


def texte(resultat):
    """Texte prêt à afficher d'un résultat (sa clé « resume »)."""
    return str((resultat or {}).get("resume") or "") if isinstance(resultat, dict) else str(resultat or "")


__all__ = ["ErreurComptable", "SCHEMA_CONFIGURATION", "alertes", "budget", "configurer", "connecter", "deconnecter",
           "etat", "finaliser_connexion", "preparer_connexion", "preparer_deconnexion", "soldes", "synchroniser",
           "texte"]
