# MongoDB & stratégie de synchronisation

---

> **État actuel — architecture API centrale.** La proposition historique ci-dessous
> (connexion MongoDB directe depuis les postes) est obsolète. Le client CSCOM Time
> synchronise désormais toutes les données par l'API FastAPI (`cscom.api`) et
> n'utilise plus l'URI MongoDB. Configurez `CSCOM_MONGO_URI` uniquement sur le
> serveur API. La gestion des postes est protégée par la session d'un compte
> développeur sur un poste approuvé ; aucun secret administrateur global n'est
> remis aux clients.
> Publiez le service uniquement derrière HTTPS ; Uvicorn écoute sur `127.0.0.1`
> par défaut (`python -m cscom.api`). Les dépendances serveur se trouvent dans
> `requirements-api.txt`.
>
> L'activation attribue un jeton aléatoire par poste ; seul son condensat est
> conservé dans MongoDB. Les postes enregistrent localement hors ligne sans
> limite de durée. Une révocation est appliquée au prochain contact API ; le
> client suspend alors les opérations et demande une réactivation par code.
> Les codes émis par `tools/seed_mongo.py` sont eux aussi conservés sous forme
> de condensat.
>
> Chaque écriture synchronisée exige aussi une session utilisateur centrale,
> créée après vérification du mot de passe, liée au poste et expirant après
> 12 heures d'inactivité (renouvelée pendant l'activité).
> Le serveur relit le compte et son rôle courant à chaque écriture ; il ne déduit
> jamais un rôle du type de poste. Les pointages ordinaires requièrent
> `punch.execute`, tandis que les corrections manuelles ou de remplacement
> requièrent aussi `attendance.correct`. Les sessions ne stockent que le
> condensat du jeton et deviennent invalides si le mot de passe change, si le
> compte est désactivé, si elles expirent ou si elles sont explicitement
> révoquées. La révocation d'un poste invalide aussi ses sessions actives ;
> l'historique de gestion reste réservé aux routes développeur et n'est pas
> propagé dans les données de synchronisation.
>
> Sans session utilisateur valide, les écritures restent dans l'outbox locale :
> l'application conserve son fonctionnement hors ligne et peut continuer à tirer
> les données centrales sans envoyer de modifications. Chaque enregistrement
> portant un auteur synchronise avec une session liée à cet auteur, afin qu'un
> changement d'utilisateur n'élève pas ses droits.
>
> Les anciens paragraphes décrivent les choix et le schéma historique ; ne
> suivez pas leurs instructions de connexion directe à MongoDB pour un client.

## 1. Proposition historique — ne pas appliquer aux postes actuels

L'app se connecte **directement** à MongoDB Atlas depuis le poste client.
Cela implique que **l'URI de connexion (login + mot de passe) est présente dans
l'exécutable**. Un `.exe` PyInstaller se décompresse en quelques minutes : n'importe
qui ayant le fichier peut extraire l'URI et **lire/écrire toute la base**, y compris
les données du personnel.

Trois options :

| Option | Sécurité | Effort | Coût |
|---|---|---|---|
| **A. Mongo direct + utilisateur restreint** | Faible-moyenne | Faible | Atlas M0 gratuit |
| **B. Mongo direct + activation par poste + chiffrement applicatif des champs sensibles** | Moyenne | Moyen | Atlas M0 gratuit |
| **C. API HTTPS intermédiaire (FastAPI) + JWT par poste** | Bonne | +3-4 jours | VPS ~5 €/mois |

**Décision historique : B.** Elle a depuis été remplacée par l'API centrale
(option C) décrite dans l'encadré d'état actuel ci-dessus. Les instructions et
recommandations de cette section sont conservées uniquement pour comprendre
les décisions et les installations antérieures.

En option B :
- utilisateur Atlas avec rôle custom : `find` + `insert` + `update` sur les collections
  métier uniquement, **aucun `drop`, aucun `remove`**, pas d'accès à `admin` ;
- URI stockée chiffrée (DPAPI) dans `config.json`, jamais en dur dans le code ;
- chaque poste doit être **activé** (document `devices` avec `status: "APPROVED"`) —
  un poste inconnu est refusé côté application ;
- les champs biométriques et les données personnelles sensibles (NINA, téléphone,
  adresse) sont **chiffrés côté client** avant l'envoi → illisibles même avec l'URI ;
