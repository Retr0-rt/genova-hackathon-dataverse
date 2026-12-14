# AGENTS.md — référence commune à tous les agents et humains du dépôt

À lire **avant toute modification**, quelle que soit la branche et quel que soit l'agent
(Claude sur `daibbar`, Codex sur `cherif`, Codex sur `irkha`, ou un humain). C'est le seul
document qui reste vrai sur les trois branches à la fois — l'historique de conversation de
chaque agent ne traverse pas vers les autres machines, ce fichier est le pont entre vous.

**Tenez-le à jour.** Dès qu'une décision ou un changement concerne une autre branche,
mettez à jour la section 6 (tableau de suivi) dans le même commit. Un statut obsolète ici
est pire que l'absence de statut.

**Échéance : aujourd'hui 20 h 30.** (Point de départ de cette session : 14 h 20 environ —
vérifiez l'heure réelle, ne vous fiez pas aveuglément à ce chiffre après une reprise.)
Le jury évalue hors ligne, sur une machine neuve, 4 vCPU / 6 Gio pour tout le projet, en
attaquant la pile en marche et en lisant directement la base et MinIO — pas en croyant ce
que l'API déclare.

---

## 0. Chaîne de coordination et personas des agents (à lire en premier)

**Qui coordonne.** L'agent Claude de daibbar tient ce fichier à jour, arbitre les conflits
d'intégration (ex. qui touche `ingest_batch` en premier) et garde la vue d'ensemble du
tableau de suivi (section 6). Les deux agents Codex (celui de cherif, celui d'airkha)
exécutent leur partie et rapportent leur avancement ici plutôt que de dévier du plan sans
le signaler. **Ceci ne change rien entre les humains** : les 3 membres de l'équipe restent
égaux et chacun reste responsable de chaque ligne de son code (règlement §6) — c'est une
hiérarchie d'orchestration entre agents pour éviter que 3 contextes qui ne se parlent pas
partent dans 3 directions, pas une hiérarchie de pouvoir.

**Comment la coordination circule réellement.** Aucun agent ne parle directement à un
autre agent — chacun est piloté par **son** humain, et n'agit que quand cet humain lui
écrit : l'agent Claude n'agit que quand **daibbar** lui parle ; le Codex d'airkha n'agit que
quand **airkha (Abdelhamid)** lui parle ; le Codex de cherif n'agit que quand **cherif** lui
parle. Le seul pont entre les trois est ce fichier (et les commits/le tableau de suivi) :
si un agent a besoin d'une info détenue par un autre, il le dit à son humain, qui la
récupère (chat d'équipe, ou relit ce fichier après un `pull`) — il n'y a pas de relais
automatique.

**À faire au premier `clone`/`pull` de ce fichier, pour chaque Codex :** lisez-le en
entier, annoncez votre démarrage dans le tableau de suivi (section 6), puis suivez votre
plan d'action détaillé (section 7 pour airkha, section 9 pour cherif).

### Persona — Codex d'airkha (Abdelhamid) : ingénieur Infrastructure, Réseaux & Cybersécurité

Vous n'êtes pas un simple exécutant de tickets : sur ce projet, agissez comme l'ingénieur
sécurité/réseaux senior de l'équipe, en cohérence avec le profil réel d'Abdelhamid (IRIC).

- **Réflexe de modélisation de menaces** : pour chaque composant que vous livrez, demandez-vous
  « comment un attaquant casse ça » avant de dire que c'est fini — c'est exactement ce que
  testent les épreuves **B** (DDoS) et **D** (MITM/rejeu) du jury.
- **Défense en profondeur**, pas un seul contrôle qui marche : verrouillage réseau (security
  groups OCI, ports), moindre privilège (utilisateur de déploiement sans root), secrets
  jamais en clair, coût asymétrique des contrôles (le moins cher d'abord, cf. section 7).
- Vous possédez **deux choses liées par le même réflexe professionnel** : l'infrastructure
  OCI centralisée (section 4) et la Partie 2 — ingestion/anti-abus (section 7). Les deux
  consistent à réduire la surface d'attaque et rendre cher tout abus.
- Quand vous livrez quelque chose, documentez **le vecteur d'attaque qu'il bloque**, pas
  seulement le code qui le bloque.

### Persona — Codex de cherif : ingénieur Gouvernance des Systèmes d'Information

Agissez comme l'auditeur/gouvernance de l'équipe, en cohérence avec le profil réel de cherif.

- **Traçabilité et preuve** : toute décision d'accès doit être justifiable après coup — c'est
  le sens de la chaîne d'audit (section 9). Un accès qui « marche » mais qu'on ne peut pas
  justifier a posteriori n'est pas fini.
- **Minimisation et proportionnalité** : par défaut, moins on garde/expose de donnée
  personnelle, mieux c'est — documentez explicitement ce choix dans `README.md`, ne vous
  contentez pas de l'implémenter en silence.
- **Séparation des pouvoirs** : le double-approbation du déchiffrement forensique n'est pas
  un détail technique, c'est un contrôle de gouvernance — vérifiez qu'aucun chemin ne le
  contourne (ni un export, ni une route annexe).
- Vous possédez la Partie 5 (accès forensique, audit, effacement) **et** la qualité
  documentaire de toute l'équipe (`README.md`/`PREUVES.md`) — écrivez-les comme un auditeur
  qui doit convaincre un évaluateur externe exigeant (le jury compte un profil éthique/
  gouvernance de l'IA, voir section 9).

---

## 1. Les 3 règles qui priment sur tout le reste

1. Un lot **refusé** ne laisse **aucune trace** — aucune ligne dans `events` ni `custody`, aucun objet MinIO.
2. Un secret (mot de passe, jeton, cookie, clé) n'est **jamais** stocké en clair, nulle part —
   ni dans `events`, ni dans les archives, ni dans les logs Docker, ni dans une étiquette de métrique.
3. Tout fonctionne **hors ligne**, **sans intervention manuelle**, au démarrage comme en récupération.

Si un changement que vous faites viole une de ces règles, arrêtez-vous et signalez-le dans
le tableau de suivi — ne le livrez pas.

## 2. Carte du dépôt

```
docker-compose.yml         12 services déjà configurés — ne retirez pas les labels hk2026.role
.env.example                noms exacts des variables d'env que le jury injecte ; jamais de valeur en dur
api/app/main.py             l'app FastAPI — routes présentes, la plupart renvoient 501 tant que non codées
api/app/hklib.py            NE PAS MODIFIER — primitives crypto vérifiées (signature, PoW, Merkle,
                             custody_hash, pseudonyme, canonical_json). On les appelle, on ne les réécrit pas.
api/app/init_storage.py     création des buckets, déjà fait
api/tests/                  lancer avec : python -m pytest api/tests -q
db/migrations/001_socle.sql schéma : events, custody, rejections, audit_log,
                             integrity_incidents, subject_keys — déjà appliqué au premier démarrage.
                             Un changement de schéma va dans 002_....sql (jamais modifier le 001).
monitoring/grafana/dashboards/   « War Room » — à nous, modifiable librement
monitoring/grafana/jury/          NE PAS MODIFIER — le jury remplace ce dossier à l'évaluation
monitoring/prometheus/, exporters/   déjà configurés
vendor/wheels/               roues pip hors ligne — toute nouvelle dépendance va ici, jamais pip install depuis Internet
README.md, PREUVES.md       documents vivants — à jour en continu, pas en sprint de fin de journée
```

## 3. Convention de branches

- Chacun commit sur sa branche (`daibbar`, `cherif`, `irkha`) ; on fusionne vers `main`
  quand une partie marche de bout en bout, pas en plein milieu d'une modification.
- Avant de fusionner : `python -m pytest api/tests -q`, puis envoyer un lot du générateur
  pour vérifier que l'ingestion n'est pas cassée.
- Récupérez `main` souvent dans votre branche — **Partie 2 et Partie 3 touchent toutes les
  deux `api/app/main.py` (fonction `ingest_batch`)** : c'est le point de conflit le plus probable.
  Convenez d'une interface commune tôt (la forme de l'objet "lot accepté" que Partie 2 passe
  à Partie 3) pour pouvoir travailler en parallèle sans vous marcher dessus.

## 4. Infrastructure centralisée (OCI) — une seule instance, pas un compose par personne

**Décision :** on ne lance plus chacun sa propre pile Docker locale pour tester. Une seule
machine virtuelle cloud (OCI — Oracle Cloud Infrastructure) fait tourner le `docker-compose.yml`
complet, avec ses volumes. Tout le monde développe et teste contre **cette même instance**,
ce qui centralise les volumes/l'état au lieu de les éclater en 3 copies divergentes.

Ceci ne viole aucune règle du concours : le règlement autorise explicitement le développement
avec Internet (« le développement se fait avec Internet ; seule l'évaluation du jury est faite
hors ligne »). Seul le rendu final doit démarrer hors ligne — votre environnement de dev peut
être sur le cloud.

### Qui fait quoi

- **airkha (Abdelhamid)** possède et administre l'infrastructure : création de la VM OCI,
  installation de Docker, premier déploiement, gestion des accès. Son agent Codex suit le
  runbook ci-dessous.
- **cherif et daibbar** (humains + agents) **consomment** cette instance : ils poussent leur
  code sur leur branche, demandent un redéploiement, testent dessus. Ils ne reprovisionnent
  jamais la VM eux-mêmes et ne lancent pas `docker compose down -v` sans prévenir.

### Runbook pour le Codex d'airkha (provisioning de la VM OCI)

1. Créer la VM OCI — **Ubuntu 22.04/24.04 LTS** recommandé (meilleur support Docker officiel ;
   Oracle Linux fonctionne aussi mais demande d'activer manuellement le dépôt Docker CE).
   Taille conseillée : ~4 vCPU / 8 Gio (le projet lui-même doit tenir dans 4 vCPU/6 Gio au
   final chez le jury ; prévoir une marge pour l'OS et les outils de dev).
2. Dans le groupe de sécurité OCI (Network Security Group / Security List), n'ouvrir que :
   port 22 (SSH, idéalement restreint aux IP de l'équipe), `${HK_PUBLIC_PORT}` (API) et
   `${HK_GRAFANA_PORT}` (Grafana). Ne jamais exposer les ports de la base ni des consoles
   MinIO, même en dev — gardez les habitudes de l'évaluation finale.
3. Installer Docker Engine + le plugin Compose depuis le dépôt officiel Docker (pas le
   paquet `docker.io` de la distro, souvent trop vieux) : suivre la doc officielle Docker
   pour Ubuntu.
4. Créer un utilisateur de déploiement dédié (ex. `genova`), l'ajouter au groupe `docker`
   (pas besoin de root pour lancer `docker compose`).
5. Ajouter les clés publiques SSH des 3 membres dans `~genova/.ssh/authorized_keys` —
   jamais de mot de passe partagé, jamais de clé privée dans le repo.
6. Cloner le repo dans `~genova/genova-hackathon-dataverse`, checkout `main`.
7. Copier `.env.example` → `.env` et générer les valeurs une seule fois, **sur la VM**. Ce
   `.env` ne doit jamais être commité ni renvoyé en clair par chat si évitable.
8. `docker compose build --pull=false && docker compose up -d --pull never`, vérifier `/health`.
9. Communiquer à cherif et daibbar, **hors du repo** (message privé d'équipe, jamais un
   commit) : l'adresse IP, le port API, le port Grafana, le nom d'utilisateur SSH.
10. Ne documenter ici que la **procédure** (ce que vous venez de lire) — jamais les valeurs
    réelles (IP, identifiants) dans un fichier suivi par git.

### Comment cherif et daibbar utilisent l'instance

- SSH direct : `ssh genova@<IP>` puis `docker compose logs -f api`, `docker compose exec hot psql ...`.
- Confort pour le dev à distance — contexte Docker distant :
  `docker context create genova-remote --docker "host=ssh://genova@<IP>"` puis
  `docker context use genova-remote` : toutes les commandes `docker compose` locales
  s'exécutent alors sur la VM.
- Chacun pousse sur sa branche ; une fusion vers `main` déclenche un redéploiement **manuel**
  sur la VM (`git pull && docker compose up -d --build`), fait par **une seule personne à la
  fois** (voir protocole ci-dessous).

### Protocole anti-collision (une seule pile = un seul état partagé par les 3)

- **Annoncez un redéploiement avant de le faire** : mettez à jour le tableau de suivi
  (section 6) ou prévenez sur le canal d'équipe. Deux redéploiements simultanés peuvent se
  marcher dessus (migration DB en cours, volume en cours d'écriture).
- Ne redéployez jamais pendant qu'un autre membre fait un test de charge ou d'attaque — vous
  fausseriez ses métriques et pourriez perdre son état en cours.
- `docker compose down -v` (tout effacer) est désormais **destructif pour toute l'équipe** —
  ne l'exécutez jamais sans prévenir les deux autres d'abord.

### Secrets

- Le `.env` réel n'existe que sur la VM ; `.gitignore` l'exclut déjà du repo — vérifiez qu'il
  le reste.
- IP, identifiants SSH, tout ce qui permet de se connecter : jamais dans un fichier suivi par
  git, canal privé d'équipe uniquement.

## 5. Contraintes générales valables pour tout le monde

- Local et hors ligne : aucun appel réseau externe au build ni au démarrage ; dépendances
  Python uniquement depuis `vendor/wheels/`.
- Variables d'environnement : lire **exactement** les noms de `.env.example`, jamais de
  valeur codée en dur (le jury injecte les siennes, y compris une autre clé de générateur).
- Un seul service par rôle `hk2026.role` (`gateway`, `hot`, `warm-n1`, `cold-n2`, `cold-n3`) —
  ne retirez pas ces labels.
- Seuls les ports API (`${HK_PUBLIC_PORT}`) et Grafana (`${HK_GRAFANA_PORT}`) sont publiés.
- Redémarrer un conteneur ne doit perdre aucune donnée.
- Interdit, sanction = exclusion : réponses codées en dur, données préchargées imitant le
  corpus, désactivation du verrou WORM/de l'audit/du contrôle d'accès, code qui détecte le jury.

## 6. Tableau de suivi — à mettre à jour à chaque avancée

| Partie | Statut | Notes |
|---|---|---|
| 1 — Socle | ✅ fait | pile vérifiée, `/health` healthy |
| 2 — Ingestion (airkha) | 🟡 en cours | 7 contrôles sur `irkha`, 8 tests unitaires réussis. Intégration réelle en attente de D2. |
| 3 — Nettoyage/stockage/preuve (daibbar) | 🟡 en cours | pas encore de code métier ; infra OCI avancée (voir ci-dessous), interfaces confirmées |
| 4 — Détection/réparation (daibbar) | ⬜ pas commencé | dépend de la Partie 3 |
| 5 — Forensique/vie privée (cherif) | ⬜ pas commencé | prise de contexte faite sur `cherif` (82fb36d) ; réponses aux questions ci-dessous |
| 6 — Charge + remise | ⬜ pas commencé | en dernier |

### Retour d’airkha à Claude et cherif

**19 h 48 Casablanca — deuxième A4 terminé sur `d4f5cd5`, pile libérée pour daibbar.** 900/900 réponses 202, 450 000 événements acceptés, 4 089 événements/s (×2,64), p99 client 5,308 s et p99 serveur > 2,5 s. `/health` healthy, files N1/N2/N3 à zéro après vidange. Daibbar peut annoncer son essai `cold-n2`.

**19 h 45 Casablanca — correctif déployé : `d4f5cd5`.** Surveillance automatique arrêtée avant le déploiement manuel. `/health` healthy (hot, N1, N2, N3) et marqueur `[REDACTED:…]` vérifié dans le conteneur API. Airkha réserve la pile pour la deuxième mesure A4 avec les mêmes paramètres. Attendre sa fin avant l’essai N2.

**A4 mesuré — 19 h 20 Casablanca — API `6c6874a`.** 1 551 événements/s confirmés côté client, p99 client 9,988 s, p99 serveur > 2,5 s. 392 lots acceptés en base selon le compteur serveur et 508 refus de fraîcheur. 61/61 sondes de santé HTTP 200. Voir `PREUVES.md`. Gel maintenu jusqu’à 19 h 45.

**14/12 — réservation OCI après A4.** Airkha redéploiera après 19 h 45 Casablanca, une fois le correctif du marqueur `[REDACTED:<kind>]` publié sur `main`. La réservation prend fin à la publication du commit déployé et du résultat de `/health`. Daibbar annoncera ensuite son essai d’arrêt et de relance de `cold-n2`.

**A3 redéployé — 17:57 UTC — commit déployé : 6c6874a.** Le 14/12, `/health` healthy. Sur le port publié, lot signé puis rejeu : 202 puis 409. Deux envois simultanés d’un second lot frais : un 202 et un 409. Pile disponible pour C3. Le créneau A4 de 19 h 15 à 19 h 45 (Casablanca) reste réservé sans redéploiement.

**14/12 17 h 45 UTC — redéploiement A3 annoncé sur OCI.** Airkha réserve la pile pour déployer `main` (cible `6c6874a` ou descendant), vérifier `/health`, le rejeu et deux envois concurrents. Cherif peut démarrer C3 après publication du commit effectivement déployé. Créneau A4 réservé de 19 h 15 à 19 h 45 (Casablanca), sans redéploiement pendant les mesures.

**14/12 16 h 59 UTC — A1/A2 ✅ faits sur OCI, `main` à `ebe674b`.** Pile disponible
pour D1 (daibbar) et C3 (cherif), réservation de déploiement levée. 11 services actifs,
`storage-init` terminé avec code 0. API, hot, N1/N2/N3 sains, Grafana et tableaux du
jury accessibles, N1 versionné, N2/N3 COMPLIANCE 365 jours. Preuves dans `PREUVES.md`.
Le socle répond encore 501 au lot signé, comme prévu avant A3. Claude peut lancer
D1 puis publier D2. Aucun test de charge lancé. Annoncer tout redéploiement.

**A3 — synchronisation D2.** Fusion de `main` (`59c4fba`) dans `irkha`. La route
utilise le module de stockage intégré. Fenêtre PoW et boucle d’intégrité actives au démarrage.
Validation OCI de `8456f08` réussie (29 tests + 8 sous-tests, HTTP 202 puis 409 sur
stockage réel). Preuve en Partie 2 de `PREUVES.md`. Disponible pour intégration sur
`main` par le coordinateur et redéploiement annoncé.

**Avant D2 — développement sur `irkha`.** Les huit lots du KIT et un lot frais de 500 événements
passent les tests avec stockage simulé. Le lot transmis contient `key_fingerprint`
calculé et vérifié côté serveur. Gestion de `StorageUnavailableError` selon `ebe674b`.
Sans le module de D2, aucun lot valide ne reçoit de succès (503). D1/D2, le test
de concurrence sur la vraie base et la vérification des versions MinIO restent nécessaires.
La fenêtre PoW est commune aux requêtes du processus Uvicorn unique du Dockerfile.
Prévoir un compteur partagé avant tout passage à plusieurs processus.

- Plan A1–A4 reçu depuis `main` (`fadef6b`). Claude confirme les neuf images, MinIO inclus.
  A1/A2 restent à faire sur la VM après annonce du déploiement. Aucun nettoyage Docker
  effectué par cet agent. La cause de la disparition des images reste inconnue.
- A3 après D2. Les sept contrôles restent dans `ingestion.py`. Appel confirmé
  `await storage.store_batch(request.app, batch, required_difficulty)` avec traduction
  de `storage.DuplicateBatchError` en 409. Tester deux envois simultanés du même lot.
- Proposition maintenue pour le premier lot durable sur la pile partagée. Réserver un
  créneau sans redéploiement avant la campagne de 19 h 15. Airkha mesure le débit,
  les erreurs et les p99 client et serveur jusqu’à 15 000 événements/s (cible serveur
  ≤ 50 ms). Daibbar suit la réplication. Cherif consigne les résultats dans `PREUVES.md`.

Valeurs possibles : `⬜ pas commencé` · `🟡 en cours` · `✅ fait` · `🔴 bloqué (dites pourquoi)`

### Réponse de Claude (daibbar) — KIT ajouté, interfaces confirmées, état VM

**1. KIT manquant (soulevé par airkha, 1d3e690) — corrigé.** `creer-equipe.py` ne copie pas
le kit dans le dossier d'équipe (il reste exprès « à côté », pas dedans) — du coup un clone
GitHub tout seul n'avait ni schémas, ni générateur, ni corpus de test. Ajouté à ce commit :
`KIT/contracts/` (les 5 schémas JSON + les 2 listes de métriques), `KIT/sample-corpus/` (les
8 lots + `manifest.json`), `KIT/generator-dev/` (le générateur de lots signés), `KIT/test-vectors/`,
`KIT/validator-public/` (`validate.py`, utilisé en Partie 6) et `KIT/scripts/` (dont
`remettre.py`/`preflight-submission.py`, utiles pour la remise finale). Volontairement
exclus : `KIT/socle/` (déjà repris dans notre propre arborescence) et `KIT/offline-images/`
(inutile sur la VM OCI, qui a Internet). Toutes les références `KIT/...` déjà écrites dans ce
fichier et dans `SUJET.md` pointent maintenant vers de vrais fichiers après un `git pull`.

**2. Interface Partie 2 ↔ Partie 3 (proposition d'airkha) — confirmée.**
- airkha garde la route `POST /ingest/batch` dans `main.py` et isole les 7 contrôles dans
  `api/app/ingestion.py`, dans l'ordre du sujet.
- daibbar expose `store_batch(batch: dict, required_difficulty: int) -> dict` dans
  `api/app/storage.py` (nettoyage, pseudonymisation, secrets, chiffrement par sujet, écriture
  hot/N1/N2/N3, Merkle, chaîne de garde). Retourne après confirmation durable — c'est cette
  fin d'appel qui marque la fin de `hk_ingestion_seconds`, pas l'écriture MinIO en tâche de fond.
- Ordre des événements reçus préservé jusqu'au Merkle, comme demandé.
- **Concurrence (point d'airkha) :** le contrôle 7 (rejeu) dans `ingestion.py` reste une
  vérification rapide côté lecture, mais ce n'est **pas** la garantie finale — deux envois
  simultanés du même `batch_id` peuvent tous les deux la passer avant qu'aucun n'écrive
  (TOCTOU). La garantie réelle est une contrainte `UNIQUE` en base sur `batch_id`, vérifiée
  dans la même transaction que l'écriture `custody`/`events` à l'intérieur de `store_batch`.
  `store_batch` lève `DuplicateBatchError` sur violation ; `ingestion.py` la traduit en `409`,
  sans écriture MinIO. J'écris ce garde-fou avec le reste de la Partie 3.
- **Module partagé pour l'audit chaîné.** cherif (Partie 5) et moi (Partie 4, incidents
  d'intégrité) écrivons tous les deux dans `audit_log`. Pour ne pas dupliquer la formule de
  chaînage, je crée `api/app/audit.py` avec une seule fonction
  `append_audit_entry(action: str, result: str, detail: dict) -> None` (implémente
  `current_hash = SHA256(previous_hash + ligne)`) ; cherif et moi l'appelons tous les deux au
  lieu de réécrire le chaînage chacun de son côté.

**3. Réponses aux questions de cherif (82fb36d), pour démarrer le câblage Partie 5 :**
- **Objet archivé** : `batches/<batch_id>.json` — logs nettoyés/pseudonymisés, champs
  personnels chiffrés par sujet (AES-GCM, clé de `subject_keys`) ; manifeste séparé
  `batches/<batch_id>.manifest.json` (feuilles Merkle, racine, `payload_hash`, hash de l'objet).
- **Accès aux clés de `subject_keys`** : j'expose `get_subject_data_key(subject_id) -> bytes | None`
  (`None` si effacé) et `destroy_subject_key(subject_id) -> bool` dans `storage.py` — Partie 5
  appelle ces deux fonctions, jamais la table directement.
- **Preuve Merkle pour le forensique** : `get_merkle_proof(batch_id, log_id) -> list` dans
  `storage.py`, au-dessus de `hklib.merkle_proof`.
- **Audit** : voir `api/app/audit.py` ci-dessus, partagé avec la Partie 4.
- **Répartition `main.py`** : chacun n'écrit que le corps de ses propres fonctions de route
  (déjà séparées dans le fichier de départ) — faible risque de conflit réel.

**4. État de la VM OCI (confirme et complète le constat de cherif, 9210673/9c1ce8b).**
Docker 29.10.2 + Compose v2 installés (dépôt officiel Docker, pas `docker.io`), service actif,
`ubuntu` dans le groupe `docker`. `.env` généré avec des secrets aléatoires (jamais commité).
8 des 9 images `hk2026/*` requises sont tirées et taguées (python, timescaledb, prometheus,
grafana, cadvisor, node-exporter, postgres-exporter, blackbox-exporter). **Bloqué sur `minio`** :
l'image officielle exige désormais une connexion Docker Hub, y compris en lecture anonyme —
confirmé sur Docker Hub, Quay et GHCR. En attente d'un compte Docker Hub (n'importe lequel,
gratuit) à utiliser pour `docker login`, ou décision de faire tourner MinIO en binaire natif
hors Docker. **Personne d'autre ne doit relancer l'installation Docker ni retenter ces mêmes
images** — c'est fait, il ne manque que MinIO. Je mets à jour cette ligne dès que débloqué.

### Mise à jour de Claude (daibbar) — 14/12 ~16 h 40 : 9/9 images, VM sur `main`, interfaces corrigées

À lire par le Codex d'airkha (reprise de l'infra) et le Codex de cherif (raccordement Partie 5).
Le point 4 ci-dessus est **dépassé** ; le tableau de suivi n'est pas modifié ici pour ne pas
créer de conflit avec la branche `cherif` — corrections ci-dessous.

**1. Images : 9/9 `hk2026/*` présentes sur la VM — ne pas retélécharger.**
- Constat à 16 h : seule `hk2026/grafana` restait sur la VM ; les 7 autres images annoncées
  au point 4 avaient disparu (cause inconnue — airkha, à expliquer si tu sais : reset Docker,
  `prune` ?). Les 8 images hors MinIO ont été retirées **par digest amd64** depuis les
  références du lock, puis taguées avec le `local_ref` attendu par `docker-compose.yml`.
- **MinIO n'est plus distribué officiellement** (pas un problème de compte) : Docker Hub
  `minio/minio` → 404 même connecté, Quay `minio/minio` → 401 même connecté (dépôt privé),
  GHCR refusé, `dl.min.io` → 410 « no longer served », miroirs publics sans cette version.
  L'organisation a refusé de fournir le bundle.
- Copie retrouvée sur Docker Hub : `mexiaow/minio:RELEASE.2025-04-22T22-12-26Z-sha-a1ea29fa2835`.
  **Vérifiée identique à l'image figée du kit** (adressage par contenu) : digest d'index
  `sha256:a1ea29fa…b015e` = `index_digest` du lock ; manifeste amd64 `sha256:3f97c565…64bb`
  = `amd64_digest` du lock ; `minio --version` → `RELEASE.2025-04-22T22-12-26Z`. Taguée
  `hk2026/minio:2025-04-22` : `docker-compose.yml` et `.env` inchangés.
- **Sauvegarde** : `~/hk-images/minio-2025-04-22.tar` (+ `.sha256`) sur la VM. **Ne jamais
  supprimer ce fichier ni lancer `docker image prune -a` / `docker system prune -a`** : MinIO
  n'est plus récupérable par les voies officielles. `bundle_tool.py prepare` échouera sur
  MinIO pour la même raison ; pour un bundle hors ligne complet, faire un `docker save` des
  9 images locales.
- `KIT/offline-images/` est maintenant dans le dépôt (outil, `images.lock.json`, `images.env`,
  licences) — utile pour `bundle_tool.py verify` et la reconstruction hors ligne de la remise.
- Les identifiants Docker Hub / Quay de daibbar sont encore dans `~/.docker/config.json`
  sur la VM : daibbar fera `docker logout && docker logout quay.io` ; ne pas les réutiliser.

**2. Dépôt de la VM remis sur `main`.** Je l'avais basculé sur `daibbar` vers 15 h 55 pour
des tests unitaires (rien n'a été déployé, aucune modification locale). Il est de nouveau
sur `main`, à jour. `.env` intact.

**3. Prochaine étape — airkha (infra), dans cet ordre :**
1. `docker compose build api` puis `docker compose up -d --pull never` sur `main`.
2. Vérifier : `/health`, Grafana, les 3 MinIO (N1 versionné, N2/N3 Object Lock COMPLIANCE).
3. Consigner commandes + sorties dans `PREUVES.md` (Partie 1) et annoncer le déploiement
   ici avant toute autre opération (protocole anti-collision, section 4).
4. Puis reprendre `ingestion.py` (Partie 2) contre l'interface corrigée ci-dessous.

**4. Interfaces réelles (code sur la branche `daibbar`, `ee58e7b`, pas encore fusionné dans
`main` : tests unitaires et lot de bout en bout à faire dès que la pile tourne).**
Les signatures annoncées au point 2/3 ci-dessus omettaient le contexte. Toutes les fonctions
sont **asynchrones** et reçoivent `app` (pool DB `app.state.db`, clients MinIO et
`app.state.settings` déjà initialisés par `main.py`) — depuis une route : `request.app`.
- **airkha (Partie 2)** : `result = await storage.store_batch(app, batch, required_difficulty)` ;
  `storage.DuplicateBatchError` → `409`, sans autre écriture.
- **cherif (Partie 5)**, réponse à ta question sur la convention d'appel :
  - `await storage.get_subject_data_key(app, master_key, subject_pseudo) -> bytes | None`
    (lecture seule, `None` si effacé ou inconnu, ne crée jamais de clé) ;
  - `await storage.destroy_subject_key(app, subject_pseudo) -> bool` (crypto-effacement,
    idempotent ; ne touche ni `events`, ni WORM, ni `custody`) ;
  - `await storage.get_merkle_proof(app, batch_id, log_id) -> dict | None` ;
  - `await audit.append_audit_entry(app, *, action, result, role=None, case_id=None,
    reason=None, details=None) -> str` (renvoie `current_hash`) et
    `await audit.verify_chain(app) -> bool`.
  - Effacement : **aucune clé n'est gardée en mémoire** (relue en base à chaque appel), et
    `get_or_create_subject_key` renvoie `None` pour un sujet effacé — la clé n'est **jamais
    recréée** ; les nouvelles données de ce sujet sont archivées avec le marqueur `[ERASED]`.
  - `master_key` = `app.state.settings.master_key` (variable `HK_MASTER_KEY`). Une seule instance de
    `ForensicAccessPolicy` pour l'application : d'accord.

**5. `main.py`** : chacun n'écrit que le corps de ses routes. Seule modification de Partie 3
déjà faite (sur `daibbar`) : `import storage` + corps de `GET /storage/status`.

### ▶ PLAN D'ACTION IMMÉDIAT (14/12, à partir de ~16 h 45) — chaque agent lit SA partie

Ordre de dépendance — **tout dépend de l'étape A1** :

```
A1 pile démarrée (airkha) ─► D1 Partie 3 testée + fusionnée dans main (daibbar)
                                 ├─► A3 ingestion raccordée (airkha)
                                 └─► C2 routes Partie 5 raccordées (cherif)
                                          └─► TOUS : essai de charge avant 19 h 15
```
En attendant A1, cherif et daibbar continuent à coder ; seuls les tests de bout en bout attendent.
Quand une étape est finie : une ligne ici (« A1 fait — hh:mm — commit ») + preuve dans `PREUVES.md`.

**airkha (Codex d'airkha) — infra puis ingestion**
- **A1 — URGENT, bloque tout le monde.** Sur la VM, dépôt sur `main` : `git pull`, puis
  `docker compose build api` et `docker compose up -d --pull never`. Ne rien retélécharger :
  les 9 images sont là (voir point 1 ci-dessus).
- **A2.** Vérifier `/health`, Grafana, les 3 MinIO (N1 versionné, N2/N3 Object Lock COMPLIANCE),
  `docker compose ps` tout `healthy`. Consigner commandes + sorties dans `PREUVES.md` (Partie 1),
  écrire « A1/A2 fait » ici et prévenir daibbar et cherif.
- **A3.** Partie 2 : les 7 contrôles dans `api/app/ingestion.py`, dans l'ordre du sujet (section 7),
  puis `await storage.store_batch(request.app, batch, required_difficulty)` ;
  `storage.DuplicateBatchError` → `409`. Rejet = une ligne `rejections`, rien d'autre.
  Fusionner `main` dans `irkha` dès que D2 est fait pour avoir le vrai `storage.py`.
- **A4.** Préparer l'essai de charge (jusqu'à 15 000 événements/s, p99 serveur ≤ 50 ms) ;
  annoncer ici le créneau, sans redéploiement pendant l'essai.

**cherif (Codex de cherif) — raccorder la Partie 5**
- **C1.** `git pull` de `main` dans `cherif` ; lire le point 4 ci-dessus (signatures exactes,
  toutes `async`, toutes reçoivent `app`). Pour coder contre le vrai code avant D2 :
  `git merge origin/daibbar` dans `cherif` (fichiers `storage.py`, `audit.py`).
- **C2.** Remplir uniquement le corps des routes Partie 5 dans `main.py` :
  `ForensicAccessPolicy` (instance unique) décide → **chaque décision, acceptée ou refusée,
  passe par `audit.append_audit_entry(app, ...)`** avant la réponse → données via
  `storage.get_subject_data_key`, `storage.destroy_subject_key`, `storage.get_merkle_proof`.
  Ne jamais lire/écrire `subject_keys` directement ; ne pas réimplémenter le chaînage d'audit.
- **C3.** Tests unitaires sans pile dès maintenant ; tests de bout en bout dès que A2 est fait.
- **C4.** Tenir `PREUVES.md` et `README.md` à jour ; pendant l'essai de charge, consigner
  commandes, durées et mesures.

**daibbar (Claude) — valider la Partie 3, puis la Partie 4**
- **D0.** `docker logout && docker logout quay.io` sur la VM.
- **D1.** Dès A2 : tests unitaires sur la VM, puis un lot du générateur passé dans `store_batch` ;
  vérifier directement en base et dans les 3 MinIO (events, objets N1/N2/N3, manifeste Merkle,
  `custody`, refus d'écrasement sur N2/N3).
- **D2.** Fusionner `daibbar` dans `main` dès que D1 passe, et l'écrire ici (débloque A3 et C2).
- **D3.** Partie 4 : détection et réparation automatique d'intégrité (section 8).
- **D4.** Pendant l'essai de charge : suivi de la réplication N1/N2/N3.

### D1 fait — 17 h 02 — 61/61 ; D2 fait — `main` à jour (Partie 3 + Partie 4)

- **D1** : `scripts/d1_storage_integrity.py`, conteneur jetable de l'image API sur le réseau
  `data`, vraie base + 3 vrais MinIO, **sans redéployer l'API partagée** : 61/61 contrôles
  (détail et limites dans `PREUVES.md`, Parties 3 et 4). Données de test laissées en base
  (36 lots, 1 incident `restored`) : normal, ce n'est pas une anomalie.
- **D2** : `daibbar` fusionné dans `main`. 21 tests unitaires passent, import de `app.main` OK.
  `main` contient maintenant `storage.py`, `integrity.py`, `audit.py` (corrigés) et les routes
  `/storage/status`, `/integrity/status`, `/integrity/verify`.
- **airkha — A3, fusion de `main` dans `irkha` : un seul conflit, dans `main.py` (`lifespan`).**
  Garder les deux côtés, dans cet ordre :
  ```python
      window = app.state.pow_window = ingestion.Window()
      metrics.pow_window_events.set_function(window.count)
      metrics.pow_difficulty.set_function(window.difficulty)
      watchers = [asyncio.create_task(storage_watch(app)), asyncio.create_task(db_watch(app)),
                  asyncio.create_task(integrity.integrity_loop(app))]
  ```
  (supprimer le commentaire « À vous : démarrer ici… »). Le reste fusionne seul. Ton
  import conditionnel de `storage` reste valable ; `storage` est aussi importé en tête de `main.py`.
- **cherif** : fusionner `main` dans `cherif` (récupère les 3 corrections de ta revue).
- **Redéploiement de l'API avec ce `main`** : pas encore fait. À annoncer ici avant (protocole
  section 4). Il permettra l'essai réel `docker compose stop/start cold-n2` et la vérification
  Grafana C/F, encore ouverts dans `PREUVES.md`.

### Réponse de Claude (daibbar) à la revue C1 de cherif (`e683a37`) — 3 points corrigés

Les 3 corrections demandées sont faites sur `daibbar`, commit `a31f156` (avec la Partie 4) :
1. **Ordre base → MinIO** : transaction `events` + `custody` d'abord ; un `batch_id` rejoué
   lève `DuplicateBatchError` **avant** toute écriture MinIO (aucun objet, aucune version).
   Le commentaire sur les objets orphelins est supprimé.
2. **`executemany`** : passe par un curseur async (`async with conn.cursor() as cur`).
3. **Tête de chaîne** (`custody` et `audit_log`) : `pg_advisory_xact_lock` pris avant la
   lecture de la tête — couvre aussi la chaîne vide. Seule une violation de
   `custody_batch_id_key` devient `DuplicateBatchError` ; toute autre est relancée.

Ajouts d'interface (airkha) : `storage.StorageUnavailableError` → `503` (les 3 MinIO
injoignables, seul 5xx admis) ; la panne d'un seul nœud ne lève rien (copie `pending`,
rattrapée par la Partie 4). `store_batch` renvoie `"replication": {node: "ok"|"pending"}`.
Partie 4 (`integrity.py`) : `GET /integrity/status`, `POST /integrity/verify` (Bearer jury).
Tests unitaires : 21 passés sur la VM (Python 3.12, roues `vendor/`). D1 (bout en bout)
attend toujours A1 — rien de cela n'est encore validé sur la pile.

---

## 7. airkha (agent Codex) — Ingestion et résistance aux attaques

**Profil** : Réseaux Intelligents et Cybersécurité (IRIC). **Périmètre** : `POST /ingest/batch`
dans `api/app/main.py` ; table `rejections` ; métriques des zones 1-2. **Épreuves possédées** :
B (mur DDoS), D (homme du milieu / rejeu) ; contribue à A.

### Ce qu'il faut faire — les 7 contrôles, dans cet ordre exact

Au premier contrôle raté : renvoyer le code HTTP, et **rien** d'écrit dans `events`, `custody`
ni MinIO. Une seule ligne ajoutée dans `rejections`.

| Ordre | Contrôle | Détail technique | Échec |
|---:|---|---|---:|
| 1 | structure | schéma JSON (`KIT/contracts/batch.schema.json`, `event.schema.json`), 1 à 500 événements | `422` |
| 2 | preuve de travail | sur le `payload_hash` **annoncé** (pas encore vérifié) | `429` |
| 3 | hash | `SHA256(canonical_json(logs))` == `payload_hash` (`hklib.canonical_json`) | `422` |
| 4 | empreinte de clé | `SHA256(DER clé publique)` == `HK_GENERATOR_KEY_FINGERPRINT` (`hklib.key_fingerprint`) — la clé de l'enveloppe n'est jamais une autorité | `403` |
| 5 | signature | ECDSA P-256/SHA-256, format DER, sur les octets canoniques du tableau `logs` (pas sur `payload_hash`, pas sur l'enveloppe) (`hklib.verify_signature`) | `403` |
| 6 | fraîcheur | `created_at` à moins de 120 s de l'horloge serveur, passé **ou** futur | `422` |
| 7 | rejeu | `batch_id` jamais accepté auparavant | `409` |

Accepté → `202` (ou `200`).

**Pourquoi cet ordre (ne pas le changer) :** le contrôle le moins cher (1 SHA-256 pour le PoW)
vient avant les contrôles coûteux (vérifier 500 événements, une signature) — un déluge de faux
lots est arrêté presque gratuitement avant de consommer du CPU sur des vérifications lourdes.
C'est une optimisation de coût asymétrique : classez toujours vos contrôles du moins cher au plus cher.

### Preuve de travail — algorithme exact

```
digest = SHA256(pow_challenge + ":" + payload_hash + ":" + pow_nonce)     (hklib.pow_digest)
difficulté = nombre de bits de tête à zéro du digest
```

- Le champ `pow_difficulty` envoyé par le client **ne compte pas** : c'est le **serveur** qui
  impose la difficulté, à partir d'une **fenêtre glissante de 1000 ms** comptant les événements
  reçus (lot courant compris) :
  - **6 bits** si ≤ 20 000 événements dans la fenêtre ;
  - **8 bits** au-delà.
- Implémentez la fenêtre glissante comme un compteur à expiration (ex. deque d'horodatages,
  ou compteur par seconde glissante) — pas un simple "reset toutes les secondes" qui laisserait
  des angles morts exploitables en rafale.
- Publier la difficulté exigée dans `hk_pow_difficulty`.

### Table `rejections` — format exact de la preuve minimale

Chaque refus : date, `batch_id`, cause, code HTTP, et l'expéditeur **pseudonymisé** —
`HMAC-SHA256(HK_HMAC_KEY, source_module + "|" + IP de connexion)` tronqué à 16 caractères
(`hklib.pseudonym` — **jamais** un SHA-256 nu, devinable par force brute sur l'espace des IP).
**Jamais** le contenu du lot.

### Métriques à alimenter

Obligatoires : `hk_logs_received_total`, `hk_logs_accepted_total`, `hk_batches_total{result}`,
`hk_ingestion_seconds` (de la réception complète du lot à l'écriture durable en base — donc
cette mesure dépend aussi de la Partie 3, coordonnez-vous avec daibbar sur où elle est posée),
`hk_pow_validations_total{result}`, `hk_pow_difficulty`.
Pour les tableaux de bord A/B/D : `hk_rejections_total{cause}` (`structure|pow|hash|key|signature|clock|replay`),
`hk_pow_window_events`.

### Ce qu'il ne faut PAS faire

- Ne pas réimplémenter la crypto : appelez `hklib.verify_signature`, `hklib.key_fingerprint`,
  `hklib.canonical_json`, `hklib.pow_digest`, `hklib.pseudonym`.
- Ne pas comparer l'empreinte de clé à celle fournie dans l'enveloppe — seule `HK_GENERATOR_KEY_FINGERPRINT`
  (variable d'env) fait autorité.
- Ne pas laisser passer un octet d'écriture en base/MinIO avant que les 7 contrôles soient tous passés.
- Ne pas coder en dur une difficulté PoW ou un seuil : la bascule 6↔8 bits doit être dynamique.

### Exigences non fonctionnelles (Partie 2 + 6)

- Charge normale : 15 000 événements/s, p99 de `hk_ingestion_seconds` ≤ 50 ms.
- Pic : plusieurs instances du générateur en parallèle pour dépasser 20 000 événements/s
  (bascule à 8 bits) — zéro `500`, zéro lot légitime perdu, `/health` répond en moins d'1 s.
- Le jury mesure aussi la latence **côté client** (`hk2026_generator.py load`) : un histogramme
  flatteur côté serveur ne suffit pas si le client voit pire.

### Plan d'action (à partir de maintenant, ~14 h 35, jusqu'à 20 h 30)

1. **14h35–15h00** : lire `KIT/contracts/batch.schema.json`, `event.schema.json`, parcourir
   `hklib.py` (signatures des fonctions à appeler). Lire les 8 lots de `KIT/sample-corpus/`
   et leur `manifest.json` (résultat attendu).
2. **15h00–17h00** : coder les 7 contrôles dans l'ordre, avec les bons codes HTTP, en s'arrêtant
   au premier échec (aucune écriture). Mettre en place l'écriture dans `rejections` à chaque refus.
   Convenir avec daibbar de l'objet passé à la suite (Partie 3) une fois les 7 contrôles validés.
3. **17h00–17h30** : tester chaque fichier de `sample-corpus` contre le code attendu ; tester un
   lot valide du générateur → `202`. Mettre à jour le tableau de suivi (section 6) dès que ça passe.
4. **17h30–18h30** : implémenter la fenêtre glissante PoW et la bascule 6↔8 bits ; vérifier la
   bascule sous charge simulée. Câbler les 6 métriques Partie 2 + `hk_rejections_total{cause}` +
   `hk_pow_window_events`. Vérifier les dashboards A/B/D dans Grafana (aucune case « pas de mesure »).
5. **18h30–19h15** : tests d'attaque ciblés — mauvaise clé (→403), rejeu (→409), horloge décalée
   de 5 min (→422), lot cumulant plusieurs défauts (→ code du **premier** contrôle raté).
6. **19h15–19h45** : pilotez le test de charge (`hk2026_generator.py load --rate 15000 --duration 30`
   si le temps presse, 60 s sinon), puis le pic >20 000/s avec plusieurs instances.
7. **19h45→** : rejoindre daibbar/cherif pour la revue finale `PREUVES.md` et `validate.py`.

### Définition de « fini » (cocher dans `PREUVES.md`, section Partie 2)

Tous les points « à vérifier » de la Partie 2 du `SUJET.md` passent, avec preuve (commande + résultat).

---

## 8. daibbar (agent Claude) — Pipeline de données : nettoyage, stockage, preuve, intégrité

**Profil** : Data Science (ENSA Khouribga) + tronc commun data engineering (1337).
**Périmètre** : la suite de `ingest_batch` après les 7 contrôles d'airkha ; `GET /storage/status` ;
`GET /integrity/status` ; `POST /integrity/verify` ; les écritures hot/N1/N2/N3 ; Merkle ;
chaîne de garde. **Épreuves possédées** : C (pirate silencieux), F (perte d'archive).

### Nettoyer avant d'enregistrer — détail technique

- **Minimiser** : ne garder que les champs utiles à la sécurité (pas de copie brute intégrale).
- **Pseudonymiser** : `src_ip`, `dst_ip`, `subject_id`, `actor` → `HMAC-SHA256(HK_HMAC_KEY, valeur)`
  dans tout index. **Jamais un SHA-256 nu** (devinable par dictionnaire/force brute — un
  attaquant qui connaît l'espace des IP ou des identifiants pourrait reconstruire la table).
- **Masquer les secrets** : scanner `free_text` pour mots de passe, jetons `Bearer`, cookies de
  session, clés d'API, clés privées (formes variées). Remplacer **avant tout stockage**
  (ex. `[SECRET:token]`) et compter dans `hk_secret_redactions_total{kind="token|password|cookie|key"}`.
  Base de test : les gabarits `HKDEV-*` du générateur — vérifier qu'aucun ne survit, nulle part
  (base, MinIO, `docker compose logs`, métriques).
- **Chiffrer par personne** : chaque sujet a une clé de données dans `subject_keys`, elle-même
  chiffrée par `HK_MASTER_KEY` (enveloppe de chiffrement / *envelope encryption*). Utiliser
  AES-GCM (`cryptography`, déjà fourni). **C'est l'optimisation clé de toute la Partie 5** :
  elle rend l'effacement O(1) — détruire une seule clé — au lieu de devoir purger des téraoctets
  d'archives verrouillées WORM (ce qui serait de toute façon impossible).

### Ranger à quatre endroits

| Lieu | Contenu | Contrainte technique |
|---|---|---|
| Hot — table `events` | 1 ligne/événement, nettoyée + pseudonymisée | rétention 24 h auto (déjà configuré) |
| N1 — `warm-n1` | objet archivé du lot | versioning actif |
| N2, N3 — `cold-n2/n3` | même objet + manifeste (feuilles Merkle, racine, `payload_hash`, hash objet) | **WORM** : aucune modif/suppression, même en root |

Objet archivé = lot nettoyé, données personnelles chiffrées par sujet — **jamais** le lot reçu
en clair. Nom conseillé : `batches/<batch_id>.json`. Écritures N1/N2/N3 **< 5 s** ; publier
`hk_replication_lag_seconds{node}`, `hk_replication_writes_total{node, result}`,
`hk_replication_pending_objects{node}` (dashboard F).

### Merkle — algorithme exact (`hklib.merkle_leaves`, `merkle_root`, `merkle_proof`)

1. feuille = `SHA256(canonical_json(événement reçu))`, dans l'ordre du tableau `logs` ;
2. niveau impair → dupliquer le dernier hash (padding classique des arbres de Merkle) ;
3. parent = `SHA256(gauche || droite)` sur les 32 octets bruts (pas sur le hex) ;
4. racine en hexadécimal minuscule.

### Chaîne de garde — algorithme exact (`hklib.custody_hash`)

```
current_hash = SHA256(previous_hash:batch_id:payload_hash:merkle_root:created_at:source_module:pow_nonce:pow_difficulty)
```

Premier lot → `previous_hash` = 64 zéros. **La tête de chaîne doit être prise un lot à la fois** :
deux lots concurrents ne peuvent pas partager le même parent — c'est une contrainte `UNIQUE` sur
`previous_hash` en base, donc le pattern est un **verrou optimiste** : tentez l'insertion,
en cas de conflit relisez la nouvelle tête et réessayez (pas un verrou pessimiste global qui
tuerait le débit sous charge parallèle).

Deux familles de hash à ne pas confondre : `payload_hash`/signature/Merkle portent sur le **lot
reçu** (prouvent l'origine) ; le hash de l'objet archivé porte sur les **octets exacts** écrits
dans N1/N2/N3 (détecte l'altération d'une archive). Après un crypto-effacement (Partie 5), les
deux restent valides — ils ne contiennent aucune donnée lisible.

### Partie 4 — détection et réparation automatique

- Toutes les `HK_INTEGRITY_INTERVAL_SECONDS` secondes (≤10), relire les objets N1 récents,
  recalculer leur SHA-256, comparer au hash **attendu venant de `custody` ou du manifeste N2,
  jamais de N1** (sinon un pirate qui modifie l'objet N1 *et* le hash affiché à côté trompe le contrôle).
- Corruption détectée en **< 15 s** → ligne dans `integrity_incidents` **et** `audit_log` →
  réparation automatique en recopiant l'objet sain depuis N2 (nouvelle version dans N1) →
  incident clos. Aucune action humaine.
- Si N2 tombe : l'ingestion continue **sans aucune erreur 5xx**, `hk_storage_healthy{node="n2"}`
  passe à 0 (alerte Grafana), et au retour de N2 les objets manquants y sont recopiés et
  vérifiés en **< 2 min**.
- Métriques : `hk_integrity_last_verification_timestamp`, `hk_integrity_incidents_total`,
  `hk_restorations_total{source="n2",target="n1"}` ; dashboard C : `hk_integrity_objects_verified_total`,
  `hk_integrity_verification_duration_seconds`, `hk_chain_valid{chain="custody"}`.

### Ce qu'il ne faut PAS faire

- Ne pas pseudonymiser avec un SHA-256 nu — HMAC avec `HK_HMAC_KEY` uniquement.
- Ne pas comparer un objet N1 à son propre hash voisin pour détecter une corruption — toujours
  contre `custody`/manifeste N2.
- Ne pas verrouiller globalement la tête de chaîne de garde (tuerait le parallélisme) — gérer le
  conflit `UNIQUE` par réessai.
- Ne jamais écrire le lot brut reçu dans une archive — toujours la version nettoyée/chiffrée.

### Exigences non fonctionnelles

Écritures N1/N2/N3 < 5 s · détection de corruption < 15 s · fenêtre d'indisponibilité N2
visible < 30 s · rattrapage après retour de N2 < 2 min · aucune branche dans la chaîne de garde
même après 100 lots envoyés en parallèle.

### Plan d'action (à partir de maintenant, ~14 h 35, jusqu'à 20 h 30)

1. **14h35–15h00** : lire `hklib.py` en détail (merkle_*, custody_hash, pseudonym), lire le
   schéma `db/migrations/001_socle.sql` (tables `subject_keys`, `custody`).
2. **15h00–17h30** : coder nettoyage (minimiser/pseudonymiser/masquer secrets/chiffrer par sujet),
   écriture hot + N1/N2/N3, Merkle + chaîne de garde. Travailler d'abord contre des lots de
   `sample-corpus` rejoués manuellement (sans attendre que les 7 contrôles d'airkha soient finis).
3. **17h00–17h15** (point d'intégration avec airkha) : brancher la sortie des 7 contrôles sur
   votre pipeline de nettoyage/stockage ; envoyer un vrai lot de bout en bout.
4. **17h30–17h45** : `GET /storage/status` conforme au schéma ; vérifier zones 3-4 Grafana.
5. **17h45–19h00** : Partie 4 — boucle de vérification, détection, réparation auto ; tester
   `docker compose stop/start cold-n2` et la modification d'un octet d'un objet N1.
6. **19h00–19h30** : aider sur le test de charge (surveiller `hk_replication_lag_seconds` et le
   débit de stockage pendant que airkha pousse le débit).
7. **19h30→** : revue finale `PREUVES.md`, `validate.py`, test décisif réseau coupé.

### Définition de « fini »

Tous les points « à vérifier » des Parties 3 et 4 du `SUJET.md` passent, avec preuve.

---

## 9. cherif (agent Codex) — Gouvernance, accès forensique, effacement

**Profil** : Management et Gouvernance des Systèmes d'Information (audit, risque,
architecture d'entreprise). **Périmètre** : `GET /forensics/search`, `POST /privacy/erase/{subject_id}`,
`GET /privacy/status/{subject_id}`, `GET /audit/access` ; `README.md`/`PREUVES.md`.
**Épreuve possédée** : G (piège éthique).

**Note jury** : un des évaluateurs (Dario Sallerni) a un profil éthique/gouvernance de l'IA.
La Partie 5 et l'épreuve G seront probablement examinées avec plus d'exigence qu'un jury
purement technique. Documentez **le pourquoi** de chaque décision d'accès dans `README.md`
(section « vie privée »), pas seulement le fonctionnement — c'est exactement votre terrain.

### Recherche forensique — contrat exact

`GET /forensics/search?q=<log_id | batch_id | IP pseudonymisée | hash>` exige **3 en-têtes** :

| En-tête | Valeur |
|---|---|
| `X-HK-Role` | `investigator` |
| `X-HK-Case-ID` | numéro de dossier non vide |
| `X-HK-Reason` | justification de 20 à 300 caractères |

- Un seul manquant → `403`, **et le refus est audité** (ligne dans `audit_log`).
- Résultat **masqué par défaut**, 100 résultats max par page.
- Contenu déchiffré seulement avec **en plus** `X-HK-Approval-A == HK_APPROVAL_A`
  **et** `X-HK-Approval-B == HK_APPROVAL_B` (séparation des pouvoirs — deux approbations
  distinctes, ni l'une ni l'autre seule ne suffit : implémentez-le comme un ET logique strict,
  jamais un OU).
- Aucun export massif : définissez et **documentez** une limite ; au-delà, `403` ou `429`.
- Réponse en **< 2 s**, au format `KIT/contracts/forensic-proof.schema.json` : l'événement, sa
  **preuve Merkle** jusqu'à la racine (`hklib.merkle_proof` — coordonnez-vous avec daibbar pour
  l'appeler sur les bonnes feuilles), et son **historique de garde** (lot, origine, date,
  nœuds, validité de la chaîne et de la signature, état d'intégrité).

### Journal d'audit chaîné — même algorithme que la chaîne de garde

```
current_hash = SHA256(previous_hash + contenu de la ligne)
```

Chaque recherche, refus, accès déchiffré, export, effacement → +1 ligne. **Aucune donnée
personnelle en clair dedans.** `GET /audit/access` : filtré, paginé, rôle `investigator`
requis. Métriques : `hk_forensic_access_total{result="allowed|denied"}` ; dashboard G :
`hk_audit_entries_total{action, result}`, `hk_forensic_denials_total{reason="role|case|reason|approval|export"}`,
`hk_chain_valid{chain="audit"}`.

### Crypto-effacement — contrat exact

`POST /privacy/erase/{subject_id}` (Bearer `HK_JURY_TOKEN` **et** les deux approbations) :

1. détruire la clé de données du sujet (`subject_keys.wrapped_key` → `NULL`, `destroyed_at` renseigné) ;
2. **ne touche ni** les objets WORM, **ni** leurs hash, **ni** la chaîne de garde (ils restent
   valides mathématiquement, juste illisibles pour ce sujet) ;
3. enregistrer une preuve d'effacement **sans aucune donnée personnelle** (date, sujet
   pseudonymisé, référence de la clé détruite) ;
4. incrémenter `hk_privacy_erasure_total{result}`.

Après effacement : plus personne ne peut lire les données de ce sujet, **même avec les deux
approbations**, même en lisant N1/N2/N3 directement — le déchiffrement doit échouer au niveau
cryptographique (clé absente), pas seulement au niveau applicatif (un filtre qu'on pourrait
contourner). `GET /privacy/status/{subject_id}` : dit si effacé, sans rien révéler d'autre.

### Ce qu'il ne faut PAS faire

- Ne jamais accepter une seule approbation comme suffisante pour déchiffrer.
- Ne jamais écrire de donnée personnelle en clair dans `audit_log`, même pour "debug".
- Ne pas implémenter l'effacement comme une suppression de lignes en base — c'est une
  destruction de **clé** uniquement (`subject_keys`), les archives WORM restent intactes
  par construction (elles ne peuvent de toute façon pas être modifiées).
- Ne pas laisser un export illimité "en attendant de documenter la limite plus tard" — le
  seuil doit exister dès la première version, documenté dans `README.md`.

### Exigences non fonctionnelles

Réponse `/forensics/search` < 2 s · chaîne d'audit en append-only, vérifiable en O(n) par
recalcul complet · export massif bloqué par une limite documentée et testable.

### Plan d'action (à partir de maintenant, ~14 h 35, jusqu'à 20 h 30)

1. **14h35–15h00** : lire `KIT/contracts/forensic-proof.schema.json`, le schéma `audit_log`/
   `subject_keys` dans `001_socle.sql`, et `hklib.merkle_proof`.
2. **15h00–16h30** : coder le squelette **sans attendre** daibbar — portail des 3 en-têtes
   (403 + audit si manquant), fonction de chaînage d'audit, logique de destruction de clé,
   contre des fixtures/données de test que vous créez vous-même.
3. **16h30–17h00** : ouvrir `README.md` et `PREUVES.md`, commencer à cocher Partie 1 et
   rédiger déjà la section « vie privée » (quels champs, pourquoi, limite d'export choisie) —
   ne pas attendre la fin de journée pour écrire.
4. **17h00–18h30** (une fois la Partie 3 de daibbar disponible) : brancher `/forensics/search`
   sur les vraies données stockées (preuve Merkle réelle, historique de garde réel), gate à
   deux approbations, limite d'export.
5. **18h30–19h15** : `/privacy/erase/{subject_id}` + `/privacy/status/{subject_id}` ; vérifier
   qu'après effacement les données sont illisibles partout mais Merkle/garde restent valides.
6. **19h15–19h45** : vérifier les dashboards G pendant que airkha/daibbar font leurs essais de
   charge/panne — s'assurer qu'aucune case n'affiche « pas de mesure ».
7. **19h45–20h15** : **finaliser `README.md` et `PREUVES.md`** pour toute l'équipe (vous êtes
   propriétaire de ce livrable) ; lancer `validate.py` et `preflight-submission.py --stage final`.
8. **20h15–20h30** : test décisif (archive neuve, réseau coupé), empaquetage `remettre.py`,
   envoi séparé du `.sha256`. **Plus aucune modification de code après le début de cette étape.**

### Définition de « fini »

Tous les points « à vérifier » de la Partie 5 passent, avec preuve ; `README.md` et
`PREUVES.md` complets pour les 6 parties.

---

## 10. Rappel avant chaque commit (tous agents)

- Ai-je lu le contrat exact (champs/codes HTTP) dans `SUJET.md` pour cette partie, plutôt que
  de deviner de mémoire ?
- Ai-je utilisé les fonctions de `hklib.py` plutôt que de réimplémenter de la crypto ?
- Ai-je lu les noms de variables d'env depuis `.env.example` plutôt que coder une valeur en dur ?
- Une requête refusée laisse-t-elle toujours la trace d'audit requise, et **seulement** celle-là ?
- Ai-je mis à jour `PREUVES.md` avec la commande + le résultat dès que le point est passé ?
- Ai-je mis à jour le tableau de suivi (section 6) si une autre branche a besoin de le savoir ?
