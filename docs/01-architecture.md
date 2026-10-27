# CSCOM Socoura — Architecture technique (proposition v1)

> Document à valider **avant** toute écriture de code applicatif.

---

## 1. Stack retenue (avec réserves)

| Besoin | Choix proposé | Remarque |
|---|---|---|
| Langage | **Python 3.11.x** (pas 3.14) | voir §1.1 — bloquant |
| UI | PyQt6 + QSS custom (thème maison) | pas de qt-material : trop générique, on veut une identité CSCOM |
| DB locale | SQLite (WAL) via **SQLAlchemy 2.0 Core** | ORM léger, requêtes explicites pour la sync |
| Migrations | **Alembic** | versionnées, réversibles |
| QR | OpenCV `QRCodeDetector` **en primaire**, pyzbar en fallback | évite la dépendance native zbar sur poste client |
| Visage | Couche d'abstraction `FaceEngine` : `InsightFace/ONNXRuntime` (défaut) ou `face_recognition/dlib` | voir §1.2 |
| PDF | **ReportLab** (Platypus) | 100 % offline, pas de moteur HTML/GTK à embarquer (WeasyPrint = enfer sous PyInstaller) |
| Graphiques | **Matplotlib** (backend QtAgg) | export PNG réutilisable dans les PDF |
| Crypto | `argon2-cffi` (mots de passe) + `cryptography` AES-256-GCM (biométrie) | |
| Sync | `pymongo` + worker thread | |
| Packaging | PyInstaller (`--onedir`) + **Inno Setup** | voir §1.3 |

### 1.1 Version de Python — point bloquant

`dlib` et `pyzbar` n'ont pas de wheels précompilées pour CPython 3.14. Sur une machine
sans Visual Studio Build Tools, `pip install` échouera. **Recommandation : installer
Python 3.11.9 (64 bits) dédié au projet**, dans un venv local. C'est aussi la version
la mieux supportée par PyInstaller + PyQt6 aujourd'hui.

### 1.2 Reconnaissance faciale — réserve technique

`face_recognition` (dlib) est demandé, mais :
- installation fragile sous Windows (compilation CMake si pas de wheel),
- CPU seulement, ~200-400 ms par visage,
- poids PyInstaller +100 Mo (modèles `.dat`).

**Proposition** : une interface `FaceEngine` (`enroll()`, `encode()`, `compare()`) avec
deux implémentations interchangeables. On développe et on package avec
**InsightFace `buffalo_s` en ONNX** (plus précis, plus léger, plus rapide, installation
sans compilateur), et `dlib` reste disponible via config si tu y tiens.
→ **Décision à trancher (Q-T1).**

### 1.3 Packaging & lancement au démarrage

PyInstaller produit un `.exe`, pas un installeur. Pour « installable facilement » +
« se lance à chaque démarrage » :
1. PyInstaller `--onedir` (démarrage 3-5× plus rapide que `--onefile`),
2. **Inno Setup** → `CSCOM-Socoura-Setup-1.0.0.exe` (raccourcis, désinstallation, mise à jour),
3. Autostart : raccourci dans `shell:startup` (poste de pointage) — *pas* la clé de registre
   `Run` (souvent bloquée par les antivirus). Option cochable dans l'installeur.

Le poste de pointage démarre directement en **mode kiosque plein écran**, sans accès au
reste de l'app.

---

## 2. Arborescence du projet

