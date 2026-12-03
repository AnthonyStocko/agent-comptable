"""JWT RS256 pour l'API d'Enable Banking, en bibliothèque standard.

Documentation : https://enablebanking.com/docs/api/reference/ (« Authentication »).
- en-tête : {"typ": "JWT", "alg": "RS256", "kid": <identifiant de l'application>} ; RS256 est le seul algorithme accepté ;
- charge : {"iss": "enablebanking.com", "aud": "api.enablebanking.com", "iat": <maintenant>, "exp": <expiration>} ;
- durée de vie : 86 400 secondes au plus (un jeton plus long est refusé). On prend une heure.

La signature RSASSA-PKCS1-v1_5 avec SHA-256 (RFC 8017, § 8.2) est calculée ici, sans dépendance : lecture de la
clé PEM (PKCS#8 « BEGIN PRIVATE KEY » ou PKCS#1 « BEGIN RSA PRIVATE KEY »), encodage EMSA-PKCS1-v1_5, puis
exponentiation modulaire, avec aveuglement (« blinding ») pour ne pas exposer la clé par le temps de calcul.

La clé privée n'est jamais journalisée ni reprise dans un message d'erreur.
"""
import base64
import binascii
import hashlib
import json
import re
import secrets
import time

DUREE_JETON = 3600            # secondes ; Enable Banking refuse au-delà de 86 400
DUREE_MAX = 86400
# DigestInfo DER de SHA-256 (RFC 8017, § 9.2, note 1)
_PREFIXE_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")
# Identifiant de l'algorithme rsaEncryption (1.2.840.113549.1.1.1), dans une clé PKCS#8
_OID_RSA = bytes.fromhex("2a864886f70d010101")


class ErreurCle(ValueError):
    """Clé privée illisible. Le message ne contient jamais la clé."""


def _b64url(donnees):
    return base64.urlsafe_b64encode(donnees).rstrip(b"=").decode("ascii")


# ---------- lecture de la clé ----------
def _lire_der(donnees, pos):
    """Un élément DER à la position pos : (étiquette, valeur, position suivante)."""
    if pos + 2 > len(donnees):
        raise ErreurCle("clé tronquée")
    etiquette, longueur = donnees[pos], donnees[pos + 1]
    pos += 2
    if longueur & 0x80:
        n = longueur & 0x7F
        if n == 0 or n > 4 or pos + n > len(donnees):
            raise ErreurCle("longueur DER invalide")
        longueur = int.from_bytes(donnees[pos:pos + n], "big")
        pos += n
    if pos + longueur > len(donnees):
        raise ErreurCle("clé tronquée")
    return etiquette, donnees[pos:pos + longueur], pos + longueur


def _sequence(donnees):
    """Éléments d'une SEQUENCE DER : liste de (étiquette, valeur)."""
    etiquette, contenu, _ = _lire_der(donnees, 0)
    if etiquette != 0x30:
        raise ErreurCle("SEQUENCE attendue")
    elements, pos = [], 0
    while pos < len(contenu):
        e, v, pos = _lire_der(contenu, pos)
        elements.append((e, v))
    return elements


def _entier(element):
    etiquette, valeur = element
    if etiquette != 0x02:
        raise ErreurCle("INTEGER attendu")
    return int.from_bytes(valeur, "big")


def _pkcs1(der):
    """RSAPrivateKey (RFC 8017, A.1.2) : version, n, e, d, p, q, ... -> (n, e, d)."""
    elements = _sequence(der)
    if len(elements) < 9:
        raise ErreurCle("clé RSA incomplète")
    n, e, d = _entier(elements[1]), _entier(elements[2]), _entier(elements[3])
    if n.bit_length() < 2048:
        raise ErreurCle("clé RSA trop courte (2048 bits au moins)")
    return n, e, d


def _pkcs8(der):
    """PrivateKeyInfo (RFC 5208) : version, algorithme, OCTET STRING contenant la clé PKCS#1."""
    elements = _sequence(der)
    if len(elements) < 3 or elements[1][0] != 0x30 or elements[2][0] != 0x04:
        raise ErreurCle("structure PKCS#8 inattendue")
    _, algo, _ = _lire_der(elements[1][1], 0)
    if algo != _OID_RSA:
        raise ErreurCle("la clé n'est pas une clé RSA")
    return _pkcs1(elements[2][1])


def lire_cle(pem):
    """Clé PEM -> (n, e, d). Accepte aussi une clé collée sur une ligne avec des « \\n » littéraux."""
    texte = str(pem or "").strip().replace("\\n", "\n")
    m = re.search(r"-----BEGIN (RSA )?PRIVATE KEY-----(.*?)-----END (RSA )?PRIVATE KEY-----", texte, re.DOTALL)
    if not m:
        if "ENCRYPTED" in texte:
            raise ErreurCle("clé chiffrée par une phrase de passe : fournir la clé PEM non chiffrée")
        raise ErreurCle("clé PEM attendue (« -----BEGIN PRIVATE KEY----- »)")
    try:
        der = base64.b64decode(re.sub(r"\s", "", m.group(2)), validate=True)
    except (binascii.Error, ValueError):
        raise ErreurCle("contenu base64 illisible") from None
    return _pkcs1(der) if m.group(1) else _pkcs8(der)


# ---------- signature ----------
def signer_rs256(message, cle):
    """Signature RSASSA-PKCS1-v1_5 / SHA-256 de message (octets) avec la clé (n, e, d)."""
    n, e, d = cle
    k = (n.bit_length() + 7) // 8
    t = _PREFIXE_SHA256 + hashlib.sha256(message).digest()
    if k < len(t) + 11:
        raise ErreurCle("clé RSA trop courte")
    em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    m = int.from_bytes(em, "big")
    # Aveuglement : s = (m * r^e)^d * r^-1 mod n, pour que le temps de calcul ne dépende pas de m
    while True:
        r = secrets.randbelow(n - 2) + 2
        try:
            r_inv = pow(r, -1, n)
            break
        except ValueError:
            continue
    s = (pow((m * pow(r, e, n)) % n, d, n) * r_inv) % n
    if pow(s, e, n) != m:   # contrôle : une clé incohérente ne doit pas produire de signature fausse
        raise ErreurCle("clé RSA incohérente")
    return s.to_bytes(k, "big")


def jeton(app_id, pem, maintenant=None, duree=DUREE_JETON):
    """JWT signé pour l'en-tête « Authorization: Bearer … » d'Enable Banking."""
    app_id = str(app_id or "").strip()
    if not app_id:
        raise ErreurCle("identifiant de l'application absent")
    duree = max(60, min(int(duree), DUREE_MAX))
    iat = int(time.time() if maintenant is None else maintenant)
    entete = {"typ": "JWT", "alg": "RS256", "kid": app_id}
    charge = {"iss": "enablebanking.com", "aud": "api.enablebanking.com", "iat": iat, "exp": iat + duree}
    signe = (_b64url(json.dumps(entete, separators=(",", ":")).encode())
             + "." + _b64url(json.dumps(charge, separators=(",", ":")).encode()))
    return signe + "." + _b64url(signer_rs256(signe.encode("ascii"), lire_cle(pem)))