- IP Access List Atlas restreinte si le CSCOM a une IP fixe (probablement pas).

---

## 2. Collections MongoDB

Base : `cscom_socoura`. Convention : `_id` = le `uuid` SQLite (chaîne), pas d'ObjectId
→ un enregistrement a **le même identifiant partout**, ce qui rend les doublons
structurellement impossibles.

### 2.1 Champs communs à tous les documents

```jsonc
{
  "_id": "3f2a…",              // = uuid SQLite (UUIDv4)
  "rev": 7,                    // révision logique, incrémentée à chaque écriture
  "hlc": "1756032000000:0042:dev-kiosk-01",   // horloge logique hybride (tri total)
  "updatedAt": "2026-08-24T09:12:03.412Z",    // horloge du client (indicatif)
  "serverUpdatedAt": "2026-08-24T09:12:04.887Z", // posée par le SERVEUR -> curseur de pull
  "originDevice": "dev-kiosk-01",
  "updatedBy": "user-uuid",
  "deletedAt": null,           // tombstone
  "schemaVersion": 1
}
```

`serverUpdatedAt` est posé par le serveur. Le curseur courant est composite
(`serverUpdatedAt`, `_id`) et trié de façon stable, pour ne pas sauter deux documents
partageant le même horodatage. Les anciens curseurs date seule sont relus de façon
inclusive lors de la transition.

### 2.2 Liste des collections

| Collection | Source SQLite | Nature | Conflits ? |
|---|---|---|---|
| `devices` | devices | mutable | LWW |
| `users` | users | mutable sensible | **arbitrage manuel** |
| `role_permissions` | role_permissions | mutable | LWW (DEV only) |
| `services` | services | mutable | LWW |
| `positions` | positions | mutable | LWW |
| `employees` | employees | mutable | **fusion champ par champ** |
| `employee_badges` | employee_badges | quasi-immuable | LWW sur `is_active` |
| `face_encodings` | face_encodings | immuable (+ désactivation) | aucun |
| `work_schedules` / `work_schedule_days` | idem | mutable | LWW |
| `employee_schedules` | employee_schedules | append-only | aucun |
| `holidays` | holidays | mutable | LWW |
| `attendance_events` | attendance_events | **append-only** | **aucun** |
| `incidents` | incidents | mutable | LWW |
| `leave_types` | leave_types | mutable | LWW |
| `leave_requests` | leave_requests | mutable sensible | **arbitrage manuel** |
| `leave_ledger` | leave_ledger | **append-only** | **aucun** |
| `absences` | absences | mutable | LWW |
| `shift_types` | shift_types | mutable | LWW |
| `shift_assignments` | shift_assignments | mutable | **arbitrage si publié** |
| `shift_swap_requests` | shift_swap_requests | mutable | LWW |
| `alerts` | alerts | mutable | LWW |
| `attachments` | attachments (métadonnées) | immuable | aucun |
| `audit_logs` | audit_logs | **append-only** | **aucun** |
| `app_settings` | app_settings (is_synced=1) | mutable | LWW (DEV only) |
| `org_config` | — | singleton | manuel |
| `sync_conflicts_log` | — | append-only | — |

**Non synchronisées** (purement locales) : `attendance_days` (recalculable),
`user_sessions`, `sync_outbox`, `sync_state`, `sync_inbox`, `sync_conflicts`,
`discord_outbox`, `schema_migrations`.

### 2.3 Documents particuliers

**`org_config`** — document unique `_id: "cscom-socoura"`, créé à la main lors du
déploiement initial :

```jsonc
{
  "_id": "cscom-socoura",
  "centerName": "Centre de Santé Communautaire de Socoura",
  "district": "Mopti",
  "schemaVersion": 1,
  "minAppVersion": "1.0.0",        // refuse les postes trop anciens
  "timezone": "Africa/Bamako",
  "bootstrapCompleted": true,
  "encryptionKeyId": "org:v1",
  "discordWebhooks": { "default": "<chiffré>", "security": "<chiffré>" },
  "createdAt": "…"
}
```

**`devices`** — sert aussi de contrôle d'accès :

