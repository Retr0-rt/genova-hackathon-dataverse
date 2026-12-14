# Équipe genova — Chronique de confiance

> Ce dossier a été créé à partir du socle de l'organisation. Remplacez chaque « TODO » avant la remise :
> `preflight-submission.py --stage final` refuse un dossier qui en contient encore.

> **Pour les agents (Claude, Codex) et les humains** : voir [`AGENTS.md`](AGENTS.md) — qui fait
> quoi, l'état d'avancement par partie, les conventions de branche. À lire avant toute modification,
> à tenir à jour après.

## Démarrer, arrêter, repartir de zéro

```bash
docker compose build --pull=false
docker compose up -d --pull never      # API : http://localhost:19443  ·  Grafana : http://localhost:19300 (Synthèse du jury)
docker compose down                    # arrêter (les données restent)
docker compose down -v                 # tout effacer
```

TODO : autres commandes nécessaires (aucune intervention manuelle ne doit être requise au démarrage).

## Notre architecture

TODO : 5 à 10 lignes. Ce qui se passe entre la réception d'un lot et son archivage ; les services ajoutés ; les tâches de fond.

## Nos choix de vie privée

La politique d'accès est implémentée dans `api/app/access.py`. Elle est testable sans
la base ni les archives ; son raccordement aux routes et au module d'audit partagé
reste à réaliser. Aucun résultat de recherche ne doit être rendu avant audit durable.

- Recherche : rôle `investigator`, dossier non vide et justification de 20 à 300
  caractères (après retrait des espaces extérieurs). Sans approbations, le plan d'accès
  impose un résultat masqué. Une approbation isolée ou incorrecte est refusée ; les deux
  secrets configurés sont nécessaires pour autoriser un futur déchiffrement.
- Effacement : jeton Bearer du jury et les deux approbations sont nécessaires. La
  politique n'effectue pas elle-même la destruction de clé : elle sera raccordée à
  `storage.destroy_subject_key`. Un secret de configuration absent ne peut jamais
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
Le code de daibbar (`ee58e7b`) est intégré sur cette branche pour préparer le raccordement ;
ses interfaces sont décrites dans `AGENTS.md` et sa validation de bout en bout reste ouverte.

## Nos choix techniques

TODO : 2 ou 3 choix argumentés (avec une mesure si possible) et les alternatives écartées.

## Limites connues

Les routes d'ingestion, d'intégrité et de Partie 5 répondent encore `501`.
`/storage/status` est raccordé au module de daibbar. La politique de la Partie 5 n'est pas encore
raccordée aux contrôleurs HTTP : il reste à intégrer l'audit partagé de daibbar, la
recherche réelle, les preuves et la destruction de clé. Aucun test de bout en bout sur
OCI ni test de charge n'est déclaré réussi par cette contribution.

La revue du stockage importé a relevé des écritures MinIO précédant la détection finale
du rejeu, un appel `executemany` à déplacer sur un curseur async, et des risques sur les
têtes de chaîne concurrentes. Ces points sont signalés à daibbar dans `AGENTS.md` ;
le résultat des tests unitaires ne constitue pas une validation de ces transactions.

Le budget d'export actuel est en mémoire, par processus : le déploiement Uvicorn à un
seul processus fourni par le socle convient à cette première version. Il faut un budget
partagé avant de lancer plusieurs processus ou répliques ; un redémarrage réinitialise
les réservations. Plusieurs utilisateurs derrière une même IP partagent le quota.

## Outils d'assistance et licences

OpenAI Codex est utilisé pour la politique d'accès, ses tests, la documentation et les
contrôles de cohérence. Claude participe à la coordination et aux contributions de
daibbar (voir l'historique Git). L'équipe reste responsable du code généré.

La politique d'accès ajoute uniquement du code utilisant la bibliothèque standard
Python et `hklib` fourni par l'organisation ; aucune dépendance supplémentaire n'a été
introduite. Les licences des autres composants restent à inventorier pour le rendu final.