```
cscom-socoura/
│
├── pyproject.toml                  # deps + config outils (ruff, pytest)
├── requirements.txt                # gelé pour le build
├── README.md
├── CHANGELOG.md
│
├── build/
│   ├── cscom.spec                  # PyInstaller
│   ├── installer.iss               # Inno Setup
│   ├── version_info.txt            # métadonnées .exe
│   └── build.ps1                   # script de build one-shot
│
├── docs/
│   ├── 01-architecture.md
│   ├── 02-schema-sqlite.sql
│   ├── 03-mongodb-sync.md
│   ├── 04-questions-metier.md
│   └── manuel-utilisateur.md       # (livré en fin de projet)
│
├── assets/
│   ├── icons/                      # SVG monochromes (Lucide-like)
│   ├── images/logo_cscom.png
│   ├── fonts/Inter-*.ttf           # embarquées, pas de dépendance système
│   ├── styles/
│   │   ├── theme_light.qss
│   │   ├── theme_dark.qss
│   │   └── variables.json          # palette, rayons, espacements
│   └── models/                     # modèles ONNX / dat (téléchargés au build)
│
├── migrations/                     # Alembic
│   ├── env.py
│   └── versions/
│       └── 0001_initial_schema.py
│
├── tests/
│   ├── conftest.py
│   ├── unit/                       # règles métier (retards, soldes, chevauchements)
│   ├── integration/                # repositories + migrations
│   └── sync/                       # scénarios de conflits (mongomock)
│
└── src/cscom/
    │
    ├── __main__.py                 # point d'entrée
    ├── app.py                      # QApplication, bootstrap, splash
    ├── constants.py
    │
    ├── config/
    │   ├── settings.py             # config machine (device_id, chemins, mode kiosque)
    │   ├── secrets.py              # coffre AES local (URI Mongo, webhook Discord)
    │   └── paths.py                # %PROGRAMDATA%\CSCOM\ vs %LOCALAPPDATA%
    │
    ├── core/                       # ← AUCUNE dépendance PyQt ici
    │   ├── models/                 # dataclasses métier (Employee, Punch, LeaveRequest…)
    │   ├── enums.py                # Role, LeaveStatus, PunchType, AnomalyCode…
    │   ├── rules/
    │   │   ├── attendance_rules.py # retard, départ anticipé, heures travaillées
    │   │   ├── leave_rules.py      # décompte, chevauchements, soldes
    │   │   ├── shift_rules.py      # gardes, repos de sécurité, chevauchement minuit
    │   │   └── alert_rules.py      # seuils de retards répétés
    │   ├── security/
    │   │   ├── passwords.py        # argon2id
    │   │   ├── crypto.py           # AES-GCM pour encodages faciaux
    │   │   ├── badge_token.py      # génération/vérif payload QR signé HMAC
    │   │   └── permissions.py      # matrice rôle → permissions
    │   └── clock.py                # horloge UTC + HLC (anti-dérive)
    │
    ├── data/
    │   ├── database.py             # connexion SQLite, PRAGMA, WAL, backup
    │   ├── migrator.py             # exécution Alembic au démarrage
    │   ├── seed.py                 # données initiales (services, types de congés…)
    │   ├── repositories/
    │   │   ├── base_repo.py        # CRUD + alimentation auto de sync_outbox
    │   │   ├── employee_repo.py
    │   │   ├── attendance_repo.py
    │   │   ├── leave_repo.py
    │   │   ├── shift_repo.py
    │   │   ├── user_repo.py
    │   │   └── audit_repo.py
    │   └── unit_of_work.py         # transactions atomiques
    │
    ├── services/                   # orchestration métier (appelée par l'UI)
    │   ├── auth_service.py
    │   ├── punch_service.py        # QR → visage → décision → écriture
    │   ├── employee_service.py
    │   ├── leave_service.py
    │   ├── shift_service.py
    │   ├── attendance_service.py   # recalcul des journées, corrections
    │   ├── report_service.py
    │   ├── stats_service.py
    │   └── incident_service.py
    │
    ├── biometrics/
    │   ├── camera.py               # QThread capture, détection débranchement
    │   ├── qr_scanner.py
    │   ├── face_engine.py          # interface abstraite
    │   ├── face_insight.py         # implémentation ONNX
    │   ├── face_dlib.py            # implémentation face_recognition
    │   └── liveness.py             # anti-photo basique (clignement/mouvement)
    │
    ├── sync/
    │   ├── mongo_client.py
    │   ├── connectivity.py         # détection réseau (ping DNS, pas de blocage UI)
    │   ├── outbox_worker.py        # push
    │   ├── puller.py               # pull incrémental par curseur
    │   ├── conflict_resolver.py
    │   ├── bootstrap.py            # 1er lancement : activation + comptes
    │   └── sync_manager.py         # QThread + signaux d'état vers l'UI
    │
    ├── logging_/
    │   ├── audit_logger.py         # écriture table audit_logs
    │   ├── discord_notifier.py     # embeds + file d'attente
    │   └── tech_logger.py          # fichiers rotatifs (loguru)
    │
    ├── reports/
    │   ├── pdf/
    │   │   ├── base_document.py    # en-tête/pied CSCOM, styles, pagination
    │   │   ├── attendance_sheet.py
    │   │   ├── period_summary.py
    │   │   ├── employee_file.py
    │   │   ├── center_activity.py
    │   │   └── badge_sheet.py      # planche de badges QR imprimables
    │   ├── charts/
    │   │   └── chart_factory.py    # Matplotlib → QPixmap + PNG
    │   └── exports/                # CSV/Excel
    │
    └── ui/
        ├── main_window.py
        ├── router.py               # navigation + garde de permissions
        ├── theme.py                # chargement QSS + variables
        ├── widgets/                # composants réutilisables
        │   ├── kpi_card.py
        │   ├── data_table.py       # tri, filtre, pagination, export
        │   ├── sync_badge.py       # ● Synchronisé / ⏳ En attente (n) / ⚠ Hors ligne
        │   ├── toast.py
        │   ├── date_range_picker.py
        │   ├── avatar.py
        │   └── empty_state.py
        ├── dialogs/
        │   ├── confirm_dialog.py
        │   ├── justification_dialog.py   # obligatoire pour toute correction
        │   └── error_dialog.py           # message humain + code technique repliable
        └── views/
            ├── login_view.py
            ├── bootstrap_view.py         # 1er lancement / activation
            ├── kiosk/
            │   ├── punch_view.py         # plein écran, gros feedback visuel
            │   └── incident_view.py
            ├── dashboard/
            ├── employees/
            ├── attendance/
            ├── leaves/
            ├── shifts/
            ├── reports/
            ├── alerts/
            └── admin/                    # (dev only) comptes, sync, logs, webhook
```