```jsonc
{
  "_id": "dev-kiosk-01",
  "name": "Poste de pointage — entrée principale",
  "deviceType": "KIOSK",
  "status": "APPROVED",      // PENDING | APPROVED | REVOKED
  "activationCode": "…",     // à usage unique, saisi au 1er lancement
  "hostname": "PC-ACCUEIL",
  "appVersion": "1.0.0",
  "lastSeenAt": "…", "lastSyncAt": "…"
}
```

Un poste dont `status !== "APPROVED"` est **bloqué au démarrage**, avec un message
clair. C'est le seul garde-fou efficace si l'URI Mongo fuite.

### 2.4 Index MongoDB à créer

```js
// pull incrémental — indispensable sur CHAQUE collection synchronisée
db.<col>.createIndex({ serverUpdatedAt: 1 })

// requêtes métier
db.attendance_events.createIndex({ employeeUuid: 1, workDate: -1 })
db.attendance_events.createIndex({ workDate: -1 })
db.leave_requests.createIndex({ employeeUuid: 1, startDate: -1 })
db.leave_requests.createIndex({ status: 1, startDate: -1 })
db.leave_ledger.createIndex({ employeeUuid: 1, periodYear: 1 })
db.shift_assignments.createIndex({ shiftDate: 1, serviceUuid: 1 })
db.employees.createIndex({ matricule: 1 }, { unique: true })
db.employee_badges.createIndex({ badgeCode: 1 }, { unique: true })
db.users.createIndex({ username: 1 }, { unique: true })
db.audit_logs.createIndex({ occurredAt: -1 })
db.audit_logs.createIndex({ category: 1, severity: 1, occurredAt: -1 })
```

Volumétrie estimée à 50 employés : ~4 pointages/jour × 50 × 250 jours ≈ **50 000
documents/an** dans `attendance_events`, ~80 000 dans `audit_logs`. Atlas M0 (512 Mo)
tient environ **5 à 7 ans**. Prévoir néanmoins un archivage annuel.

---

## 3. Stratégie de résolution des conflits

### Principe directeur

> Le meilleur conflit est celui qui ne peut pas exister.

Le schéma a été conçu pour **éliminer structurellement** la majorité des conflits :

1. **Pointages = append-only.** Une correction n'écrase jamais l'événement d'origine :
   elle insère un nouvel événement avec `supersedes_uuid`. Deux postes peuvent écrire
   en même temps sans jamais se contredire.
2. **Soldes de congés = ledger append-only.** Le solde n'est pas un nombre stocké mais
   la somme d'un journal. C'est le point où un « last write wins » naïf ferait perdre
   des jours de congé à un employé — ici c'est impossible.
3. **Agrégats = recalculés localement** (`attendance_days`), jamais synchronisés.
4. **Suppressions = tombstones.** Un `deletedAt` non nul, jamais de suppression
   physique (sauf purge explicite par le compte DEV).

Il ne reste donc que les **entités réellement mutables** : fiches employés, congés,
plannings, comptes, paramètres.

### 3.1 Ordonnancement : horloge logique hybride (HLC)

Format : `<millis>:<compteur>:<deviceId>`, ex. `1756032000000:0042:dev-kiosk-01`.

- comparaison lexicographique = ordre total déterministe ;
- si deux postes ont la même milliseconde, le compteur puis le `deviceId` départagent ;
- l'horloge locale ne peut **jamais reculer** (on garde le max vu) → une machine dont la
  date est fausse ne peut pas « écraser le futur ».

C'est le point qui fait la différence avec un simple `updatedAt` : sur des PC hors
ligne pendant des jours, les horloges dérivent, et un LWW basé sur l'heure système
produit des pertes de données silencieuses.

### 3.2 Trois niveaux de résolution

**Niveau 1 — INSERT-ONLY (aucun conflit possible)**
`attendance_events`, `leave_ledger`, `audit_logs`, `face_encodings`, `attachments`,
`employee_schedules`.
→ `insertOne` avec `_id` = uuid ; si `DuplicateKeyError` : le document existe déjà,
on marque simplement l'entrée outbox comme `SENT`. Idempotent par construction.

**Niveau 2 — LWW FUSIONNÉ PAR CHAMP (automatique)**
`employees`, `services`, `positions`, `work_schedules`, `holidays`, `alerts`,
`incidents`, `absences`, `shift_types`, `devices`.

On ne compare pas des documents entiers mais des champs. Chaque document porte une
carte de HLC par champ modifié :

