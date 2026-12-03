"""Masquage des données bancaires avant tout affichage, journal, message d'erreur ou envoi au modèle.

- IBAN : seuls le code pays et les 4 derniers caractères restent (« FR76 •••• 1234 »).
- Longues suites de chiffres (numéro de carte, de compte, référence de mandat) : seuls les 4 derniers restent.
- Jetons et clés : jamais affichés ; `masquer_secrets` retire ce qui ressemble à un JWT, une clé PEM ou un
  en-tête « Bearer ».

Le journal du paquet (logger « agent_comptable ») passe par `FiltreJournal`, qui applique ces masques à chaque
message, quelle que soit son origine.
"""
import logging
import re

# IBAN : 2 lettres, 2 chiffres, puis 11 à 30 caractères alphanumériques, d'un bloc ou groupés par 4 avec des
# espaces. Pour ne pas masquer un libellé ordinaire (« CB15 CARREFOURMARKET »), au moins 8 chiffres sont exigés.
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[A-Z0-9]{11,30}|(?: ?[A-Z0-9]{4}){2,7}(?: ?[A-Z0-9]{1,4})?)\b")
_CHIFFRES = re.compile(r"(?<![0-9])(\d[\d ]{9,}\d)(?![0-9])")
_JWT = re.compile(r"\beyJ[\w-]{5,}\.[\w-]{5,}\.[\w-]{5,}")
_PEM = re.compile(r"-----BEGIN [A-Z ]+-----.*?(-----END [A-Z ]+-----|$)", re.DOTALL)
_BEARER = re.compile(r"(Bearer\s+)\S+", re.IGNORECASE)


def masquer_iban(iban):
    """« FR7630004000031234567890143 » -> « FR76 •••• 0143 ». Valeur vide ou trop courte : « •••• »."""
    brut = re.sub(r"\s", "", str(iban or "")).upper()
    if len(brut) < 8:
        return "••••"
    return f"{brut[:4]} •••• {brut[-4:]}"


def _masquer_iban_trouve(m):
    if sum(c.isdigit() for c in m.group(0)[4:]) < 8:
        return m.group(0)
    return masquer_iban(m.group(0))


def _masquer_chiffres(m):
    chiffres = re.sub(r"\D", "", m.group(1))
    if len(chiffres) < 11:
        return m.group(0)
    return "•••• " + chiffres[-4:]


def masquer_texte(texte):
    """Masque les IBAN et les longues suites de chiffres d'un texte libre (libellé, message d'erreur)."""
    texte = str(texte or "")
    texte = _IBAN.sub(_masquer_iban_trouve, texte)
    return _CHIFFRES.sub(_masquer_chiffres, texte)


def masquer_secrets(texte):
    """Retire jetons, clés PEM et en-têtes d'autorisation, puis masque les données bancaires."""
    texte = _PEM.sub("[clé masquée]", str(texte or ""))
    texte = _JWT.sub("***", texte)
    texte = _BEARER.sub(r"\1***", texte)
    return masquer_texte(texte)


class FiltreJournal(logging.Filter):
    """Masque chaque message du journal « agent_comptable » avant qu'il ne soit écrit."""

    def filter(self, record):
        try:
            message = record.getMessage()
        except Exception:
            message = str(record.msg)
        record.msg = masquer_secrets(message)
        record.args = ()
        return True


def journal():
    """Logger du paquet, toujours muni du filtre de masquage."""
    logger = logging.getLogger("agent_comptable")
    if not any(isinstance(f, FiltreJournal) for f in logger.filters):
        logger.addFilter(FiltreJournal())
    return logger