### Règle d'architecture

```
ui  →  services  →  repositories  →  database
        ↓
      core/rules   (pur, testable, zéro I/O)
```

`core/` n'importe **jamais** PyQt ni sqlite3 → toute la logique métier (retards,
soldes, chevauchements) est testable sans UI ni base. C'est ce qui rend le projet
maintenable sur 3 ans.

---

## 3. Emplacement des données sur le poste

| Chemin | Contenu |
|---|---|
| `C:\Program Files\CSCOM Socoura\` | binaires (lecture seule) |
| `C:\ProgramData\CSCOM\db\cscom.db` | base SQLite (partagée entre sessions Windows) |
| `C:\ProgramData\CSCOM\vault\` | encodages faciaux chiffrés + photos chiffrées |
| `C:\ProgramData\CSCOM\backups\` | sauvegardes auto (rotation 30 jours) |
| `C:\ProgramData\CSCOM\logs\` | logs techniques rotatifs |
| `C:\ProgramData\CSCOM\config.json` | device_id, mode (kiosque/admin), secrets chiffrés |

Sauvegarde automatique : copie `VACUUM INTO` quotidienne à la fermeture + avant chaque
migration Alembic.

---

## 4. Sécurité des données biométriques

1. **Aucune photo brute sur disque en clair.** La photo de référence est chiffrée
   (AES-256-GCM) dans `vault/`, l'encodage facial (vecteur 128/512 floats) est chiffré
   en BLOB dans la base.
2. Clé de chiffrement dérivée (Argon2id) d'un secret d'application + `device_id`,
   stockée via **DPAPI Windows** (`CryptProtectData`) → illisible sur une autre machine.
3. Les encodages **ne sont pas synchronisés en clair** vers MongoDB : ils sont chiffrés
   avec une clé maîtresse d'organisation (fournie à l'activation), pas la clé locale.
4. Le flux webcam n'est **jamais** enregistré. Seule une vignette d'échec (optionnelle,
   configurable) peut être conservée 30 jours pour les tentatives frauduleuses.
5. Mots de passe : Argon2id, jamais de hash MD5/SHA nu.

---

## 5. Flux de pointage (poste kiosque)

```
Caméra active en continu
      │
      ├─ Pas de caméra détectée ──────────► Écran rouge « Caméra non détectée.
      │                                      Prévenez l'administration. » + log CRITICAL
      │
      ▼
Détection QR (OpenCV, ~15 fps)
      │
      ├─ QR illisible 5 s ────────────────► « Rapprochez le badge de la caméra »
      ├─ Signature HMAC invalide ─────────► « Badge non valide » + log SECURITY (rouge Discord)
      ├─ Badge révoqué / employé inactif ─► « Badge désactivé, voyez l'administration »
      │
      ▼
Employé identifié → affichage nom + photo floutée
      │
      ▼
Capture visage (3 frames, 4 s max)
      │
      ├─ Aucun visage détecté ────────────► « Regardez la caméra » (2 tentatives)
      ├─ Score < seuil ───────────────────► « Visage non reconnu » + incident + log ROUGE
      ├─ Visage ≠ porteur du badge ───────► « Contrôle échoué » + log FRAUDE + notif Discord
      │
      ▼
Décision ARRIVÉE / DÉPART (règle : dernier événement du jour + créneau horaire)
      │
      ├─ Double pointage < N min ─────────► « Pointage déjà enregistré à HH:MM » (pas d'écriture)
      │
      ▼
Écriture attendance_events + calcul retard + écran vert 3 s
« Bonjour Mme DIARRA — Arrivée enregistrée à 07:52 — À l'heure ✓ »
```

Le chargé de pointage ne peut **rien** faire d'autre : pas de correction, pas de
consultation. Un seul bouton secondaire : **« Signaler un incident »**.

---

## 6. Indicateur de synchronisation (toujours visible)

| État | Affichage |
|---|---|
| Connecté, file vide | `● Synchronisé — il y a 2 min` (vert) |
| Connecté, push en cours | `⟳ Synchronisation… (12)` (bleu, animé) |
| Hors ligne, file non vide | `⏳ Hors ligne — 47 en attente` (orange) |
| Conflits à arbitrer | `⚠ 3 conflits à résoudre` (rouge, cliquable → admin) |
| Erreur d'authentification Mongo | `⛔ Sync bloquée` (rouge) + détail réservé au dev |
