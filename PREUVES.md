# Preuves — équipe genova

**Remise : 20:00 UTC le 14 décembre 2026. Référence de compétition : horloge UTC de la VM.**

Les anciens libellés « Casablanca » étaient décalés de +1 h : leurs heures ont été
normalisées ici. Les timestamps déjà UTC sont conservés. Les noms et données brutes
des rapports JSON restent inchangés ; leurs dates ISO-8601 permettent de retrouver
les instants exacts malgré certains noms de fichiers hérités.

**Bilan pour la remise.** API déployée `d4f5cd5` ; C3 réel **61/61** ;
contrôle du corpus de secrets après correctif **17/17**, compteur officiel à **0**
sur les six relevés de 18:57:09 à 18:57:34 UTC. Deuxième essai de charge :
**900/900 lots acceptés, 450 000 événements, 4 089 événements/s** ; p99 client
**5 307,50 ms**, p99 serveur **> 2,5 s**. Les objectifs **15 000 événements/s** et
**50 ms ne sont pas atteints** ; la case de validation finale de charge reste ouverte.
Les cases non cochées ci-dessous ne constituent pas des réussites implicites.

Cochez un point (`- [x]`) seulement quand vous l'avez **constaté**, et écrivez sa preuve juste en dessous : commande lancée et résultat, requête SQL, capture (fichier dans `preuves/`). Le jury refait les mêmes vérifications.

## Partie 1 — Démarrer le socle

- [ ] `docker compose up -d --pull never` démarre les 12 services, réseau coupé
- [x] construction et démarrage sans téléchargement sur copie propre — le 14/12 à 19:08 UTC, `docker compose -p hk2026-genova-remise build --pull=false --no-cache` puis `up -d --pull never` : `/health` healthy en 20 s avec volumes neufs. Images Docker déjà présentes sur la VM ; réseau externe resté disponible.
- [x] `GET /health` répond `healthy` avec `hot`, `n1`, `n2`, `n3`
- [x] Grafana s'ouvre sur `http://localhost:${HK_GRAFANA_PORT}` sans mot de passe
- [x] Grafana s'ouvre sur la Synthèse du jury ; les 6 tableaux de bord des épreuves sont présents
- [x] les tests de `api/tests` passent
  - Contrôle local sur `cherif`, après intégration de `main` (`3c47437`) :
    `python -m pytest api/tests -q` → `5 passed in 0.26s`.
    Ceci vérifie uniquement les primitives de `hklib`, pas les routes métier.
  - Après synchronisation de `main` (`fadef6b`), `irkha` (`cd0f897`) et
    `daibbar` (`ee58e7b`) : `python -m pytest api/tests -q` → `54 passed in 2.72s`.
    Périmètre : 5 primitives, 41 cas de politique d'accès et 8 cas de masquage ;
    aucune validation SQL/MinIO ou de démarrage HTTP n'en découle.
  - Après intégration de `d4f5cd5` :
    `.venv/Scripts/python.exe -m pytest api/tests -q` → **128 passed in 2.44s**.
    Dernière relance après fusion de `origin/main` à `6e72024` : **128 passed in 8.41s**.
    Les résultats réels OCI sont consignés séparément dans les parties concernées.
- [x] un lot du générateur arrive sur `/ingest/batch`
- [x] chaque membre de l'équipe sait réinitialiser la plateforme — procédure dans `README.md`, section « Démarrer, arrêter, repartir de zéro » (`docker compose down` garde les données, `docker compose down -v` efface tout, puis `build --pull=false` et `up -d --pull never`) ; connue et confirmée par daibbar, airkha et cherif le 14/12 à 19:30 UTC.

### Contrôles OCI du 14 décembre, 16 h 57 à 16 h 59 UTC

Sur `main` à `ebe674b`, après `git pull --ff-only origin main`, les neuf images
étaient présentes. La VM restait connectée. Le démarrage réseau coupé reste à prouver.

- `docker compose build --pull=false api` puis `docker compose up -d --pull never --no-build`
  et `docker compose ps -a` — 11 services actifs, contrôles de santé API, hot et
  cAdvisor au vert, `storage-init` terminé avec code 0.
- `curl -fsS "http://127.0.0.1:${HK_PUBLIC_PORT}/health"` — healthy. Latences en ms
  de hot, N1, N2 et N3 respectivement 0,80 / 2,04 / 2,01 / 2,01.
- Requêtes GET anonymes sur Grafana via `curl -fsS` — `/api/health` renvoie
  `database=ok`, `/api/dashboards/home` renvoie « HK 2026 — Synthèse du jury ».
  `/api/search` liste aussi War Room et A, B, C, D, F, G.
- `docker compose exec -T api python -` avec les clients de `app.init_storage`.
  `get_bucket_versioning("logs").status` renvoie `Enabled` sur les trois nœuds.
  `get_object_lock_config("logs")` sur N2 et N3 renvoie `COMPLIANCE`, `(365, 'Days')`.
- `python -B -m pytest api/tests -q -p no:cacheprovider` dans le venv de tests —
  5 réussites sur le socle, puis 13 tests et 8 sous-tests réussis dans une copie isolée
  de `irkha` à `979c935`. Import de `app.main` réussi sur cette copie.
