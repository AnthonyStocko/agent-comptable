# Agent comptable (agent-comptable)

## Mission

Suivre en lecture seule les comptes d'Anthony à La Banque Postale, par l'API d'Enable Banking, et l'aider à tenir
son budget.

## Ce qu'il fait

- **Connexion à la banque** (open banking DSP2, accès aux informations de compte « AIS » seulement) : il demande
  ton consentement à La Banque Postale par Enable Banking, pour une durée de 180 jours au plus (plafonnée par la
  banque), puis garde la session ouverte.
- **Synchronisation** : il lit les soldes et les opérations comptabilisées de chaque compte (90 jours la première
  fois, puis depuis la dernière opération connue) et les range dans **sa propre base locale** sur le serveur P2.
  Les banques limitent les consultations faites sans toi (quelques-unes par jour) : il ne relit pas la banque si la
  dernière lecture a moins de 6 heures, sauf demande expresse.
- **Classement** des dépenses par catégorie (alimentation, logement, énergie, transport, abonnements…) : par des
  règles sur le libellé, puis, si l'agent chef lui fournit un modèle de langage, par ce modèle pour le reste.
- **Agrégats** : solde de chaque compte, dépenses du mois par catégorie comparées à tes budgets, revenus du mois.
- **Alertes** : solde sous le seuil choisi, budget dépassé ou presque atteint (90 %), consentement qui expire
  dans moins de 14 jours, comptes non relus depuis 3 jours.

## Ce qu'il ne fait jamais

- **Payer ou virer.** Aucun paiement, aucun virement, aucun appel à un endpoint de paiement d'Enable Banking : les
  routes appelables sont en liste blanche (`agent_comptable/enable_banking.py`), et toute autre est refusée avant
  le moindre appel réseau.
- **Lire une configuration dans un `.env`.** Tout vient de l'agent chef (voir « Variables d'environnement »).
- **Sortir le détail des comptes.** Opérations, libellés, IBAN et soldes détaillés restent dans sa base locale.
  L'agent chef ne reçoit que des agrégats (soldes, totaux par catégorie, alertes) ; rien de détaillé ne va dans
  la mémoire commune.
- **Envoyer au modèle plus que nécessaire.** Seulement le libellé (masqué), le montant et la date des opérations à
  classer. Jamais d'IBAN complet, de clé privée, de jeton, d'identifiant de compte ou de session, ni de solde.
- **Montrer un IBAN ou un secret.** Les IBAN sont masqués (« FR76 •••• 0143 ») dans la base, les journaux, les
  messages et les réponses ; l'IBAN complet n'est jamais enregistré. La clé privée et les jetons n'apparaissent
  nulle part.
- **Écrire hors de sa base sans confirmation.** Ouvrir ou fermer l'accès à la banque se fait en deux temps :
  `preparer_…` (sans effet) puis l'action, après ton « oui » dans l'agent chef.

Les règles qui s'imposent à toute modification du code sont dans [CLAUDE.md](CLAUDE.md).

## Qui l'appelle

**L'agent chef** ([agent-manager](https://github.com/AnthonyStocko/agent-manager)), et lui seul. Il installe ce
dépôt comme dépendance et l'exécute dans son propre processus, comme l'agent devops ; il n'y a pas de serveur.
Exemples de demandes dans sa discussion : « quel est mon solde ? », « où en est mon budget de novembre ? »,
« des alertes sur mes comptes ? », « connecte La Banque Postale ».

L'agent chef fixe la version installée par un commit, dans son `requirements.txt` :

    agent-comptable @ https://github.com/AnthonyStocko/agent-comptable/archive/<sha du commit>.zip

Une modification de ce dépôt n'arrive donc dans l'agent chef que lorsque ce commit y est mis à jour. Le dépôt
doit rester public pour que cette installation fonctionne sans jeton.

## Interface

Toutes les fonctions renvoient un dictionnaire avec une clé `resume` (texte prêt à afficher) ; `texte(resultat)`
la renvoie. En cas de refus ou d'impossibilité, `ErreurComptable` est levée, avec un message prêt à afficher et
sans secret.

