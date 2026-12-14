# Équipe genova — Chronique de confiance

> Branche de développement : les tests unitaires ne constituent pas une validation de la
> pile partagée sur OCI. Les preuves de bout en bout restent dans `PREUVES.md`.

## Démarrer, arrêter, repartir de zéro

```bash
docker compose build --pull=false
docker compose up -d --pull never      # API : http://localhost:19443  ·  Grafana : http://localhost:19300 (Synthèse du jury)
docker compose down                    # arrêter (les données restent)
docker compose down -v                 # tout effacer
```

Les images `hk2026/*` doivent déjà être chargées et les variables officielles injectées
via `.env` en développement ou par le jury. Les dépendances de l'image API proviennent
de `vendor/wheels/`. Sur la VM partagée, coordonner tout démarrage/redéploiement avec
airkha ; la commande `down -v` est réservée à un environnement jetable de test.

## Notre architecture

FastAPI utilise le pool asynchrone psycopg et les trois clients MinIO du socle.
`storage.py` nettoie et chiffre les logs, écrit l'index Hot et les archives, puis tient
la chaîne de garde. `integrity.py` vérifie les archives et rattrape les copies manquantes.
`audit.py` est l'unique implémentation du journal chaîné partagé entre intégrité et
vie privée. Les quatre routes de la Partie 5 délèguent à `forensics.py`, qui applique
l'instance unique de `ForensicAccessPolicy`, exige un audit avant réponse et accède
aux données par les fonctions de `storage.py`. Prometheus et Grafana observent ces
composants. `ingestion.py` applique les sept contrôles avant d'appeler le stockage.

## Nos choix de vie privée

La politique d'accès est implémentée dans `api/app/access.py` et raccordée aux quatre
routes HTTP via `api/app/forensics.py`. Les décisions passent par l'audit partagé avant
la réponse. Si cet audit échoue, la route renvoie `503` sans exposer de données.

- Recherche : rôle `investigator`, dossier non vide et justification de 20 à 300
  caractères (après retrait des espaces extérieurs). Sans approbations, le plan d'accès
  impose un résultat masqué. Une approbation isolée ou incorrecte est refusée ; les deux
  secrets configurés sont nécessaires pour autoriser le déchiffrement.
- Effacement : jeton Bearer du jury et les deux approbations sont nécessaires. La
  politique autorise le contrôleur à appeler `storage.destroy_subject_key`, sans
  réécrire l'effacement ni modifier les archives. Un secret de configuration absent ne peut jamais
  autoriser une requête vide par accident.
- Export : 100 résultats maximum par page et profondeur maximale de 1 000 résultats.
  Un budget supplémentaire réserve au plus **1 000 lignes demandées par fenêtre glissante
  de 60 secondes et par IP de connexion**, toutes requêtes et tous dossiers confondus.
  Changer de dossier, de requête ou présenter deux approbations ne remet pas le budget à
  zéro. Les réservations comptent les lignes demandées, même si moins de lignes existent.
  Une page trop grande est refusée en `403`, un budget épuisé en `429`.
- Le contrôleur doit fournir l'IP de la connexion réelle, sans faire confiance à un
  en-tête `X-Forwarded-For` non validé. Seul son HMAC reste en mémoire dans le limiteur.
  Celui-ci est partagé entre les requêtes du processus, protégé contre la concurrence,
  et limité à 4 096 clients actifs. À saturation, les nouveaux clients sont refusés en
  `429` ; aucun budget actif n'est évincé pour permettre un contournement.
- Les recherches acceptent un UUID de log/lot, un pseudonyme HMAC de 16 caractères hex,
  ou une empreinte de 64 caractères hex. Les jokers et IP brutes sont refusés.
- Les métadonnées destinées à l'audit contiennent des HMAC du client, du dossier, du
  motif et de la requête, sans recopier ces entrées libres ni les secrets d'approbation.

Le nettoyage des logs et le chiffrement par sujet relèvent du pipeline de la Partie 3.
Le code de daibbar et ses corrections (`a31f156`, fusion `019a656`) sont intégrés sur
cette branche ; leur validation de bout en bout reste ouverte.

## Routes Partie 5

| Route | Comportement |
|---|---|
| `GET /forensics/search?q=...&page=1&limit=100` | Recherche masquée par défaut, preuve Merkle recalculée et garde vérifiée ; déchiffrement avec deux approbations |
| `POST /privacy/erase/{subject_id}` | Bearer du jury + deux approbations ; destruction via `storage`, puis preuve d'effacement dans l'audit |
| `GET /privacy/status/{subject_id}` | Réponse minimale `{"erased": true/false}` ; sujet actif et inconnu indiscernables ; requête auditée |
| `GET /audit/access?page=1&limit=100` | Rôle `investigator`, filtres `action`, `result`, `case_id` ; pagination et état réel de la chaîne |

La réponse de recherche réussie respecte `KIT/contracts/forensic-proof.schema.json`.
Le premier résultat apparaît à la racine, et `results` contient les documents de la
page, chacun conforme au même schéma. `page_size` est un alias de `limit`.
Une recherche vide reçoit `404`. Une preuve absente (`get_merkle_proof` renvoie `None`)
reçoit `503 proof_unavailable` ; une preuve invalide reçoit `409`. Aucun hash ni preuve
n'est inventé. La lecture des archives privilégie N2/N3, vérifie les octets contre
`custody`, puis déchiffre seulement avec la clé active du sujet. Après effacement, le
contenu renvoyé est `[ERASED]`, même avec les approbations.