- Dans le conteneur API, `generate_batch` du KIT avec la clé de développement,
  horodatage courant, graine 1329, scénario normal, un événement et 8 bits.
  Empreinte conforme à la configuration. `POST /ingest/batch` renvoie 501 sur le socle.
  Ce contrôle prouve uniquement que la requête atteint la route.

## Partie 2 — Recevoir les lots sans se faire tromper

### Vérifications unitaires du 14 décembre sur `irkha`

- `python3 -B -m unittest discover -s api/tests -p test_ingestion.py -v` sous Ubuntu
  (WSL) — 8 tests réussis. Horloge fixée à la date du corpus uniquement dans les tests.
  Codes des fichiers 01 à 08 dans l’ordre du manifeste, avec base et stockage simulés
  — 202, 202, 202, 403, 202, 409, 429, 422. Le lot frais signé de 500 événements
  produit par le générateur reçoit 403 avec une autre empreinte, puis 202 avec
  l’empreinte de confiance et 409 au rejeu. Deux copies concurrentes donnent 202 et 409.
- Fenêtre simulée — 20 000 événements à 6 bits, 20 001 à 8 bits, puis retour à 6
  après expiration. Vérification de la priorité des contrôles et des erreurs de stockage.
- `python3 -B KIT/validator-public/validate.py --self-test` — PASS (16 contrôles du KIT).
  Ces résultats ne prouvent ni la persistance réelle ni les performances HTTP.

### Essai A4 réservé le 14/12 de 18 h 15 à 18 h 45 (UTC)

Depuis un client avec le générateur du KIT et la clé de développement autorisée,
utiliser une graine différente par passage et le port API de la pile partagée.

```sh
python3 KIT/generator-dev/hk2026_generator.py load --url "$API_URL/ingest/batch" \
  --rate 15000 --duration 30 --batch-size 500 --difficulty 8 --seed "$(date +%s)"
```

La fenêtre d’envoi de 30 s vise 900 lots, soit 450 000 événements. Le générateur
prépare les lots avant l’envoi. Aligner la collecte C4 sur les envois effectifs et
garder le créneau sans redéploiement. Airkha relève `status_counts` (0 signale
une erreur de transport), `achieved_events_per_second` et `client_latency_ms.p99`
dans la sortie JSON. Consigner ces champs sans l’URL privée de la VM.
Cherif relève le p99 serveur de `hk_ingestion_seconds` sur la même période
(cible ≤ 50 ms) et daibbar vérifie le retard de chaque réplique.
Vérifier également la disponibilité de `/health` pendant les envois.

### Vérifications de bout en bout

**Deuxième A4 — 14/12, 18:46:34–18:48:37 UTC, API `d4f5cd5`.**
Même générateur sur la VM, même commande de charge et nouvelle graine.
Les 900 lots de 500 ont reçu HTTP 202 ; le compteur serveur confirme
450 000 événements acceptés. Durée effective d’envoi : 110,05 s.
Le débit confirmé passe de 1 551 à 4 089 événements/s (×2,64) et le p99 client
des succès de 9 987,72 à 5 307,50 ms (−46,9 %). Sur les 900 observations serveur,
10 seulement sont ≤ 2,5 s : le p99 dépasse la dernière borne finie.
Les cibles de 15 000 événements/s et 50 ms restent hors d’atteinte sur cette mesure.
Les 46 sondes de santé ont répondu HTTP 200, avec un maximum de 1,580 s.
À la fin, chaque nœud avait trois objets en attente ; à 18:48:44, les trois
compteurs étaient à zéro et `/health` renvoyait `healthy`.

**A4 — 14/12, 18:18:01–18:20:10 UTC, API `6c6874a`.** Générateur du KIT
exécuté sur la VM vers le port publié en boucle locale, avec les paramètres ci-dessus.
Les 30 secondes représentent la durée d’envoi visée ; l’envoi effectif a pris 116,699 s
après préparation. Le client et la pile partageaient les ressources de la VM.

| Mesure | Résultat |
|---|---|
| Générateur, 900 lots de 500 événements | 362 réponses 202, 508 réponses 422, 30 erreurs de transport (code 0) |
| Débit confirmé côté client | 1 551 événements/s pour une cible de 15 000 |
| p99 client des succès | 9 987,72 ms |
| Compteurs serveur, différence avant/après | 392 lots acceptés (196 000 événements), 508 refus `clock` |
| p99 serveur | Supérieur à 2,5 s : les 392 observations dépassent la dernière borne finie de l’histogramme. Cible ≤ 50 ms manquée. |
| Santé depuis la VM | 61/61 sondes HTTP 200, maximum 753 ms |
| Objets en attente en fin de mesure | 0 sur chacun des trois nœuds |

Le générateur horodate tous les lots avant l’envoi. Les 508 refus correspondent au
contrôle de fraîcheur. L’écart entre succès client et acceptations serveur est de
30 lots, égal au nombre d’erreurs de transport ; le rapprochement porte sur les
compteurs agrégés. Le signal connu du panneau G provient du marqueur
`[SECRET:<kind>]` relevé par C3. Le détecteur officiel est resté actif.

