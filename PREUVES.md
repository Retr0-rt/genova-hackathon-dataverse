# Preuves — équipe genova

Cochez un point (`- [x]`) seulement quand vous l'avez **constaté**, et écrivez sa preuve juste en dessous : commande lancée et résultat, requête SQL, capture (fichier dans `preuves/`). Le jury refait les mêmes vérifications.

## Partie 1 — Démarrer le socle

- [ ] `docker compose up -d --pull never` démarre les 12 services, réseau coupé
- [x] `GET /health` répond `healthy` avec `hot`, `n1`, `n2`, `n3`
- [x] Grafana s'ouvre sur `http://localhost:${HK_GRAFANA_PORT}` sans mot de passe
- [x] Grafana s'ouvre sur la Synthèse du jury ; les 6 tableaux de bord des épreuves sont présents
- [x] les tests de `api/tests` passent
- [x] un lot du générateur arrive sur `/ingest/batch`
- [ ] chaque membre de l'équipe sait réinitialiser la plateforme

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

### Essai A4 réservé le 14/12 de 19 h 15 à 19 h 45 (Casablanca)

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

**Deuxième A4 — 14/12, 19:46:34–19:48:37 Casablanca, API `d4f5cd5`.**
Même générateur sur la VM, même commande de charge et nouvelle graine.
Les 900 lots de 500 ont reçu HTTP 202 ; le compteur serveur confirme
450 000 événements acceptés. Durée effective d’envoi : 110,05 s.
Le débit confirmé passe de 1 551 à 4 089 événements/s (×2,64) et le p99 client
des succès de 9 987,72 à 5 307,50 ms (−46,9 %). Sur les 900 observations serveur,
10 seulement sont ≤ 2,5 s : le p99 dépasse la dernière borne finie.
Les cibles de 15 000 événements/s et 50 ms restent hors d’atteinte sur cette mesure.
Les 46 sondes de santé ont répondu HTTP 200, avec un maximum de 1,580 s.
À la fin, chaque nœud avait trois objets en attente ; à 19:48:44, les trois
compteurs étaient à zéro et `/health` renvoyait `healthy`.

**A4 — 14/12, 19:18:01–19:20:10 Casablanca, API `6c6874a`.** Générateur du KIT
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
- [ ] chaque lot fautif de `sample-corpus` reçoit le code attendu
- [ ] un lot qui cumule plusieurs défauts reçoit le code du premier contrôle raté
- [ ] un lot signé correctement mais avec une autre clé est refusé en `403`
- [ ] un rejeu est refusé en `409`, un lot décalé de 5 min en `422`
- [ ] après chaque refus : aucune ligne dans `events` ni `custody`, aucun objet MinIO, une ligne dans `rejections`
- [ ] au-delà de 20 000 événements/s, `hk_pow_difficulty` passe à 8 en moins de 2 s, puis revient à 6
- [ ] les 6 métriques de la partie, `hk_rejections_total{cause}` et `hk_pow_window_events` bougent dans Grafana
- [ ] tableaux de bord A, B et D : aucune case « pas de mesure » dans la lecture simple

## Partie 3 — Nettoyer, ranger, prouver

- [ ] aucune IP, aucun `subject_id`, aucun `actor` en clair dans `events`, N1, N2, N3 ni dans `docker compose logs` — *`events`, N1, N2, N3 vérifiés (D1) ; `docker compose logs` reste à contrôler*
- [ ] aucun secret des lots de test ne se retrouve en clair, nulle part — *`03-secret-leak-batch.json` : aucun `HKDEV` dans `events` ni N1/N2/N3 (D1) ; journaux Docker à contrôler*
- [x] chaque lot accepté a 1 ligne `custody`, ses lignes `events` et un objet dans N1, N2 et N3 en moins de 5 s — *21 à 75 ms (D1)*
- [x] racine Merkle et `current_hash` recalculés à la main identiques aux nôtres — *3 lots du corpus (D1)*
- [ ] après 100 lots envoyés en parallèle, la chaîne n'a aucune branche — *30 lots en parallèle : chaîne intacte, 33 maillons, aucun parent en double (D1) ; refaire à 100 via `/ingest/batch`*
- [ ] suppression ou écrasement d'un objet N2/N3 avec le compte root refusé — *suppression de version refusée sur N2 et N3 (D1) ; écrasement à tester*
- [ ] `/storage/status` répond selon le schéma ; zones 3 et 4 de Grafana alimentées — *répond, N2/N3 `COMPLIANCE` (D1) ; validation du schéma et Grafana à faire*
- [ ] tableau de bord G : « secrets suspects restés en clair » reste à 0

## Partie 4 — Détecter et réparer

- [ ] un octet modifié dans un objet N1 : incident en moins de 15 s — *détecté en un passage de 0,11 s, intervalle 10 s (D1, passage appelé directement) ; à confirmer avec la boucle de l'API déployée*
- [x] objet N1 réparé depuis N2 sans action humaine ; incident clos dans l'audit — *N1 identique octet pour octet à la version N2 enregistrée ; incident `restored` ; audit `integrity_incident` puis `restore/success` (D1)*
- [ ] N2 arrêté : ingestion sans `5xx`, N2 indisponible visible dans Grafana en moins de 30 s — *simulé (N2 marqué indisponible) : lot accepté en 41 ms, N2 `pending` (D1) ; `docker compose stop cold-n2` réel à faire*
- [ ] N2 relancé : objets manquants rattrapés en moins de 2 min — *simulé : copie N2 recopiée et vérifiée au passage suivant (D1) ; essai réel à faire*
- [ ] âge de la dernière vérification sous 15 s
- [ ] tableaux de bord C et F : toutes les cases de la lecture simple alimentées pendant ces essais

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

- [ ] sans rôle, dossier ou justification : `403` et une ligne d'audit
- [ ] avec les trois en-têtes : résultat masqué, preuve Merkle valide, historique de garde
- [ ] une seule approbation : pas de contenu déchiffré ; deux : contenu déchiffré, audité
- [ ] export massif refusé
- [ ] après effacement : données du sujet illisibles partout, Merkle et chaîne de garde toujours valides
- [ ] l'effacement exige les deux approbations et laisse une preuve consultable
- [ ] chaîne `audit_log` recalculée intacte ; zone 5 de Grafana alimentée
- [ ] tableau de bord G : accès refusés, exports bloqués, personnes effacées, « journal d'audit intact » affichés

## Partie 6 — Tenir la charge et remettre

- [ ] 60 s à 15 000 événements/s : zéro `500`, zéro lot légitime perdu, p99 ≤ 50 ms
- [ ] pic au-delà de 20 000 événements/s : lots légitimes acceptés, PoW invalides refusés en `429`, `/health` en moins d'1 s
- [ ] les 14 métriques obligatoires et les 15 de tableau de bord exposées ; les 5 zones de la War Room avec des données réelles
- [ ] la Synthèse et les 6 tableaux de bord des épreuves alimentés pendant nos essais (aucune case « pas de mesure »)
- [ ] `validate.py --base-url` et `preflight-submission.py --stage final` : PASS
- [ ] archive décompressée dans un dossier neuf : démarre réseau coupé, `healthy` en moins de 5 min
- [ ] `README.md` complet, aucun `.env` ni clé privée dans l'archive