```python
import agent_comptable

# Au démarrage de l'agent chef et à chaque changement de configuration (valeurs tirées de son coffre)
agent_comptable.configurer(
    configuration.valeurs("comptable"),
    enregistrer=lambda nom, valeur: configuration.ecrire("comptable", nom, valeur),   # session, après autorisation
    classer=llm.ask_json_economique,       # facultatif : consigne (texte) -> JSON
)

agent_comptable.etat()                    # configuration complète ?, connexion, fin du consentement, dernière lecture

agent_comptable.preparer_connexion()      # AUCUN effet : texte à montrer, puis attendre un « oui »
agent_comptable.connecter()               # POST /auth ; renvoie {"resume", "url"} : lien de la banque à ouvrir
agent_comptable.finaliser_connexion(code, state)   # au retour de la banque : POST /sessions, session vers le coffre

agent_comptable.synchroniser()            # GET soldes et opérations -> base locale ; forcer=True pour relire tout de suite
agent_comptable.soldes()                  # {"resume", "comptes": [{"compte", "solde", "devise", "date"}], "total"}
agent_comptable.budget("2026-11")         # {"resume", "mois", "depenses", "revenus", "categories", "alertes"}
agent_comptable.alertes()                 # {"resume", "alertes": [{"type", "message"}]}

agent_comptable.preparer_deconnexion()    # AUCUN effet : texte à montrer, puis attendre un « oui »
agent_comptable.deconnecter()             # DELETE /sessions/{id} : fin du consentement, session effacée du coffre

agent_comptable.SCHEMA_CONFIGURATION      # réglages attendus, sans valeur : de quoi construire le formulaire
```

`compte` est le nom du compte suivi des 4 derniers caractères de l'IBAN (« Compte courant •••• 0143 »). Les
montants sont des chaînes décimales en euros (« 1234.56 »).

### Retour de la banque

`ENABLE_BANKING_REDIRECT_URL` doit mener à une route de l'agent chef (par exemple
`https://<serveur P2>.ts.net/comptable/retour`, accès Tailscale en HTTPS) qui reçoit `code` et `state` en
paramètres et appelle `finaliser_connexion(code, state)`. Le `state` est à usage unique et vaut une heure : un
retour qui ne vient pas d'une demande de l'agent est refusé. Cette route ne doit afficher que le `resume`.

## Variables d'environnement

Aucune dans un fichier `.env` de ce dépôt. Ces réglages sont saisis dans l'agent chef (carte « Configuration »,
gardés chiffrés dans son coffre) et lus **dans le processus de l'agent chef** : passés par `configurer(...)` (de
préférence, ils restent alors hors de `os.environ`), ou à défaut pris dans son environnement.

