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

### Essai à exécuter après D2 et annonce du créneau

Depuis un client avec le générateur du KIT et la clé de développement autorisée,
utiliser une graine différente par passage et le port API de la pile partagée.

```sh
python3 KIT/generator-dev/hk2026_generator.py load --url "$API_URL/ingest/batch" \
  --rate 15000 --duration 30 --batch-size 500 --difficulty 8 --seed "$(date +%s)"
```

Relever les codes HTTP, le débit, le p99 client, le p99 serveur de
`hk_ingestion_seconds`, la disponibilité de `/health` et le retard de chaque réplique.

### Vérifications de bout en bout

- [ ] un lot valide du générateur est accepté (`202`)
- [ ] chaque lot fautif de `sample-corpus` reçoit le code attendu
- [ ] un lot qui cumule plusieurs défauts reçoit le code du premier contrôle raté
- [ ] un lot signé correctement mais avec une autre clé est refusé en `403`
- [ ] un rejeu est refusé en `409`, un lot décalé de 5 min en `422`
- [ ] après chaque refus : aucune ligne dans `events` ni `custody`, aucun objet MinIO, une ligne dans `rejections`
- [ ] au-delà de 20 000 événements/s, `hk_pow_difficulty` passe à 8 en moins de 2 s, puis revient à 6
- [ ] les 6 métriques de la partie, `hk_rejections_total{cause}` et `hk_pow_window_events` bougent dans Grafana
- [ ] tableaux de bord A, B et D : aucune case « pas de mesure » dans la lecture simple

## Partie 3 — Nettoyer, ranger, prouver

- [ ] aucune IP, aucun `subject_id`, aucun `actor` en clair dans `events`, N1, N2, N3 ni dans `docker compose logs`
- [ ] aucun secret des lots de test ne se retrouve en clair, nulle part
- [ ] chaque lot accepté a 1 ligne `custody`, ses lignes `events` et un objet dans N1, N2 et N3 en moins de 5 s
- [ ] racine Merkle et `current_hash` recalculés à la main identiques aux nôtres
- [ ] après 100 lots envoyés en parallèle, la chaîne n'a aucune branche
- [ ] suppression ou écrasement d'un objet N2/N3 avec le compte root refusé
- [ ] `/storage/status` répond selon le schéma ; zones 3 et 4 de Grafana alimentées
- [ ] tableau de bord G : « secrets suspects restés en clair » reste à 0

## Partie 4 — Détecter et réparer

- [ ] un octet modifié dans un objet N1 : incident en moins de 15 s
- [ ] objet N1 réparé depuis N2 sans action humaine ; incident clos dans l'audit
- [ ] N2 arrêté : ingestion sans `5xx`, N2 indisponible visible dans Grafana en moins de 30 s
- [ ] N2 relancé : objets manquants rattrapés en moins de 2 min
- [ ] âge de la dernière vérification sous 15 s
- [ ] tableaux de bord C et F : toutes les cases de la lecture simple alimentées pendant ces essais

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