## Nos choix techniques

Les contrôleurs réutilisent l'audit chaîné et les primitives cryptographiques du kit.
Les filtres SQL sont paramétrés, et les quatre routes n'accèdent jamais directement
à `subject_keys`. Une seule politique dans `app.state` conserve le budget d'export
entre les requêtes. Le cache éventuel de lecture d'archive est limité à la requête et
aux objets encore chiffrés ; aucune clé de données n'est mise en cache dans le service.

La recherche borne ses accès aux preuves à une seconde et chaque écriture d'audit à
350 ms ; une indisponibilité renvoie une erreur auditée au lieu d'un résultat incomplet.
La cible de deux secondes doit encore être mesurée sur OCI.

## Tests unitaires

Installer les dépendances applicatives pour le poste de développement et disposer de
`pytest`, `httpx` et `jsonschema`, puis lancer `python -m pytest api/tests -q`.
Sur le poste Windows de cherif : `.venv/Scripts/python.exe -m pytest api/tests -q`.
Résultat C2 : **114 passed**, avec les vraies routes FastAPI et les services SQL/MinIO
simulés. Le schéma officiel est validé par JSON Schema 2020-12. Aucun test sur la pile
OCI n'avait été lancé lors de cette première livraison. Après fusion d'A3 : **122 tests
unitaires passent**. Le redéploiement commun `6c6874a` a ensuite permis C3 : **61/61
contrôles réels** sur l'API, PostgreSQL et les trois MinIO, dont effacement et audit.
Rapports et méthode dans `PREUVES.md`, Partie 5.
Après intégration de `d4f5cd5` : **128 tests unitaires passent**. Le corpus officiel
de secrets, rejoué avec une enveloppe fraîche sur cette version déployée, réussit
**17/17 contrôles** ; compteur officiel à zéro sur les six relevés de l'essai.

## Limites connues

Les routes d'ingestion, de stockage, d'intégrité et de Partie 5 sont raccordées.
C3 a validé les accès, l'effacement et l'audit sur la vraie pile. Le second essai A4
sur `d4f5cd5` confirme **900/900 lots acceptés**, **4 089 événements/s** côté client
(cible 15 000), p99 client **5 307,50 ms** et p99 serveur **> 2,5 s** (cible ≤ 50 ms).
Les performances visées ne sont pas atteintes. Le premier essai à 1 551 événements/s
et ses refus/erreurs restent documentés.
Les résultats et leurs limites (préparation des lots, fraîcheur, erreurs de transport)
sont consignés dans `PREUVES.md` ; aucune validation finale de charge n'est déclarée.

Les trois défauts de stockage/audit signalés à daibbar ont été corrigés dans `a31f156`
et cette version est fusionnée ici. Les tests unitaires ne remplacent pas la validation
concurrente sur PostgreSQL et MinIO.

Notre ancien marqueur `[SECRET:token]` déclenchait la mesure officielle des secrets suspects,
sans contenir le secret d'origine : trois faux positifs constatés sur le lot C3,
sans aucun HKDEV brut restant. **Le détecteur officiel reste inchangé.** La décision
de Claude (`48637b0`) a été appliquée dans `d4f5cd5` : sortie `[REDACTED:<kind>]`.
Après redéploiement, le corpus 03 frais a été accepté ; l'expression officielle
ne trouve aucun suspect dans ses huit lignes. Compteur instantané et panneau G
(maximum sur 15 min) à zéro sur six relevés entre 18:57:09 et 18:57:34 UTC.
Les mesures du panneau rouge pendant A4 sont conservées dans `PREUVES.md`, sans les
masquer ni remettre les compteurs à zéro.

L'index de recherche dépend actuellement des événements Hot (rétention 24 h). Une
recherche historique après expiration nécessite encore un index d'archives adapté.
L'effacement et l'audit final utilisent deux transactions distinctes dans les fonctions
partagées : une panne après destruction renvoie `503`, sans prétendre que la preuve
finale a été enregistrée. Répéter l'opération est idempotent et permet de réenregistrer
sa preuve une fois l'audit disponible.

Le budget d'export actuel est en mémoire, par processus : le déploiement Uvicorn à un
seul processus fourni par le socle convient à cette première version. Il faut un budget
partagé avant de lancer plusieurs processus ou répliques ; un redémarrage réinitialise
les réservations. Plusieurs utilisateurs derrière une même IP partagent le quota.

## Outils d'assistance et licences

Assistants de programmation IA utilisés (déclaration exigée par le règlement) :

- **Claude Code (Anthropic)** — daibbar : coordination de l'équipe, Parties 3 et 4
  (`storage.py`, `integrity.py`, `audit.py`), leurs tests, scripts d'essai et preuves.
- **OpenAI Codex** — airkha : Partie 2 (`ingestion.py`), déploiement sur la VM et essais de charge ;
  cherif : Partie 5 (`forensics.py`, politique d'accès), leurs tests, documentation et relevés de preuves.

Tout le code produit avec ces assistants a été relu, testé et intégré par l'équipe, qui en reste
responsable ; chaque membre peut expliquer n'importe quelle partie.

La Partie 5 réutilise FastAPI, la bibliothèque standard et les fonctions cryptographiques
déjà fournies ; aucune dépendance d'exécution supplémentaire n'a été introduite.
Les tests utilisent `pytest`, `httpx` et `jsonschema` sur le poste de développement.
Licences : images Docker dans `KIT/offline-images/IMAGE_LICENSES.txt` ; dépendances Python
de l'API fournies par le socle dans `vendor/wheels/`.