```jsonc
{
  "_id": "emp-014",
  "phone": "+223 76 12 34 56",
  "serviceUuid": "svc-mat",
  "_fieldHlc": {
    "phone":       "1756032000000:0001:dev-admin-01",
    "serviceUuid": "1756118400000:0003:dev-admin-02"
  }
}
```

Si le poste RH change le téléphone pendant que la Direction change le service, les
**deux modifications sont conservées**. Un LWW classique en aurait perdu une.
En cas de conflit sur le *même* champ, le HLC le plus élevé gagne, et le perdant est
journalisé dans `sync_conflicts_log` (visible dans l'app, non bloquant).

**Niveau 3 — ARBITRAGE MANUEL (file de résolution)**
Déclenché uniquement quand une divergence a une conséquence métier ou juridique :

| Cas | Déclencheur |
|---|---|
| `leave_requests` | deux décisions opposées (APPROVED ici / REJECTED là-bas) |
| `leave_requests` | dates modifiées des deux côtés alors que `status = APPROVED` |
| `users` | changement de rôle ou de mot de passe concurrent |
| `users` | désactivation d'un côté, modification de l'autre |
| `shift_assignments` | modification d'un planning déjà `published_at` |
| `employees` | `status` divergent (`LEFT` vs `ACTIVE`) |
| `app_settings` | catégorie `sync` ou `security` |

Comportement : la version **distante est appliquée localement** (pour que tous les
postes convergent vers le même état visible), la version locale est conservée intacte
dans `sync_conflicts`, et l'indicateur passe à `⚠ n conflits à résoudre`.
Un ADMIN ouvre l'écran de résolution : vue côte à côte, « Garder la version locale /
Garder la version distante / Fusionner », **justification obligatoire**, puis
journalisation dans `audit_logs` (catégorie `SYNC`, sévérité `WARNING`) + notification
Discord orange.

### 3.3 Cycle de synchronisation

```
Toutes les 60 s (ou sur retour réseau, ou sur action manuelle) :

 1. CONNECTIVITÉ   résolution DNS + ping Atlas (timeout 3 s, thread séparé,
                   ne bloque JAMAIS l'interface)
 2. HANDSHAKE      lecture org_config -> vérif schemaVersion + minAppVersion
                   mise à jour devices.lastSeenAt
 3. PULL           pour chaque collection, par ordre de dépendance :
                   tri stable (serverUpdatedAt, _id), lots de 400
                   -> persistance transactionnelle du document dans sync_inbox
                   -> avancement du curseur après staging durable du lot
                   -> application idempotente ; références manquantes = DEFERRED
                   -> rejeu des différés après l'arrivée de leurs parents
 4. PUSH           lecture de sync_outbox par lots de 200
                   -> bulkWrite ordonné, upsert conditionnel :
                      updateOne({_id, hlc: {$lt: nouveauHlc}}, {...}, {upsert:true})
                   -> matchedCount = 0 && upsertedCount = 0  => conflit détecté
 5. RECALCUL       attendance_days recalculé pour les journées touchées
 6. NETTOYAGE      outbox SENT purgée > 7 jours
 7. SIGNAL UI      SyncManager émet syncStateChanged -> le badge se met à jour
```

Ordre de pull des collections distantes :
`devices → services → positions → work_schedules → work_schedule_days →
leave_types → shift_types → employees → users → employee_badges →
face_encodings → employee_schedules → holidays → leave_requests → leave_ledger →
absences → shift_assignments → shift_swap_requests → attendance_events →
incidents → alerts → attachments → audit_logs`

`sync_inbox` conserve le document source, son horodatage/HLC, le nombre de tentatives
et son état (`PENDING`, `DEFERRED`, `APPLIED`, `CONFLICT` ou `REJECTED`). Un rejet
permanent est conservé et audité ; une clé étrangère absente reste différée. Les
références optionnelles manquantes sont temporairement laissées à `NULL` puis
restaurées quand leur parent arrive, y compris les références cycliques de responsable.
Une récupération ciblée relit une seule source via `GET /v1/sync/{table}/{uuid}` avec
le jeton de poste existant ; elle n'est jamais déclenchée automatiquement. Déployer
l'API qui comprend le curseur composite avant de mettre à jour les clients.

### 3.4 Cas limites traités explicitement

| Situation | Traitement |
|---|---|
| Hors ligne 15 jours puis retour | l'outbox rejoue dans l'ordre `id` croissant ; le pull rattrape par curseur. Aucune perte, aucun doublon (`_id` déterministe) |
| Deux postes créent le même employé | matricule unique → détecté au pull, conflit de niveau 3 avec proposition de fusion |
| Horloge du kiosque fausse de 3 jours | HLC monotone + `serverUpdatedAt` serveur → aucun impact sur l'ordre |
| Coupure réseau en plein push | `bulkWrite` ordonné + idempotence : le rejeu ne duplique rien |
| Poste volé / perdu | `devices.status = "REVOKED"` → blocage au prochain démarrage |
| Base locale corrompue | restauration depuis `backups/` puis re-pull complet (curseurs remis à zéro) |
| Nouveau poste installé | bootstrap complet : pull intégral, pas d'outbox |
| Document distant rejeté | charge utile conservée dans `sync_inbox` ; reprise explicite par collection et UUID après correction de la cause |
| Parent distant absent | document `DEFERRED`, sans perte ni saut ; nouvelle tentative après import du parent |
| Plusieurs documents au même horodatage | ordre secondaire `_id` et curseur composite, sans trou entre lots |
| Conflit non résolu depuis 7 jours | alerte `CRITICAL` + Discord rouge quotidien |

### 3.5 Reprise contrôlée d'un rejet historique

Les rejets consignés avant l'introduction de `sync_inbox` ne contiennent pas le
document source complet. Après sauvegarde et essai sur une copie isolée :

1. Relever dans `audit_logs` la collection et l'UUID exacts de chaque
   `sync.document_rejected`, sans déplacer ni réinitialiser de curseur.
2. Corriger la cause (parent absent, schéma/valeur invalide ou collision) sur la
   source autorisée, ou faire résoudre la collision par un responsable.
3. Vérifier que les parents ont été reçus. Si le curseur d'une collection parente
   est déjà passé, appeler explicitement
   `SyncEngine.replay_dependency(conn, parent_collection, parent_uuid)` pour
   importer uniquement cette source, puis appeler
   `SyncEngine.replay_rejected(conn, collection, uuid)` pour chaque rejet confirmé.
   Ces opérations lisent un seul document par l'API authentifiée du poste et
   l'enregistrent/rejouent dans l'inbox ; elles ne poussent rien vers MongoDB.
4. Examiner le rapport et l'état inbox. `APPLIED` termine le rejeu,
   `DEFERRED` attend un parent, `CONFLICT` demande un arbitrage, et `REJECTED`
   conserve la cause pour analyse. Ne pas supprimer ces entrées manuellement.

La charge utile des rejets/différés reste dans la base locale jusqu'à résolution ;
les charges des documents appliqués ou enregistrés en conflit sont effacées de
l'inbox après application (les données de conflit restent dans `sync_conflicts`).
Cette charge locale doit donc rester couverte par les mêmes contrôles d'accès et
sauvegardes que la base du poste.

---

## 4. Premier lancement (bootstrap obligatoirement en ligne)

```
Lancement 1
   │
   ├─ config.json absent ?  ──> écran d'activation
   │
   ├─ Test connexion internet
   │     └─ ÉCHEC -> écran bloquant :
   │        « Première installation : une connexion internet est nécessaire pour
   │          activer ce poste. Connectez l'ordinateur à internet puis relancez
   │          l'application. »   [Réessayer]  [Quitter]
   │
   ├─ Saisie du CODE D'ACTIVATION (fourni par le développeur)
   │
   ├─ Connexion Atlas -> devices.findOne({activationCode})
   │     ├─ introuvable / déjà utilisé -> « Code d'activation invalide »
   │     └─ OK -> status = APPROVED, activatedAt, hostname enregistré
   │
   ├─ Pull intégral : org_config, users, employees, référentiels, 90 derniers jours
   │                  de pointages, congés de l'année en cours
   │
   ├─ Création de la clé de chiffrement locale (DPAPI) + déchiffrement des encodages
   │  faciaux avec la clé d'organisation
   │
   ├─ Choix du MODE du poste : [Kiosque de pointage] ou [Poste d'administration]
   │
   └─ Première connexion : mot de passe temporaire -> changement forcé
```

Les **3 comptes de base** sont créés côté Mongo lors du déploiement initial (script
`seed_mongo.py` lancé une seule fois par le développeur), pas par l'application :

| Compte | Rôle | Portée |
|---|---|---|
| `pointage` | POINTAGE | écran de pointage + signalement d'incident, rien d'autre |
| `administration` | ADMIN | employés, congés, corrections justifiées, rapports |
| `dev` | DEV | tout + comptes + config sync/Discord + suppression + logs techniques |

Tous avec `must_change_password = 1`.

---

## 5. Matrice de permissions (proposition)

| Permission | POINTAGE | ADMIN | DEV |
|---|:---:|:---:|:---:|
| `punch.execute` | ✅ | ✅ | ✅ |
| `incident.report` | ✅ | ✅ | ✅ |
| `dashboard.view` | ❌ | ✅ | ✅ |
| `employee.view` / `create` / `update` | ❌ | ✅ | ✅ |
| `employee.deactivate` | ❌ | ✅ | ✅ |
| `employee.delete` (définitif) | ❌ | ❌ | ✅ |
| `badge.issue` / `revoke` / `print` | ❌ | ✅ | ✅ |
| `face.enroll` | ❌ | ✅ | ✅ |
| `attendance.view` | ❌ | ✅ | ✅ |
| `attendance.correct` (justification obligatoire) | ❌ | ✅ | ✅ |
| `attendance.delete` | ❌ | ❌ | ✅ |
| `leave.request` / `approve` / `reject` | ❌ | ✅ | ✅ |
| `leave.adjust_balance` | ❌ | ✅ | ✅ |
| `shift.plan` / `publish` | ❌ | ✅ | ✅ |
| `report.view` / `export_pdf` | ❌ | ✅ | ✅ |
| `alert.acknowledge` | ❌ | ✅ | ✅ |
| `incident.resolve` | ❌ | ✅ | ✅ |
| `sync.view_status` | ✅ (lecture) | ✅ | ✅ |
| `sync.resolve_conflict` | ❌ | ✅ | ✅ |
| `sync.configure` | ❌ | ❌ | ✅ |
| `user.create` / `update` / `delete` | ❌ | ❌ | ✅ |
| `settings.critical` (webhook, seuils, clés) | ❌ | ❌ | ✅ |
| `audit.view` (métier, français) | ❌ | ✅ | ✅ |
| `audit.view_technical` (traces, stack) | ❌ | ❌ | ✅ |
| `data.purge` | ❌ | ❌ | ✅ |

Une seule question à trancher ici : **l'ADMIN peut-il ajuster manuellement un solde de
congés ?** (Q-P1). Je propose oui, avec justification obligatoire et notification
Discord orange — sinon la moindre erreur de saisie exige de déranger le développeur.

---

## 6. Journalisation Discord

4 salons possibles (ou 1 seul, configurable) :

| Catégorie | Couleur embed | Contenu | Débit estimé |
|---|---|---|---|
| Pointages | 🟢 `0x22C55E` arrivée / 🔵 `0x3B82F6` départ | nom, heure, retard éventuel | ~200/jour |
| Modifications | 🟠 `0xF59E0B` | qui, quoi, avant → après, justification | ~10/jour |
| Sécurité / erreurs | 🔴 `0xEF4444` | échec facial, badge inconnu, tentative de fraude, erreur système | rare |
| Connexions | ⚪ `0x6B7280` | connexion/déconnexion admin, poste, heure | ~10/jour |

⚠️ **200 embeds/jour dans un salon Discord, c'est illisible et ça atteint les limites
de rate-limit (5 req/s, 30 msg/min par webhook).** Je propose par défaut :
- **pointages agrégés** : un seul embed récapitulatif toutes les 30 min
  (« 12 arrivées, 2 retards — détail »), + embed unitaire immédiat uniquement en cas
  d'anomalie ;
- **temps réel unitaire** pour les catégories Modifications, Sécurité, Connexions.

Comportement hors ligne : `discord_outbox` accumule, rejeu au retour du réseau avec
mention « (différé) » et l'horodatage réel de l'événement. Les envois passent par un
thread dédié avec un `QTimer` — **le webhook ne peut jamais figer l'interface**, même
si Discord est injoignable ou lent. Après 10 échecs, statut `ABANDONED` + alerte locale.
