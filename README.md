# CSCOM Socoura — Gestion du personnel

Application de bureau hors ligne pour le Centre de Santé Communautaire de
Socoura : fiches du personnel, badges QR, pointage par double authentification
(badge + visage), congés, gardes, rapports PDF et synchronisation via une API
centrale.

---

## Démarrer

```powershell
# Première fois seulement
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Lancer l'application
.\.venv\Scripts\python.exe run.py
```

Au premier lancement empaqueté, l'application demande l'URL HTTPS de l'API
centrale et le code d'activation du poste. En développement depuis les sources,
elle peut également être initialisée en mode local.

Les identifiants des trois comptes de base sont fixes : `pointage`,
`administration`, `dev`. Seuls les mots de passe sont tirés au hasard.

> **Python 3.11 obligatoire.** Les dépendances de vision et de biométrie n'ont
> pas de version compilée pour Python 3.14. Le venv doit pointer sur 3.11.

### Mot de passe perdu

Les mots de passe ne sont conservés que hachés : ils sont irrécupérables. Il faut
donc en générer de nouveaux.

Pour les comptes `pointage` et `administration`, le compte développeur le fait
depuis l'application : Administration → Comptes → « Réinitialiser le mot de
passe… ». Il saisit lui-même le nouveau mot de passe (deux fois) ; celui-ci est
envoyé aussitôt à l'API centrale et l'opération est journalisée. Le mot de passe du compte `dev` lui-même ne se
réinitialise qu'avec l'outil ci-dessous.

```powershell
.\.venv\Scripts\python.exe tools\reinitialiser_mots_de_passe.py --liste   # voir les comptes
.\.venv\Scripts\python.exe tools\reinitialiser_mots_de_passe.py           # les trois comptes
.\.venv\Scripts\python.exe tools\reinitialiser_mots_de_passe.py dev       # un seul compte
```

L'outil déverrouille aussi les comptes bloqués par des tentatives ratées, et
**inscrit l'opération au journal d'audit en niveau CRITIQUE** : une remise à zéro
de mot de passe doit rester visible.

> Cet outil vit dans `tools/`, hors du paquet applicatif, et ne sera pas inclus
> dans l'installeur livré au centre. Il suppose de toute façon un accès au
> fichier de base de données — quiconque peut le lancer peut déjà ouvrir la base
> directement.

---

## État d'avancement

| Lot | Contenu | État |
|:---:|---|---|
| 1 | Socle, base de données, sécurité, employés, badges QR | **livré** |
| 2 | Pointage kiosque (QR + reconnaissance faciale) | **livré** |
| 3 | Congés et absences | **livré** |
| 4 | Gardes : planning + tableau hebdomadaire imprimable | **livré** |
| 5 | Rapports, PDF, statistiques, graphiques | **livré** |
| 6 | API centrale, autorisations par rôle, gestion des postes et synchronisation | **implémenté, tests automatisés réussis** |
| 7 | Empaquetage, installeur, lancement au démarrage | **recettes livrées, build à lancer** |

### Mise en service