| Variable | Rôle |
|---|---|
| `ENABLE_BANKING_APP_ID` | identifiant de l'application Enable Banking ; sert de `kid` du JWT (obligatoire) |
| `ENABLE_BANKING_PRIVATE_KEY` | clé privée RSA de l'application, au format PEM (secret, obligatoire) |
| `ENABLE_BANKING_REDIRECT_URL` | URL HTTPS de retour, identique à celle déclarée dans l'application (obligatoire) |
| `ENABLE_BANKING_ASPSP` | nom de la banque chez Enable Banking ; par défaut `La Banque Postale` |
| `ENABLE_BANKING_PAYS` | pays de la banque ; par défaut `FR` (le type d'utilisateur est toujours `personal`) |
| `ENABLE_BANKING_SESSION` | session active (identifiant, uid des comptes, fin du consentement), en JSON ; **écrite par l'agent** après ton autorisation, par la fonction `enregistrer` (secret) |
| `COMPTABLE_SEUIL_SOLDE_BAS` | seuil d'alerte de solde bas, en euros ; par défaut `0` |
| `COMPTABLE_BUDGETS` | budgets mensuels par catégorie : `{"alimentation": 400, "transport": 120}` ou `alimentation=400; transport=120` |
| `COMPTABLE_DUREE_CONSENTEMENT_JOURS` | durée demandée pour le consentement ; par défaut `180` (plafonnée par la banque) |
| `COMPTABLE_DB` | câblage, facultatif : chemin de la base locale ; par défaut `$DATA_DIR/comptable/comptable.sqlite3` (sur le serveur P2 : `/data`, volume `donnees/agent-manager`) |

Catégories reconnues pour les budgets : `alimentation`, `restaurants`, `logement`, `energie`, `telecom`,
`transport`, `sante`, `enfants`, `loisirs`, `achats`, `abonnements`, `impots`, `frais_bancaires`, `retraits`,
`epargne`, `virements`, `autre` (et `revenus` pour les crédits).

## Enable Banking (mode restreint, usage personnel)

Points vérifiés dans la [documentation officielle](https://enablebanking.com/docs/api/reference/) :

- **Authentification** : JWT signé RS256 (seul algorithme accepté), en-tête `{"typ": "JWT", "alg": "RS256",
  "kid": <identifiant de l'application>}`, charge `{"iss": "enablebanking.com", "aud": "api.enablebanking.com",
  "iat", "exp"}`, durée de vie de 24 h au plus (l'agent prend 1 h), envoyé en `Authorization: Bearer …` à
  `https://api.enablebanking.com`. La signature est calculée en bibliothèque standard
  (`agent_comptable/signature.py`, clé PKCS#8 ou PKCS#1, 2048 bits au moins).
- **Consentement** : `GET /aspsps?country=FR&psu_type=personal` (la banque et sa durée maximale de consentement,
  `maximum_consent_validity`, en secondes), puis `POST /auth` avec `access.valid_until`, `aspsp` (`name`,
  `country`), `state`, `redirect_url` et `psu_type: "personal"` ; la réponse donne l'`url` de la banque.
- **Session** : au retour, `POST /sessions` avec le `code` ; la réponse donne `session_id`, les comptes (`uid`,
  valable tant que la session est autorisée, `identification_hash`…) et `access.valid_until`.
  `DELETE /sessions/{id}` ferme la session et, si possible, le consentement.
- **Données** : `GET /accounts/{uid}/balances` et `GET /accounts/{uid}/transactions` (`date_from`, pagination par
  `continuation_key`). Seules les opérations `BOOK` (comptabilisées) sont gardées ; `credit_debit_indicator`
  (`CRDT`/`DBIT`) donne le signe.
- **Mode restreint** : une application de production non validée s'active en liant ses propres comptes dans le
  panneau de contrôle (« Activate by linking accounts ») ; seuls ces comptes renvoient des données.

Mise en route, une fois :
1. Panneau de contrôle d'Enable Banking : créer une application de production, déclarer l'URL de retour (celle de
   l'agent chef), télécharger la clé privée `.pem`, puis l'activer en liant tes comptes La Banque Postale.
2. Agent chef, carte « Configuration » > Agent comptable : saisir l'identifiant, la clé PEM et l'URL de retour,
   puis le seuil et les budgets si tu veux des alertes.
3. Dans la discussion de l'agent chef : « connecte La Banque Postale », « oui », ouvrir le lien et valider à la
   banque. Le consentement est à renouveler à son expiration (alerte 14 jours avant).

## Base locale

SQLite (`agent_comptable/base.py`), fichier lisible par son seul propriétaire : comptes (nom et IBAN masqué,
désignés par une empreinte stable, car l'uid change à chaque session), derniers soldes, opérations (date,
montant, libellé masqué, catégorie), `state` des autorisations en cours. À une nouvelle connexion, un compte qui ne fait plus
partie du consentement perd son solde affiché ; son historique reste. Elle n'est ni copiée ni sauvegardée
ailleurs par l'agent.

## Tests

    python -m unittest discover -p 'test_*.py'

Enable Banking et le modèle de langage sont simulés ; la clé RSA de test est générée à chaque lancement (et la
signature est vérifiée par `openssl` quand il est installé).

## Fichiers

- `agent_comptable/__init__.py` : interface appelée par l'agent chef
- `agent_comptable/config.py` : réglages fournis par l'agent chef, schéma de configuration
- `agent_comptable/signature.py` : JWT RS256 — `agent_comptable/enable_banking.py` : client en liste blanche
- `agent_comptable/connexion.py` : consentement, session, déconnexion
- `agent_comptable/suivi.py` : synchronisation, soldes, budget, alertes, état
- `agent_comptable/categories.py` : classement des opérations (règles, modèle avec données minimisées)
- `agent_comptable/base.py` : base locale — `agent_comptable/masquage.py` : masquage des IBAN et des secrets
- `agent_comptable/erreurs.py` : `ErreurComptable`
- `pyproject.toml` : rend le dépôt installable — `test_comptable.py` : tests
