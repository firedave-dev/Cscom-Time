# CSCOM Socoura — Gestion du personnel

Application de bureau hors ligne pour le Centre de Santé Communautaire de
Socoura : fiches du personnel, badges QR, pointage par double authentification
(badge + visage), congés, gardes, rapports PDF et synchronisation MongoDB.

---

## Démarrer

```powershell
# Première fois seulement
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# Lancer l'application
.\.venv\Scripts\python.exe run.py
```

Au tout premier lancement, l'application demande le nom et l'usage du poste,
crée la base de données puis affiche **une seule fois** les mots de passe
provisoires des trois comptes. Notez-les ou enregistrez-les avec le bouton prévu.

Les identifiants des trois comptes de base sont fixes : `pointage`,
`administration`, `dev`. Seuls les mots de passe sont tirés au hasard.

> **Python 3.11 obligatoire.** Les dépendances de vision et de biométrie n'ont
> pas de version compilée pour Python 3.14. Le venv doit pointer sur 3.11.

### Mot de passe perdu

Les mots de passe ne sont conservés que hachés : ils sont irrécupérables. Il faut
donc en générer de nouveaux.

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
| 6 | Synchronisation MongoDB + journalisation Discord | **moteur livré, activation à faire** |
| 7 | Empaquetage, installeur, lancement au démarrage | **recettes livrées, build à lancer** |

### Mise en service

**1. Préparer la base centrale** — une seule fois, depuis un poste connecté :

```powershell
.\.venv\Scripts\python.exe tools\seed_mongo.py
```

Le script demande l'adresse Atlas à la saisie (jamais en argument : elle
finirait dans l'historique du terminal), crée les index, le document
d'organisation, et affiche les **codes d'activation** des postes.

**2. Régler la console Atlas**, ce que le script ne peut pas faire :

| Réglage | Valeur |
|---|---|
| Network Access | `0.0.0.0/0` — la liste d'IP ne se désactive pas, et le centre n'a pas d'adresse fixe |
| Database Access | rôle **personnalisé** sur `cscom_socoura` : `find`, `insert`, `update`. Ni `dropCollection`, ni `dropDatabase`, ni accès à `admin` |

Ce rôle restreint est ce qui fait qu'une fuite de l'adresse permet de lire,
jamais de détruire.

**3. Dans l'application** — compte développeur → Administration :
- *Synchronisation* : coller l'adresse, « Tester la connexion », enregistrer ;
- *Discord* : coller les adresses de webhook, « Envoyer un message de test » ;
- *Paramètres* : choisir la caméra du poste et le seuil facial.

**4. Construire l'installeur** : voir [docs/06-packaging.md](docs/06-packaging.md).

**5. Calibrer sur le terrain** — seuil facial avec plusieurs agents sur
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
├── sync/        synchronisation MongoDB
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

## Ce que fait l'application

| Écran | Contenu |
|---|---|
| Tableau de bord | présents, retards, absents du jour ; tendance sur 30 jours |
| Employés | fiches, badges QR, enregistrement du visage, sortie des effectifs |
| Pointage (kiosque) | badge + visage, plein écran, signalement d'incident |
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
- Badges QR : jeton signé HMAC-SHA256. Un badge imprimé sans la clé du centre
  est refusé. La réémission incrémente un numéro de série, ce qui neutralise
  immédiatement un badge perdu.