Le 14/12 à 17 h 57 UTC sur OCI, `git pull --ff-only` a avancé `main` à
`6c6874a`. Après `docker compose build api` et `docker compose up -d --pull never`,
`GET /health` sur le port publié a renvoyé `healthy`. Le client Python sur la VM a
utilisé `hk2026_generator.generate_batch` (deux événements, difficulté 8) pour produire
deux lots frais. Deux POST successifs du premier corps sur `/ingest/batch` ont donné
202 puis 409. Deux threads synchronisés par une barrière ont envoyé simultanément le
second corps sur la même route et obtenu un 202 et un 409.

- [x] un lot valide du générateur est accepté (`202`)

  OCI, fusion `8456f08` — `python -B -m pytest api/tests -q -p no:cacheprovider`
  donne 29 tests et 8 sous-tests réussis. `docker compose run --rm --no-deps -T` avec
  le code fusionné monté en lecture seule, Uvicorn sur le loopback du conteneur,
  base et MinIO partagés. Un lot frais du générateur (2 événements, PoW 8) envoyé
  via HTTP reçoit 202, avec réplication déclarée ok sur N1/N2/N3. Le même corps
  envoyé à nouveau reçoit 409. Un lot de test accepté et un refus de rejeu sur la pile.
- [x] chaque lot fautif de `sample-corpus` reçoit le code attendu — les fixtures sont datées (manifeste : « régénérer avec --created-at now ») ; le 14/12 à 19:55 UTC, chaque cas régénéré frais avec le générateur puis envoyé à l'API : 01 normal 202, 02 mixte 202, 03 fuite de secret 202, 04 signature invalide 403 `signature`, 05 premier envoi 202 puis 06 copie 409 `replay`, 07 PoW insuffisant (nonce 0) 429 `pow`, 08 horloge décalée de 5 min 422 `clock`.
- [x] un lot qui cumule plusieurs défauts reçoit le code du premier contrôle raté — le 14/12 à 19:55 UTC, sur l'API : structure+PoW → 422 `structure` ; PoW+hash+horloge → 429 `pow` ; hash+signature+horloge → 422 `hash` ; clé+horloge → 403 `key` ; signature+horloge → 403 `signature`. Ordre conforme au tableau des 7 contrôles du sujet.
- [x] un lot signé correctement mais avec une autre clé est refusé en `403` — le 14/12 à 19:25:18 UTC, lot du générateur signé avec une clé P-256 neuve (`openssl genpkey`) : `403 {"detail":"key"}` ; `04-invalid-signature-batch.json` : `403 {"detail":"signature"}`. Remarque : `setup-keys` du générateur recrée toujours la même clé de développement, d'où l'usage d'`openssl`.
- [x] un rejeu est refusé en `409`, un lot décalé de 5 min en `422` — le 14/12 à 19:08 UTC, POST de lots frais du générateur sur OCI : 202 puis 409 ; lot signé à −300 s : 422.
- [x] deux envois simultanés du même lot donnent un 202 et un 409 — deux threads synchronisés par barrière sur la route HTTP réelle, le 14/12 à 19:08 UTC.
- [x] après chaque refus : aucune ligne dans `events` ni `custody`, aucun objet MinIO, une ligne dans `rejections` — le 14/12 à 19:25 UTC, trois refus (`key` 403, `clock` 422, `signature` 403) : `events` 5→5, `custody` 1→1, objets N1 1→1, `rejections` 2→5 (une ligne par refus, avec `batch_id`, `cause`, `http_code`).
- [ ] au-delà de 20 000 événements/s, `hk_pow_difficulty` passe à 8 en moins de 2 s, puis revient à 6
- [ ] les 6 métriques de la partie, `hk_rejections_total{cause}` et `hk_pow_window_events` bougent dans Grafana
- [ ] tableaux de bord A, B et D : aucune case « pas de mesure » dans la lecture simple — *captures du 14/12 à 19:35–19:36 UTC dans `preuves/grafana/`. Non atteint : « pas de mesure » sur CPU (A), redémarrages de conteneurs (B) et « refus déclarés = refus enregistrés » (D) ; les mesures par conteneur (cAdvisor) n'arrivent pas dans Grafana. Constat de A pendant l'essai à ~1 900 évén./s : p99 74,7 ms (> 50 ms). Les 14 040 événements « reçus non enregistrés » sont 69 lots refusés en `clock` (422) **à la fin** de l'envoi (pic de 19:32:00–19:32:04 sur D) : `hk2026_generator load` prépare tous les lots avec `created_at` = heure de départ, et notre envoi durait 120 s ; les derniers lots dépassaient donc la fenêtre de fraîcheur de 120 s du sujet (contrôle 6). Refus conforme au sujet, artefact de la durée choisie, pas une perte côté serveur ; un essai de 60 s comme celui du jury n'est pas concerné. Cause des « pas de mesure » CPU/mémoire/redémarrages : cAdvisor journalise `failed to identify the read-write layer ID … /var/lib/docker/image/overlayfs/layerdb/mounts/… no such file or directory` sur la VM OCI (stockage d'images Docker en mode containerd) ; il ne remonte donc aucun conteneur. Configuration de l'hôte, pas de notre code. D : 27 signatures/clés refusées, 83 horloges refusées, 0 maillon sans signature valide, chaîne intacte.*

### Corpus transmis tel quel à l’API le 14/12 à 19:07 UTC

`urllib.request`, POST de chaque fichier de `KIT/sample-corpus` sur la pile OCI ;
sources synchronisées à `6e72024`, image API issue de `d4f5cd5`.
Le manifeste précise que les fixtures ont une date fixe. Les contrôles de fraîcheur
restent actifs, ce qui explique le résultat du couple de fixtures de rejeu.

| Fichier | Code HTTP | Cause |
|---|---|---|
| 01-normal-batch.json | 422 | clock |
| 02-mixed-security-batch.json | 422 | clock |
| 03-secret-leak-batch.json | 422 | clock |
| 04-invalid-signature-batch.json | 403 | signature |
| 05-replay-first.json | 422 | clock |
| 06-replay-copy.json | 422 | clock |
| 07-insufficient-pow-batch.json | 429 | pow |
| 08-clock-skew-future.json | 422 | clock |

## Partie 3 — Nettoyer, ranger, prouver

- [x] aucune IP, aucun `subject_id`, aucun `actor` en clair dans `events`, N1, N2, N3 ni dans `docker compose logs` — *`events`, N1, N2, N3 vérifiés (D1) ; `docker compose logs` complet (3 080 lignes, 14/12 19:00 UTC) : 0 valeur du corpus, 0 `HKDEV`. Seules IP présentes : celles des membres de l'équipe dans le journal d'accès de Grafana (consultation des tableaux), aucune donnée de log*
- [x] aucun secret des lots de test ne se retrouve en clair, nulle part — *`03-secret-leak-batch.json` : aucun `HKDEV` dans `events` ni N1/N2/N3 (D1) ni dans `docker compose logs` ; marqueur `[REDACTED:<kind>]` non reconnu par le détecteur officiel (tests sur les 5 gabarits)*
- [x] chaque lot accepté a 1 ligne `custody`, ses lignes `events` et un objet dans N1, N2 et N3 en moins de 5 s — *21 à 75 ms (D1)*
- [x] racine Merkle et `current_hash` recalculés à la main identiques aux nôtres — *3 lots du corpus (D1)*
- [x] après 100 lots envoyés en parallèle, la chaîne n'a aucune branche — *après les deux essais A4 (900 lots concurrents chacun) : 1 531 maillons, 1 531 `previous_hash` distincts, `hk_chain_valid{chain="custody"}` = 1 (14/12 19:00 UTC)*
- [ ] suppression ou écrasement d'un objet N2/N3 avec le compte root refusé — *suppression de version refusée sur N2 et N3 (D1) ; écrasement à tester*
- [x] `/storage/status` répond selon le schéma ; zones 3 et 4 de Grafana alimentées — *réponse validée contre `KIT/contracts/storage-status.schema.json` (jsonschema, 14/12 19:00 UTC) : conforme. War Room à 19:34 UTC (`preuves/grafana/war-room-20261214-1934Z.png`), après 2 min de trafic (1 131 lots acceptés, 110 refus) : zone 3 = âge de vérification 11,5 s, 0 incident, 0 restauration, 10 derniers maillons `valid` ; zone 4 = retard de réplication n1 8 ms, n2 12,8 ms, n3 12,3 ms*
- [x] tableau de bord G : « secrets suspects restés en clair » reste à 0 — *après correctif `d4f5cd5`, corpus 03 frais : six relevés instantanés et maximum glissant 15 min à 0 entre 18:57:09 et 18:57:34 UTC ; preuve ci-dessous, sans effacer les anciennes mesures*

## Partie 4 — Détecter et réparer

- [x] un octet modifié dans un objet N1 : incident en moins de 15 s — *API déployée `d4f5cd5`, 14/12 19:00:08 UTC : 1 octet modifié dans `batches/384dce89-….json` sur N1 → incident détecté ET réparé depuis N2 en **9,4 s**, statut `restored`, sans action humaine*
- [x] objet N1 réparé depuis N2 sans action humaine ; incident clos dans l'audit — *N1 identique octet pour octet à la version N2 enregistrée ; incident `restored` ; audit `integrity_incident` puis `restore/success` (D1)*
- [x] N2 arrêté : ingestion sans `5xx`, N2 indisponible visible dans Grafana en moins de 30 s — *essai réel 14/12 18:52–18:55 UTC (heure VM) sur `d4f5cd5` : 200/200 lots signés acceptés en 202 pendant la panne, aucun 5xx ; `hk_storage_healthy{node="n2"}` à 0 dès le retour de `docker compose stop` ; `/health` = `degraded`, n2 `unhealthy`. Lecture Grafana non chronométrée séparément (Prometheus non publié sur l'hôte)*
- [x] N2 relancé : objets manquants rattrapés en moins de 2 min — *essai réel : 200 copies N2 en attente → 0 en **16 s** après `docker compose start cold-n2`, recopiées et relues (SHA-256) ; 0 écriture N2 échouée ; `hk_chain_valid` custody et audit = 1 ; `/health` healthy*
- [x] âge de la dernière vérification sous 15 s — *API déployée : `/integrity/status` → âge 3,7 s, passage de 0,04 s, intervalle 10 s*
- [x] tableaux de bord C et F : toutes les cases de la lecture simple alimentées pendant ces essais — captures du 14/12 à 19:07–19:08 UTC dans `preuves/grafana/` : C = 1 altération, 1 réparation, 0 non réparée, 18,7 ms détection→réparation, dernière vérification 4 s, chaîne intacte OUI ; F = N2 joignable OUI, panne signalée OUI, retard N2 9,50 ms, 0 objet en attente, N2 a rattrapé N1 (1 531 objets), essai d'arrêt N2 visible en rouge sur les sondes et l'API. La case « le service a continué d'enregistrer » affiche le débit courant (0, en rouge, à 19:08 car plus aucun envoi), avec le pic pendant la panne dans sa courbe.

### D1 — Parties 3 et 4 contre la vraie pile (14/12, 17 h 02 UTC) : 61/61 contrôles

Code de `daibbar` (`a31f156`), exécuté dans un conteneur jetable de l'image API, sur le
réseau `data`, contre la vraie base et les 3 vrais MinIO — l'API partagée n'a pas été
redéployée. Commande (depuis le dossier du dépôt sur la VM) :

```
docker compose run --rm --no-deps -T -v "$PWD/api/app:/srv/app:ro" -v "$PWD/scripts:/d1:ro" \
  -v "$PWD/KIT/sample-corpus:/kit:ro" api python /d1/d1_storage_integrity.py
```

Le script (`scripts/d1_storage_integrity.py`) appelle `storage.store_batch` avec un `batch_id`
neuf par lot puis vérifie directement en base et dans MinIO : SHA-256 des objets = `custody`,
manifestes N2/N3, absence d'IP/`subject_id`/`actor`/secret en clair, rejeu refusé **sans
nouvelle version MinIO**, 30 lots concurrents sans branche, suppression WORM refusée
(`InvalidRequest`), octet modifié dans N1 détecté et réparé depuis N2, rattrapage de N2,
`hk_chain_valid` custody/audit à 1, `/storage/status` et `/integrity/status`.
Limites : la Partie 2 (7 contrôles) n'est pas dans ce test ; la panne de N2 est simulée
côté API, pas par arrêt du conteneur.

## Partie 5 — Enquêter sans surveiller

Premier incrément local : `python -m pytest api/tests -q` → **46 passed**,
dont 41 cas de politique d'accès dans `test_access.py`. Les scénarios couvrent les
en-têtes requis, la double approbation, les secrets vides, la pagination, le quota
glissant et concurrent, et les métadonnées d'audit pseudonymisées.
Ces tests n'utilisent aucune base ni archive et ne prouvent pas encore l'audit durable,
le déchiffrement, l'effacement ou les routes HTTP ; ces points ont ensuite été vérifiés par C3.

Raccordement C2 : `.venv/Scripts/python.exe -m pytest api/tests -q` →
**114 passed in 4.84s**. Exécution locale Windows/Python 3.13, FastAPI 0.115.12 et
Starlette 0.46.2. Les tests C2 utilisent les quatre vraies routes HTTP, avec audit,
connexion SQL et stockage simulés ; le chiffrement/déchiffrement du contenu est réel.
Validation du contrat `forensic-proof.schema.json` par JSON Schema 2020-12, y compris
ses formats UUID/date, en accès masqué, déchiffré et après effacement simulé.
Preuve absente → `503` audité ; preuve altérée → `409` ; aucun résultat → `404`.
Sont aussi vérifiés : audit avant accès, absence de données si l'audit échoue, quota
non contourné par `X-Forwarded-For`, filtres SQL paramétrés, copies d'archives vérifiées,
effacement idempotent et reprise après panne de l'audit final.
Le contrôle AST de `main.py` confirme que seules les signatures/corps des quatre routes
et l'affectation du singleton dans `lifespan` diffèrent de `019a656`.
À ce stade C2, les tests de bout en bout étaient différés jusqu'à A1 ; les résultats
C3 ci-dessous les complètent. Aucun déploiement effectué par cherif.

### C3 réel — 14/12 à 18:00:52 UTC, version déployée `6c6874a`

**61 contrôles réussis, 0 échec, durée du scénario : 0,283 s.** Rapport complet :
`preuves/C3-20261214-180055Z.json`. Exécution de `scripts/c3_forensics.py` sur le
Python de l'image API, en vrai HTTP vers `127.0.0.1:8080`, puis vérifications directes
sur PostgreSQL et les trois MinIO. Commande dans le dossier du dépôt de la VM :

```bash
docker compose exec -T api python - --deployment 6c6874a < scripts/c3_forensics.py
```

Le script a été transmis sur stdin depuis le poste de cherif, sans changer les fichiers
ni redéployer la VM. Les SHA-256 des fichiers déployés `main.py`, `forensics.py` et
`ingestion.py` ont été comparés aux blobs Git de `6c6874a` et correspondent.
Un seul lot synthétique de trois événements est créé ; seule sa propre clé de sujet
est détruite. Références techniques conservées dans le rapport (batch/log/pseudonymes).

- [x] sans rôle, dossier ou justification : `403` et une ligne d'audit — *3 refus et 3 vérifications directes d'audit (C3)*
- [x] avec les trois en-têtes : résultat masqué, preuve Merkle valide, historique de garde — *contenu `[MASKED]`, preuve recalculée et chaîne de garde valide (C3)*
- [x] une seule approbation : pas de contenu déchiffré ; deux : contenu déchiffré, audité — *A seul et B seul refusés ; A+B déchiffre le vrai contenu avant effacement ; secret toujours masqué (C3)*
- [x] export massif refusé — *10e requête à limite 100 : `429`, avec motif `export` en audit ; aucun quota réinitialisé (C3)*
- [x] après effacement : données du sujet illisibles partout, Merkle et chaîne de garde toujours valides — *`wrapped_key IS NULL`, `destroyed_at IS NOT NULL`, lecture de clé impossible, API `[ERASED]` avec A+B ; SHA-256 des trois archives et quatre hash de garde inchangés (C3)*
- [x] l'effacement exige les deux approbations et laisse une preuve consultable — *jeton absent/invalide et approbations absentes refusés sans détruire la clé ; succès audité et retrouvé par `/audit/access?action=erase&result=success` (C3)*
- [x] chaîne `audit_log` recalculée intacte ; zone 5 de Grafana alimentée — *`audit.verify_chain` réel retourne vrai ; compteurs War Room non vides dans Prometheus, rapport de monitoring ci-dessous*
- [x] tableau de bord G : accès refusés, exports bloqués, personnes effacées, « journal d'audit intact » affichés — *dashboard `hk2026-jury-g` servi par Grafana ; requêtes des quatre panneaux non vides : refus > 0, exports > 0, effacés = 1, audit = 1*

Monitoring : `preuves/C3-monitoring-20261214.json` contient les réponses Prometheus et
la confirmation du dashboard G via l'API Grafana. Les incréments glissants sont des
estimations Prometheus, pas des comptes entiers du scénario.

**Point distinct : corriger notre marqueur de masquage, sans modifier le détecteur :** le panneau G « secrets suspects »
atteint 3 sur notre lot, car l'expression du kit reconnaît le mot `SECRET:token` dans
le marqueur de remplacement `[SECRET:token]`. Vérification SQL sur nos seules lignes :
3 lignes exactement `C3 [SECRET:token]`, **0 marqueur brut HKDEV**, 3 faux positifs du
détecteur ; après retrait des seuls marqueurs connus dans un SELECT diagnostique, 0 suspect. Tests SELECT sur un
mot de passe synthétique et un marqueur suivi d'un mot de passe : ils restent détectés.
Preuve : `preuves/C3-detector-20261214.json`. Aucun compteur ni détecteur n'a été modifié.
La proposition SQL n'a pas été retenue (décision de Claude, `48637b0`). Daibbar a
remplacé notre sortie par `[REDACTED:<kind>]` dans `d4f5cd5`, redéployé par airkha.
Le contrôle réel ci-dessous clôt ce point ; les anciennes valeurs sont conservées.

### Corpus 03 après correctif — 14/12, 18:57:09–18:57:34 UTC

**17 contrôles réussis, 0 échec, 25,075 s**, sur l'API déployée `d4f5cd5`,
`/health` healthy avant l'envoi. Rapport :
`preuves/redaction-postfix-20261214-185738Z.json` ; script :
`scripts/verify_secret_corpus.py`. Les fichiers déployés ont été comparés aux blobs
Git de `d4f5cd5`. Aucun redéploiement ni changement du détecteur officiel.

Le tableau `logs` du fichier officiel `03-secret-leak-batch.json` reste intact,
ainsi que son hash et sa signature, tous deux vérifiés. Seule l'enveloppe est
renouvelée : identifiant, date, défi et nonce PoW (8 bits). Les quatre familles
token/password/cookie/key sont présentes. Le lot frais reçoit **HTTP 202**.
Vérification SQL limitée à ce lot : **8 lignes**, **0 HKDEV brut**, **0 ancien
marqueur `[SECRET:`**, **8 lignes `[REDACTED:`**, **0 correspondance** avec
l'expression régulière officielle, lue sans la modifier.

Commande exécutée dans le dépôt de la VM, script transmis sur stdin ; les deux
arguments Base64 proviennent exclusivement du corpus public et de l'expression
officielle de `monitoring/exporters/postgres-queries.yaml` :

```bash
docker compose exec -T api python - --deployment d4f5cd5 \
  --fixture-b64 "$CORPUS_B64" --detector-pattern-b64 "$PATTERN_B64" \
  < scripts/verify_secret_corpus.py
```

Six requêtes Prometheus espacées de 5 s : `hk_db_secret_scan_suspects` = **0**
à chaque fois ; `max_over_time(hk_db_secret_scan_suspects[15m])` = **0** également.
Le panneau G était donc vert pendant cette observation. La conclusion porte sur
cette fenêtre de 25 s ; l'ancien faux positif reste documenté dans les rapports C3/C4.

## Partie 6 — Tenir la charge et remettre

- [ ] 60 s à 15 000 événements/s : zéro `500`, zéro lot légitime perdu, p99 ≤ 50 ms
- [ ] pic au-delà de 20 000 événements/s : lots légitimes acceptés, PoW invalides refusés en `429`, `/health` en moins d'1 s
- [ ] les 14 métriques obligatoires et les 15 de tableau de bord exposées ; les 5 zones de la War Room avec des données réelles — *métriques : `validate.py --base-url` PASS (`live_metrics` et `live_metrics_dashboard` : aucune absente). War Room : zones 1 à 4 alimentées ; zone 5 partielle (journal d'audit « No data » dans le panneau), donc non coché.*
- [ ] la Synthèse et les 6 tableaux de bord des épreuves alimentés pendant nos essais (aucune case « pas de mesure ») — *Synthèse à 19:37 UTC : API OUI, 3 archives joignables, chaînes intactes OUI, 0 incident non réparé, G = 0 secret en clair ; mais CPU et mémoire « pas de mesure » (cAdvisor), donc non coché.*
- [ ] `validate.py --base-url` et `preflight-submission.py --stage final` : PASS
- [ ] archive décompressée dans un dossier neuf : démarre réseau coupé, `healthy` en moins de 5 min
- [x] `README.md` complet, aucun `.env` ni clé privée dans l'archive — clone neuf de `main` le 14/12 à 19:20 UTC : `git ls-files` ne contient aucun `.env`, `.key` ni clé privée ; contrôles `fichiers_secrets` et `liens_hors_rendu` du préflight : PASS ; assistants IA déclarés dans le README.

### Observation passive C4 — 2026-12-14 18:15 UTC

Rapport : `preuves/C4-20261214-1915.json`. État : `no_ingestion_observed` ; 25/25
échantillons exploitables sur 120,009 s, aucune erreur de collecte. Aucun événement
accepté pendant cette première fenêtre ; p99 non mesurable faute de nouveaux lots.
Compteur 5xx inchangé et chaîne d'audit à 1. Ne pas interpréter cette fenêtre comme
une validation du scénario 15 000 événements/s : les envois ont commencé plus tard.

Collecte en lecture seule des métriques, sans lancement de charge ni redéploiement. La commande et le p99 du générateur client doivent être fournis par airkha. Ces observations ne suffisent pas à cocher la validation de charge finale.

### A4 — mesure du faux positif connu pendant la charge, détecteur officiel inchangé

À **18:21:52 UTC**, `hk_db_secret_scan_suspects = 1017` ; les compteurs API
valaient 450 011 événements reçus et 196 007 acceptés. Instantané :
`preuves/C4-secret-detector-20261214-182156Z.json`. Ces compteurs cumulatifs ne donnent
pas à eux seuls le débit ni un bilan final de pertes : les résultats client d'airkha
et la fenêtre exacte d'envoi restent nécessaires.

À **18:23:03 UTC**, le compteur instantané est revenu à **0**, mais la vraie
requête du panneau G, sur sa fenêtre par défaut de 15 minutes,
`max_over_time(hk_db_secret_scan_suspects[15m])`, vaut encore **1042** : la case est
rouge à cause du faux positif connu du marqueur `[SECRET:]` avant correction.
Rapport : `preuves/C4-G-secret-panel-20261214-182306Z.json`.

Conformément à la décision de Claude (`48637b0`), **ne pas modifier
`monitoring/exporters/postgres-queries.yaml`**, les compteurs ou les archives pour
faire passer la case au vert. Corriger notre marqueur après 18:45 ; lors du contrôle
post-déploiement avec `03-secret-leak-batch.json`, relever à la fois le compteur
instantané et le maximum du panneau. Son historique peut encore contenir les anciens
faux positifs jusqu'à expiration de la fenêtre ; ne pas annoncer « reste à 0 » avant
de l'avoir réellement observé sur la période du test.

La collecte passive des métriques API a été prolongée jusqu'à 18:45. Une seconde
collecte à partir de 18:21:56, toutes les 10 s, inclut le compteur officiel obtenu
par Prometheus depuis le réseau du conteneur. Les deux rapports terminés sont
publiés ci-dessous ; aucune charge ni aucun redéploiement par cherif.

### A4 — rapprochement avec les mesures client publiées par airkha (`4f4b358`)

Créneau effectivement mesuré : **18:18:01–18:20:10 UTC**, API `6c6874a`.
Commande et paramètres (URL privée conservée hors du dépôt) :

```bash
python3 KIT/generator-dev/hk2026_generator.py load --url "$API_URL/ingest/batch" \
  --rate 15000 --duration 30 --batch-size 500 --difficulty 8 --seed "$(date +%s)"
```

Les 30 s sont l'objectif d'envoi ; airkha mesure **116,699 s d'envoi effectif après
préparation**. Le générateur et les services partageaient les ressources de la VM.

| Mesure | Résultat constaté | Conclusion |
|---|---|---|
| 900 lots de 500 événements, client | 362 réponses `202`, 508 réponses `422`, 30 erreurs de transport | Aucun succès inventé pour les erreurs réseau |
| Débit confirmé client | 1 551 événements/s | Cible 15 000 non atteinte |
| p99 client des succès | 9 987,72 ms | Latence élevée |
| Compteurs serveur, delta | 392 lots / 196 000 événements acceptés, 508 refus de fraîcheur | Les 30 acceptations supplémentaires correspondent à l'écart agrégé des erreurs de transport |
| p99 serveur | **> 2,5 s**, au-delà de la dernière borne finie | Cible ≤ 50 ms non atteinte ; aucune estimation finie fiable |
| Santé mesurée par airkha | 61/61 HTTP 200, maximum 753 ms | API disponible pendant cette mesure |
| Réplication en fin d'essai | 0 objet en attente sur N1/N2/N3 | Pas de retard restant signalé |

Vérification indépendante de cherif par différence entre le premier échantillon C4
et un instantané après l'envoi : **196 000 événements acceptés, 392 lots mesurés,
aucun redémarrage API, compteur HTTP 5xx inchangé**. Les 392 nouvelles observations
sont dans la borne `+Inf` au-delà de 2,5 s : rapport
`preuves/C4-server-counters-20261214-182811Z.json` et échantillons sources.
La moyenne sur toute la fenêtre passive, incluant l'attente sans envoi, n'est pas le
débit effectif du générateur ; utiliser les temps d'airkha pour celui-ci.

Les lots sont horodatés avant leur préparation/envoi ; les 508 refus `clock` restent
des refus de fraîcheur conformes au contrôle. Ne pas désactiver cette règle pour
faire passer le test. **Aucune case de validation finale de charge n'est cochée.**
Le faux positif du marqueur `[SECRET:]` est un point de mesure distinct de ces
limites de débit et de latence. Le gel de déploiement a été respecté jusqu'à 18:45.

### Deuxième A4 — résultat final publié par airkha (`5992cca`)

**14/12, 18:46:34–18:48:37 UTC, API `d4f5cd5`.** Même commande du KIT
reproduite ci-dessus (`--rate 15000 --duration 30 --batch-size 500 --difficulty 8`),
nouvelle graine ; client et services sur la même VM. Les 30 s désignent l'objectif
d'envoi ; l'envoi effectif prend **110,05 s** après préparation des lots.

| Mesure | Résultat constaté | Conclusion |
|---|---|---|
| Client, 900 lots × 500 événements | **900/900 HTTP 202** | Tous les lots de cet essai acceptés |
| Compteur serveur | **450 000 événements acceptés** | Concorde avec les 900 lots |
| Débit confirmé client | **4 089 événements/s** | Amélioration ×2,64 ; cible 15 000 non atteinte |
| p99 client des succès | **5 307,50 ms** | Amélioration de 46,9 % par rapport au premier essai |
| Histogramme serveur | 900 observations, seulement 10 ≤ 2,5 s | **p99 > 2,5 s** ; cible 50 ms non atteinte ; valeur exacte non mesurable avec ces bornes |
| Santé | **46/46 HTTP 200**, maximum 1,580 s | Disponible pendant les sondes ; maximum supérieur à 1 s |
| Réplication | 3 objets en attente par nœud à la fin, puis 0 sur les trois à 18:48:44 UTC | Files vidées ; `/health` healthy |

Cette mesure de 30 s visées ne démontre pas le critère final « 60 s à 15 000
événements/s, p99 ≤ 50 ms ». **Ce critère reste non validé.** Les deux essais et
leurs refus/erreurs restent consignés ; le second ne remplace pas l'historique du premier.

### Observation passive C4 — 2026-12-14 18:20 UTC

Rapport brut : `preuves/C4-20261214-1920.json`, du **18:20:11 au 18:44:57 UTC**.
298/298 relevés, aucune erreur, +5 000 événements / 10 lots. La moyenne de
**3,367 événements/s** sur 1 484,887 s inclut l'attente : ce n'est pas le débit
du générateur pendant l'envoi. Le collecteur initial écrit `2.5` comme estimation
p99 ; c'est la dernière borne finie de l'histogramme, **pas un p99 exact** : le
dépassement de cette borne doit se lire **> 2,5 s**. Le rapport brut est conservé.
Compteur officiel non recueilli par ce premier collecteur (`null`) ; le second
ci-dessous le relève. Audit à 1, aucun 5xx ni redémarrage API observé.

### Observation passive C4 — 2026-12-14 18:21 UTC

Rapport : `preuves/C4-20261214-1921.json`, du **18:21:56 au 18:44:57 UTC**.
139/139 relevés, aucune erreur, aucun nouvel événement accepté : p99 non mesurable.
Compteur officiel minimum/maximum : **0 / 1 017**, avant le correctif du marqueur ;
faux positif connu documenté plus haut. Audit à 1, aucun 5xx ni redémarrage API.
Cette fenêtre passive ne couvre pas le second A4. Les temps ISO UTC des deux
rapports priment sur leurs noms hérités à +1 h ; aucune donnée brute n'a été réécrite.
