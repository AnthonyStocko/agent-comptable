"""Exception unique de l'agent comptable, levée vers l'agent chef.

Son message est prêt à afficher : il ne contient jamais de jeton, de clé, d'IBAN complet ni de détail d'opération.
"""


class ErreurComptable(Exception):
    """Demande refusée ou impossible (configuration absente, banque injoignable, consentement expiré…)."""