**1. Démarrer l'API centrale** sur un serveur administré par le centre :

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-api.txt
$env:CSCOM_MONGO_URI = "mongodb+srv://…"
.\.venv\Scripts\python.exe -m cscom.api
```

Le service écoute sur `127.0.0.1:8000` par défaut. Publiez-le derrière un
reverse proxy HTTPS et limitez l'accès MongoDB à l'adresse IP du serveur API.
L'URI MongoDB ne doit jamais être configurée sur les postes utilisateurs. La
gestion des postes dans l'application est réservée à une session centrale du
compte développeur ; aucun jeton administrateur global n'est distribué aux
clients.

**2. Préparer les comptes et postes** depuis un poste d'administration fiable :

```powershell
.\.venv\Scripts\python.exe tools\seed_mongo.py
```

Le script lit `CSCOM_MONGO_URI` dans l'environnement ou le demande sans
l'afficher. Il crée les index, le document d'organisation, les comptes et les
codes d'activation (seuls leurs condensats sont conservés dans la base).

Pour ajouter ensuite des postes sans modifier les postes existants, lancer
le menu interactif :

```powershell
.\.venv\Scripts\python.exe tools\seed_mongo.py --ajouter-poste
```

Pour lister, révoquer ou remplacer un poste par son identifiant :

```powershell
.\.venv\Scripts\python.exe tools\seed_mongo.py --gerer-postes
```

**3. Activer chaque poste** — saisir l'URL de l'API et le code à usage unique
émis par l'outil d'administration. L'activation peut être faite ultérieurement
sur une installation existante ; les données SQLite locales sont conservées.

**4. Dans l'application** — compte développeur → Administration :
- *API centrale* : coller l'URL HTTPS, « Tester la connexion », enregistrer ;
- *Postes centraux* : rechercher et filtrer les postes, consulter leur activité
  et leur historique, provisionner un poste, révoquer ou réémettre un code.
  Un code d'activation n'est présenté qu'une fois ; une révocation invalide
  immédiatement les sessions centrales et le jeton du poste ;
- *Discord* : coller les adresses de webhook, « Envoyer un message de test » ;
- *Paramètres* : choisir la caméra, le seuil facial, le volume, la voix Windows
  et le mode discret des annonces audio.

Le kiosque annonce hors ligne « Bienvenue ! » après une arrivée enregistrée et
« Au revoir ! » après un départ définitif enregistré. Le mode discret, activé
par défaut, ne prononce ni nom ni retard. Le mode détaillé est local au poste et
annonce les noms et catégories de retard uniquement après validation du
mouvement. Les voix utilisent SAPI/pywin32 déjà fourni avec l'application,
sans téléchargement ni service externe ; les retours visuels restent présents
si aucun périphérique audio n'est disponible.

La révocation prend effet au prochain contact API. Hors ligne, les pointages et
autres écritures restent locaux et sont conservés ; un poste dont la révocation
est confirmée suspend ses opérations jusqu'à sa réactivation.

Chaque connexion vérifie aussi le compte et son rôle auprès de l'API lorsque
celle-ci est accessible. Les écritures ne sont synchronisées qu'avec une session
utilisateur centrale autorisée ; sans réseau ou sans session, elles restent dans
la file locale et seront réessayées après reconnexion. La session est liée au
poste, expire après 12 heures d'inactivité et est invalidée si le compte est
désactivé ou si son mot de passe change. Les corrections manuelles de pointage
requièrent le droit `attendance.correct`.

**5. Construire l'installeur** : voir [docs/06-packaging.md](docs/06-packaging.md).

**6. Calibrer sur le terrain** — seuil facial avec plusieurs agents sur
plusieurs jours, et lecture de vrais badges imprimés à la caméra.

### Choisir la caméra d'un poste

Administration → Paramètres → « Choisir la caméra… ». L'écran repère les
caméras, écarte celles qui ne renvoient rien (dont l'infrarouge Windows Hello,
qui apparaît comme une caméra mais ne montre que du noir) et affiche l'image en
direct. **Ce réglage ne se synchronise jamais** : chaque poste garde le sien.

---

## Organisation du code

```
src/cscom/
├── core/        règles métier pures — aucune dépendance à Qt ni à la base
├── data/        schéma, dépôts, migrations
├── services/    orchestration : c'est là que vivent les règles d'usage
├── biometrics/  caméra, QR, reconnaissance faciale
├── sync/        moteur et client de synchronisation API
├── reports/     PDF, graphiques, exports
└── ui/          interface PyQt6
```

Sens des dépendances : `ui → services → data`, et `core` n'importe personne.
Cette contrainte est ce qui permet de tester les règles (retards, soldes,
chevauchements de gardes) sans lancer d'interface ni de base de données.

Documents de conception : [`docs/`](docs/)

| Fichier | Contenu |
|---|---|
| `01-architecture.md` | stack, arborescence, sécurité, flux de pointage |
| `02-schema-sqlite.sql` | schéma complet, en SQL lisible |
| `03-mongodb-sync.md` | collections, conflits, activation des postes, permissions |
| `04-questions-metier.md` | questionnaire initial |
| `05-decisions.md` | **décisions verrouillées** — la référence en cas de doute |

---

### Imprimer les badges

Personnel → « Imprimer les badges… » : tout le personnel ou un service. La
planche A4 contient 9 badges verticaux au format carte bancaire (54 × 85,6 mm),
triés par service puis par nom. Les agents sans badge actif sont signalés, pas
imprimés : émettre un badge en invalide un autre.

Imprimer **à 100 %** (sans « ajuster à la page ») : le QR mesure 46 mm marge
blanche comprise, ce qui le rend lisible par la caméra du kiosque jusqu'à
environ 25 cm.

Case « Renouveler les badges » : chaque agent de la sélection reçoit un nouveau
badge, y compris ceux qui n'en avaient pas, et les cartes en circulation sont
désactivées aussitôt. Seules les cartes de la nouvelle planche passent au
kiosque (dès que celui-ci a synchronisé).

### Signalements du kiosque

Un agent qui ne peut pas pointer (badge illisible ou oublié, visage non
reconnu) le signale au kiosque. Le signalement apparaît au tableau de bord, dans
« Signalements du kiosque à traiter » ; « Clôturer… » le marque réglé ou sans
suite, avec une note. La case « À traiter » précise ce qui attend : demandes de
congé et signalements.

### Comptes : le central fait référence

Si les comptes du central ont été recréés (`tools/comptes_mongo.py`), un poste
installé avant garde ses anciens comptes, sous d'autres identifiants internes :
le central refusait alors tout ce qu'ils envoyaient. À la connexion, dès que le
central reconnaît l'identifiant et le mot de passe, le compte du poste adopte
l'identifiant central et ses modifications en attente partent. Si le mot de
passe du poste diffère de celui du central, on se connecte avec celui du
central : le poste l'adopte. Tant qu'aucune session centrale n'est ouverte,
l'état de synchronisation l'indique au lieu d'afficher « synchronisé ».

### Supprimer une fiche créée par erreur

Compte développeur → Personnel → filtre « Tous les statuts » → clic droit sur
une fiche sortie des effectifs → « Supprimer la fiche… ». La fiche disparaît de
tous les postes ; l'opération est journalisée en niveau critique.

### Clés partagées entre postes (visages et badges)

Les visages sont chiffrés, et les badges signés, avec des clés propres au
poste. Avant la 1.2.2, chaque poste tirait les siennes : un visage enregistré
sur un poste restait illisible sur un autre, et le kiosque répondait « visage
non enregistré ». Désormais, chaque poste envoie ses clés à l'API et reçoit le
trousseau commun (`POST /v1/device/keys`, réservé aux postes approuvés). Le
premier poste à publier fixe les clés principales ; les autres restent dans le
trousseau, si bien que les visages et badges déjà produits restent valables.

Un visage enregistré sur un poste qui n'est pas encore passé en 1.2.2 apparaît
« Illisible ici » dans la liste du personnel. Il le reste jusqu'à ce que ce
poste se synchronise avec la nouvelle version. S'il a été réinstallé depuis,
sa clé est perdue : il faut réenregistrer le visage.

### Référentiels en double

Deux postes qui créent chacun leurs services, fonctions, types de congé ou de
garde produisent au central des doublons de même code. Chaque poste n'en garde
qu'un et traduit les références vers celui-ci : un employé rattaché au doublon
garde son service et sa fonction. Après une mise à jour depuis une version
antérieure, le poste relit une fois tout le central pour rattraper les
modifications que l'ancienne version avait ignorées. Les documents refusés par
une version antérieure ont droit à un nouvel essai lors de cette relecture.

### Synchronisation hors ligne

Chaque écriture part vers l'API dans les secondes qui suivent. Sans réseau,
elle reste en file et part dès que l'API répond à nouveau. Si la session
centrale manque (connexion faite hors ligne) ou a expiré (kiosque allumé toute
la nuit), l'application la rouvre seule avec les identifiants saisis à la
connexion, conservés en mémoire le temps de la session et jamais écrits sur
disque. Si le mot de passe a changé entre-temps, il faut se reconnecter.

## Ce que fait l'application

| Écran | Contenu |
|---|---|
| Tableau de bord | présents, retards, absents du jour ; tendance sur 30 jours |
| Employés | fiches, badges QR, enregistrement du visage, sortie des effectifs |
| Pointage (kiosque) | badge + visage, plein écran, signalement d'incident, annonces audio hors ligne |
| Administration | comptes, synchronisation, postes centraux (développeur), réglages par poste |
| Congés | demandes, validation, soldes reconstruits depuis le journal |
| Gardes | grille hebdomadaire éditable, duplication, export A4 paysage |
| Rapports | fiche individuelle, synthèse de période, rapport d'activité |

---

## Trois principes qui expliquent la forme du code

**Les faits ne se corrigent pas, ils s'ajoutent.** Pointages, journal des congés
et journal d'audit sont en ajout seul. Corriger un pointage crée un nouvel
enregistrement qui remplace le précédent, avec sa justification. Conséquence :
deux postes hors ligne ne peuvent pas se contredire, et personne ne peut effacer
ses propres traces.

**Un solde n'est pas un nombre, c'est une somme.** Le solde de congés est
calculé à partir du journal `leave_ledger`. C'est précisément là qu'un
« dernier qui écrit gagne » ferait perdre des jours de congé à un agent sans que
personne ne s'en aperçoive.

**Les autorisations sont vérifiées dans les services, pas dans l'interface.**
Masquer un bouton est un confort ; `AppContext.require()` est la sécurité.

---

## Développement

```powershell
.\.venv\Scripts\python.exe -m pytest        # tests
.\.venv\Scripts\python.exe -m ruff check src tests
```

Les données de travail vont dans `.data/` à la racine (base, coffre, exports,
sauvegardes). Ce dossier est jetable : le supprimer remet l'application à l'état
d'une installation neuve.

En production, ces données vivent dans `C:\ProgramData\CSCOM\`.

### Créer une migration après modification du schéma

```powershell
.\.venv\Scripts\python.exe -m alembic revision --autogenerate -m "description"
```

Le schéma se modifie dans `src/cscom/data/schema.py`, jamais directement en SQL :
c'est ce fichier qu'Alembic compare à la base pour produire les migrations.

---

## Sécurité

- Mots de passe : Argon2id.
- Encodages faciaux et photos : AES-256-GCM, jamais en clair sur le disque.
  L'encodage est lié à l'employé par ses données authentifiées : le déplacer sur
  une autre fiche le rend illisible.
- Clé du coffre local protégée par DPAPI Windows — copier les fichiers sur une
  autre machine ne permet pas de les lire.
- API centrale : les postes s'authentifient avec un jeton distinct par appareil
  et un jeton de session utilisateur ; seuls les condensats des jetons sont
  conservés côté serveur. Les autorisations sont contrôlées côté API à chaque
  écriture et ne sont jamais déduites du type de poste.
- Badges QR : jeton signé HMAC-SHA256. Un badge imprimé sans la clé du centre
  est refusé. La réémission incrémente un numéro de série, ce qui neutralise
  immédiatement un badge perdu.
