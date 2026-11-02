# Décisions verrouillées — 24/08/2026

Ce document fige les choix validés. Toute évolution ultérieure se fait par ajout
d'une ligne datée en fin de fichier, jamais par réécriture.

---

## Technique

| Réf | Décision |
|---|---|
| T1 | Reconnaissance faciale : **InsightFace ONNX** (`buffalo_s`). Interface `FaceEngine` conservée, implémentation dlib laissée possible mais non livrée. |
| T2 | **Python 3.11.9** en venv dédié `.venv` à la racine du projet. Le 3.14 système n'est pas utilisé. |
| S1 | Sécurité MongoDB : **Option B** — URI chiffrée (DPAPI) + activation obligatoire par poste (`devices.status = APPROVED`) + chiffrement côté client des champs sensibles. Backend isolé derrière `SyncBackend` pour migration ultérieure vers une API HTTPS. |

## Identité visuelle

| Réf | Décision |
|---|---|
| R1 | Pas de logo CSCOM. **Étoile de vie** (`assets/étoile_de_vie.png`) utilisée comme emblème, dans l'app et en en-tête des PDF. Copie ASCII `assets/images/etoile_de_vie.png` pour éviter les problèmes d'encodage au packaging. |
| — | Couleur primaire dérivée de l'emblème : **`#0B6FB8`** (bleu médical). Palette complète dans `assets/styles/variables.json`. |

### En-tête officiel des documents (texte exact)

```
République du Mali — Un Peuple – Un But – Une Foi
Région de Mopti — Cercle de Mopti
Commune de Socoura — Centre de Socoura
```

Bloc signature en pied : « Le Directeur Technique du Centre » (R3, défaut retenu).
Numérotation officielle `N° NNN/CSCOM-S/AAAA`, compteur annuel par type (R4).

## Horaires (H1, H2 confirmés)

| Réf | Décision |
|---|---|
| H1 | Horaire administratif : **08:00–16:00**, pause **12:30–13:30**. |
| H2 | Lundi–vendredi journée complète + **samedi 08:00–12:00**. Dimanche non travaillé. |
| H3 | **2 pointages/jour** (arrivée / départ). La pause n'est pas pointée. |
| H4 | Tolérance de retard : **15 min**. |
| H5 | Retard compté **depuis l'heure théorique**, mais non comptabilisé sous 15 min. |
| H6 | Retard > **4 h** → journée basculée en absence. |
| H7 | Tolérance de départ anticipé : **10 min**. |
| H8 | Heures supplémentaires affichées, non valorisées. |
| H9 | Horaire administratif par défaut + horaires spécifiques par service. |
| H10 | Anti-double-pointage : **3 min**. |
| H11 | Fenêtre de pointage : **05:00 → 23:59**, hors plage = anomalie. |
| H12 | Arrivée sans départ → journée `INCOMPLETE` + alerte admin le lendemain. **Aucune heure de départ inventée.** |
| H13 | Aucun pointage à 20:00 → `ABSENT_UNJUSTIFIED`, régularisable. |
| H14 | Seuil facial : similarité **≥ 0,60**, 3 tentatives sur 6 s. |
| H15 | Échec facial persistant → pointage **refusé** + incident automatique. |

## Congés (C1 : droit du travail malien)

| Type | Code | Droit | Décompte | Justificatif |
|---|---|---|---|---|
| Congé annuel | `ANNUAL` | 2,5 j ouvrables/mois (30 j/an) | ouvrables | non |
| Congé maladie | `SICK` | hors solde | calendaires | **oui** |
| Congé maternité | `MATERNITY` | 14 semaines | calendaires | **oui** |
| Congé exceptionnel | `EXCEPTIONAL` | événements familiaux | ouvrables | selon le cas |
| Congé sans solde | `UNPAID` | — | calendaires | non |
| Récupération | `RECOVERY` | — | ouvrables | non |

| Réf | Décision |
|---|---|
| C2 | Ouvrables pour l'annuel, calendaires pour maternité/maladie. |
| C3 | Année de référence **civile** (janvier–décembre). |
| C4 | Report autorisé, **plafond 10 jours**, à consommer avant le **31 mars**. |
| C5 | Acquisition **au fil des mois** (2,5 j/mois). |
| C6 | Demi-journées autorisées. |
| C7 | Prévenance 7 jours, contournable par l'ADMIN. |
| C8 | **Un seul niveau de validation** (ADMIN). Le second niveau existe en base, désactivé. |
| C9 | Annulation après validation possible par l'ADMIN, motif obligatoire, re-crédit automatique. |
| C10 | Avertissement visuel si > 30 % d'un service absent, non bloquant. |
| C11 | Justificatif sous **48 h ouvrées**, sinon absence non justifiée. |
| P1 (perm.) | L'ADMIN **peut** ajuster un solde, avec justification obligatoire + Discord orange. |

## Gardes

| Réf | Décision |
|---|---|
| G1 | Jour 08:00–20:00 (`J`), Nuit 20:00–08:00 (`N`), Garde 24 h 08:00–08:00 (`G24`), Astreinte (`ASTR`, sans pointage). |
| G2 | Services concernés : Maternité, Consultations, Laboratoire. |
| G3 | Garde à cheval sur minuit rattachée au **jour de début**. |
| G4 | Repos de sécurité 24 h après une garde 24 h — avertissement, non bloquant. |
| G5 | Saisie manuelle + duplication de la période précédente + détection des trous. |
| G6 | Publication **mensuelle**. |
| **G9 (nouveau)** | **Tableau de garde hebdomadaire éditable**, en complément du planning mensuel, avec **export PDF imprimable au format tableau** (lignes = employés ou services, colonnes = 7 jours, cellules = code de garde). Voir §Tableau hebdomadaire ci-dessous. |
| G7 | Les employés en garde pointent normalement, sauf astreinte. |
| G8 | Échanges de garde tracés et validés par l'ADMIN. |

### Tableau de garde hebdomadaire (G9)

- Vue grille éditable : une semaine (lundi → dimanche) par écran, navigation semaine ±1.
- Saisie rapide : clic sur une cellule → choix du type de garde (`J`, `N`, `G24`, `ASTR`, vide).
- Filtre par service ; possibilité de générer un tableau par service ou tous services.
- Contrôles à la saisie : doublon, garde consécutive interdite (repos de sécurité),
  employé en congé validé sur la période → cellule signalée en rouge, non bloquant.
- Duplication de la semaine précédente en un clic.
- **Export PDF A4 paysage** : en-tête officiel + étoile de vie, titre
  « TABLEAU DE GARDE — semaine du JJ/MM/AAAA au JJ/MM/AAAA », tableau à colonnes
  jour/date, légende des codes couleur, bloc signature. Mise en page pensée pour
  l'affichage mural.

## Données & organisation

| Réf | Décision |
|---|---|
| D1 | Services pré-remplis + **option « Autre »** avec saisie manuelle. Liste initiale : Direction, Consultations, Maternité, Laboratoire, Pharmacie, Hygiène & Assainissement, Administration. |
| D2 | Fonctions pré-remplies + **option « Autre »**. Liste initiale : Médecin, Médecin chef, Infirmier, Infirmière obstétricienne, Sage-femme, Matrone, Technicien de laboratoire, Gérant de pharmacie, Agent d'hygiène, Aide-soignant, Secrétaire, Comptable, Gardien, Chauffeur. |
| D3 | Matricule **auto-généré** `CSC-AAAA-NNN`, modifiable. |
| D4 | Dimensionnement **jusqu'à 50 employés**. |
| D5 | **Aucun import** — saisie manuelle via formulaire par employé. |
| D6 | Stagiaires : `contract_type = STAGE`, **pas de solde de congés**. |
| D7 | Un seul service principal par employé. |
| D8 | **Pas de gestion de paie** — hors périmètre, confirmé. |

## Discord

| Réf | Décision |
|---|---|
| W1 | 4 salons configurables (pointages, modifications, sécurité, connexions). |
| W2 | Pointages **agrégés toutes les 30 min**, anomalies en temps réel. |
| W3 | **Noms des employés en clair**, y compris pour les pointages normaux. |
| W4 | `@here` uniquement sur les événements CRITICAL. |

## Alertes

A1 : 3 retards / 30 j → WARNING · A2 : 2 absences injustifiées / 30 j → CRITICAL ·
A3 : solde ≤ 3 j → INFO · A4 : pointage incomplet signalé le lendemain 08:00 ·
A5 : Discord sauf INFO.

## Rapports

R5 : A4 portrait, paysage pour les tableaux · R6 : export Excel/CSV en plus du PDF ·
R7 : archivage des éditions avec traçabilité · R8 : synthèse mensuelle automatique
sur Discord le 1er du mois.

## Synchronisation

S2 : cluster Atlas M0 à créer (script `seed_mongo.py` fourni) · S3 : tentative toutes
les 60 s + au retour réseau + bouton manuel · S4 : logs conservés 3 ans ·
S5 : sauvegarde locale quotidienne, rétention 30 j · S6 : export de sauvegarde
chiffrée sur USB accessible à l'ADMIN.

## Divers

T3 : 1 kiosque + 1 poste administration · T4 : webcam USB 1080p · T5 : anti-photo
léger (mouvement) · T6 : 1920×1080 · T7 : thèmes clair et sombre, clair par défaut ·
T8 : français seul, textes externalisés.

## Planning

P1 : **démarrage immédiat**. P3 : démo à la fin de chaque lot.

Ordre de livraison (P2) :

1. **Lot 1** — socle : projet, venv, base + migrations, sécurité, employés, badges QR
2. **Lot 2** — pointage kiosque (QR + facial)
3. **Lot 3** — congés & absences
4. **Lot 4** — gardes (mensuel + **tableau hebdomadaire**)
5. **Lot 5** — rapports, PDF, statistiques
6. **Lot 6** — synchronisation MongoDB + Discord
7. **Lot 7** — packaging, installeur, autostart

---

### Journal des évolutions

- **24/08/2026** — Version initiale, validée avec les réponses au questionnaire.
- **24/08/2026** — Ajout G9 : tableau de garde hebdomadaire éditable + export PDF.

- **24/08/2026 — Lot 2.** Ajustement de **T1** et mesures de terrain.

  **Moteur facial : YuNet + SFace (ONNX OpenCV) au lieu du paquet `insightface`.**
  T1 retenait « InsightFace ONNX ». Le paquet PyPI `insightface` exige un
  compilateur C++ à l'installation et **télécharge ses modèles au premier
  usage** — incompatible avec l'exigence « 100 % hors ligne » et avec
  l'empaquetage PyInstaller. YuNet et SFace sont deux fichiers ONNX du dépôt
  officiel OpenCV, embarqués dans `assets/models` (233 Ko + 38,7 Mo), lus par
  `opencv-contrib-python` déjà installé : aucun compilateur, aucun
  téléchargement, aucune dépendance supplémentaire. L'esprit de T1 est conservé
  (reconnaissance ONNX, pas dlib) et l'interface `FaceEngine` rend le choix
  réversible en une ligne.

  **Seuil H14 maintenu à 0,60.** Mesuré sur la caméra du portable :
  similarité entre deux vues d'une même personne **0,84 à 0,96** ;
  vecteur quelconque **-0,08 à 0,00**. Le seuil de 0,60 est donc très au-dessus
  du bruit et nettement sous les valeurs légitimes. *Réserve : ces mesures
  portent sur une seule personne, une seule lumière, à quelques secondes
  d'intervalle. La calibration réelle demandera plusieurs agents sur plusieurs
  jours.* Le seuil reste réglable.

  **Caméra — trois constats qui ont dicté le code :**
  - DirectShow ouvre la caméra en **3 s**, Media Foundation en **25 s** →
    DirectShow forcé sous Windows.
  - Le portable expose **deux caméras** : l'index 0 est la couleur, l'index 1
    la caméra infrarouge de Windows Hello, qui ne renvoie que du noir. Prendre
    « la première qui s'ouvre » donnerait un kiosque noir sans message → le
    repérage écarte les flux aveugles (luminosité moyenne ≤ 8).
  - Analyse sur image réduite de moitié : détection **44 ms** au lieu de 141 ms,
    QR **15 ms** au lieu de 55 ms. L'encodage du visage reste fait en pleine
    résolution.

  **Lecteur QR : `QRCodeDetectorAruco`** plutôt que `QRCodeDetector` — 13 à
  16 ms contre 22 à 24 ms, décodage fiable jusqu'à un badge de 80 px.
  *Réserve : mesures sur QR de synthèse, parfaitement nets. Un badge imprimé,
  tenu de biais sous un néon, sera plus difficile — à vérifier avec les vrais
  badges.*

  **Nouvelles règles introduites :**
  - `SHORT_DAY` — un départ moins d'une heure après l'arrivée est enregistré
    mais signalé : c'est presque toujours une erreur de manipulation.
  - `NO_FACE_ENROLLED` — un employé sans visage de référence est refusé au
    pointage avec un message explicite, et l'événement est journalisé.
  - Sans moteur facial fonctionnel, le poste **refuse de pointer** plutôt que
    d'enregistrer sans contrôle : un pointage non vérifié vaudrait moins que
    pas de pointage.
  - Sortie du kiosque par **Ctrl+Alt+Q + mot de passe d'un compte
    d'administration**. Échap est volontairement inerte.

- **26/08/2026 — Corrections et liste d'accès MongoDB.**

  **Plantage au second scan (corrigé).** ``local_now()`` renvoie un instant
  conscient du fuseau, mais ``attendance_events.local_time`` est stocké sans
  suffixe et se relisait naïf. Le premier scan passait — rien à comparer — et
  le second levait ``TypeError: can't subtract offset-naive and offset-aware``.
  Un helper unique ``clock.ensure_local()`` normalise désormais tout instant
  qui entre dans le moteur de règles. *Aucun test ne pouvait l'attraper : ils
  injectaient tous une heure fixe naïve et ne franchissaient jamais la
  frontière naïf/conscient. Trois tests de régression passent maintenant par
  le vrai chemin, sans heure injectée.*

  **Écran de chargement : durée minimale de 2,2 s.** Le démarrage prend moins
  d'une demi-seconde quand la base est à jour ; l'écran clignotait.

  **Résolutions d'écran.** La fenêtre s'ouvre désormais à 92 % de l'écran
  disponible (plafonnée à 1440x920) au lieu d'une taille fixe qui débordait
  d'un 1366x768. Chaque page est placée dans une zone défilante avec une
  largeur plancher de 820 px : sur un écran étroit, **le contenu garde sa
  taille et l'utilisateur fait défiler**, au lieu d'être comprimé jusqu'à
  l'illisible. La barre latérale se resserre de 248 à 196 px sous 1180 px de
  large.

  ### Liste d'accès MongoDB Atlas — ce qu'on peut et ne peut pas faire

  **La liste d'IP ne se désactive pas.** Atlas l'impose sur tous les paliers,
  y compris M0. Il n'existe aucun réglage « autoriser tout le monde » caché.

  **Mais on peut y inscrire `0.0.0.0/0`**, qui autorise toutes les adresses.
  C'est la configuration prévue et documentée par MongoDB pour les clients à
  IP dynamique — exactement le cas d'un centre de santé sur une connexion
  ordinaire. C'est donc **la réponse pratique : une seule entrée à créer, et
  plus jamais à toucher.**

  **Ce que cela coûte, dit franchement.** Avec `0.0.0.0/0`, la seule barrière
  restante est l'identifiant contenu dans l'URI. Or cet URI est extractible de
  l'exécutable. L'approbation du poste (``devices.status = APPROVED``) est un
  contrôle **applicatif** : elle empêche l'application de fonctionner sur un
  poste inconnu, elle n'empêche pas quelqu'un d'ouvrir la base directement
  avec l'URI et `mongosh`.

  **Trois garde-fous qui, eux, tiennent au niveau de la base :**
  1. Utilisateur Atlas à **rôle restreint** : lecture/écriture sur les seules
     collections du centre, aucun droit de suppression de collection ni accès
     à `admin`. Une fuite permet de lire, pas de tout détruire.
  2. **Chiffrement côté client** des champs sensibles (biométrie, NINA,
     téléphone, adresse), déjà prévu en option B : illisibles même avec l'URI.
  3. **Option C** — une petite API HTTPS entre l'application et Atlas. C'est
     la seule solution qui fait réellement disparaître le problème : l'URI ne
     quitte jamais le serveur, et la liste d'IP se referme sur cette unique
     machine. Environ trois jours de travail et ~5 €/mois de VPS.

  **Décision : `0.0.0.0/0` + rôle restreint + chiffrement des champs sensibles
  pour la mise en service.** L'interface ``SyncBackend`` reste en place pour
  basculer vers l'option C sans toucher au moteur de synchronisation.

- **26/08/2026 — Synchronisation activée et empaquetage.**

  **Base centrale.** `tools/seed_mongo.py` prépare Atlas : index (dont
  `serverUpdatedAt`, sans lequel chaque cycle relirait tout), document
  `org_config`, et codes d'activation des postes. L'adresse n'est jamais passée
  en argument de ligne de commande — elle finirait dans l'historique du
  terminal ; le script la lit à la saisie ou dans `CSCOM_MONGO_URI`.

  Le script ne crée **pas** les comptes applicatifs : ils naissent localement au
  premier lancement et remontent par la synchronisation ordinaire. Les créer en
  double produirait deux jeux d'identifiants concurrents.

  **Fil de synchronisation** (`sync/manager.py`) : cycle toutes les 60 s, report
  exponentiel après échec (1, 2, 5, 15, 30, 60 min), vidage de la file Discord à
  chaque passage même quand Atlas est injoignable — les deux liaisons sont
  indépendantes. L'indicateur permanent reflète l'état réel.

  **Journal → Discord.** `AuditRepository.write()` met le message en file dans
  la même transaction que l'écriture du journal : il ne peut pas y avoir de
  trace locale sans notification correspondante. Les pointages ordinaires sont
  écartés (W2) ; un retard ou un refus part immédiatement.

  **`onnxruntime` retiré des dépendances.** Il n'a jamais été utilisé : OpenCV
  lit les modèles ONNX lui-même. Il figurait dans `requirements.txt` depuis la
  planification du Lot 2, quand InsightFace était encore envisagé. Aucune
  conséquence sur l'exécutable — il n'y était pas — mais la liste de
  dépendances décrivait mal l'application.

  **Verrou d'instance unique** (`config/single_instance.py`). Deux instances
  ouvrant la même base SQLite, c'est au mieux des écritures qui s'attendent, au
  pire une base verrouillée en pleine journée. Le mutex `CscomSocouraRunning`
  sert aussi à l'installeur, qui refuse de remplacer les fichiers d'une
  application en cours d'exécution.

  **Empaquetage.** Exécutable **322 Mo**, installeur **117 Mo**. Vérifié :
  l'exécutable démarre, crée ses dossiers, applique les migrations et atteint
  l'écran d'installation.

  **Correction dans l'installeur : `{commonstartup}` et non `{userstartup}`.**
  Inno Setup a signalé l'incohérence. L'installation tourne en administrateur,
  donc `{userstartup}` aurait désigné le dossier Démarrage de l'administrateur
  qui installe — pas celui de l'agent qui se sert du kiosque. Le lancement
  automatique ne se serait jamais déclenché, sans le moindre message.

  **Chemin d'Inno Setup.** Une installation par winget le place dans
  `%LOCALAPPDATA%\Programs`, pas dans `Program Files` ; `build.ps1` cherche
  désormais les deux.

- **26/08/2026 — Synchronisation fluide, confirmation d'identité, comptes centraux.**

  **Le cycle de synchronisation était lourd, pas rare.** Chaque tour demandait
  27 aller-retours réseau — dont une poignée de main TLS complète, la connexion
  étant rouverte à chaque fois. Sur une liaison à 200 ms, cela faisait plus de
  cinq secondes de latence pure. Accélérer la cadence sans toucher au reste
  aurait aggravé les choses.

  Trois changements :
  1. **La connexion reste ouverte** entre les cycles.
  2. **L'envoi est déclenché par l'écriture** (`sync/pulse.py`), plus par
     l'horloge : un pointage part dans la seconde. `push_only()` ne coûte
     qu'un aller-retour, contre 27 pour un cycle complet.
  3. **La réception passe de 60 s à 12 s**, avec un décalage aléatoire pour
     que deux postes ne tirent pas en chœur. L'approbation du poste n'est
     revérifiée que toutes les 5 minutes : cet état ne change jamais en
     pratique.

  Quand rien ne bouge, il ne part **rien** : le contrôle « y a-t-il quelque
  chose à envoyer ? » est une lecture SQLite locale. Charge sur Atlas M0 avec
  deux postes : environ 4 requêtes par seconde en pointe, nulle au repos.

  **Confirmation d'identité au kiosque.** Un état `CONFIRMED` s'intercale entre
  la reconnaissance du visage et le résultat : coche verte, nom de l'agent,
  barre de progression, 1,1 s. La confirmation du visage et l'enregistrement du
  pointage sont deux informations distinctes ; les fondre privait l'agent de la
  seule chose qu'il cherche à vérifier — que c'est bien lui qui a été reconnu.

  ### Comptes : identifiants centraux, plus de changement en self-service

  **Décision retenue.** Les trois comptes sont créés dans MongoDB par
  `seed_mongo.py`, avec leurs mots de passe définitifs affichés une seule fois.
  À l'installation, le poste saisit l'adresse et son code d'activation, reçoit
  les comptes, et l'agent se connecte directement. Plus de mot de passe
  provisoire, plus de changement forcé, **plus de changement en self-service** :
  l'entrée a été retirée du menu et la fenêtre correspondante supprimée.

  **Réserve exprimée avant mise en œuvre.** Retirer tout moyen de changer un
  mot de passe supprime le recours en cas de fuite — un mot de passe vu
  par-dessus une épaule, ou mémorisé par un agent qui part, le reste
  définitivement. La traçabilité en souffre aussi : « qui a fait quoi » suppose
  qu'un compte corresponde à une personne.

  **Ce qui a été conservé malgré cela :** la réinitialisation par le compte
  développeur (`Administration → Comptes`, et `tools/reinitialiser_mots_de_passe.py`).
  C'est le seul recours restant ; sans lui, un compte compromis le serait pour
  toujours.

  **Défaut trouvé au passage.** Le bouton « Réinitialiser le mot de passe » de
  l'écran d'administration appelait `reset_password()` sans le mot de passe
  attendu : il aurait levé une `TypeError` au premier clic. Une variante
  `reset_password_generated()` engendre désormais le mot de passe et le renvoie.


---

## Journal — 2 septembre 2026 : livraison 1.1.0

### Rattachement central obligatoire dans l'application livrée

**Décision retenue.** `bootstrap_view` refuse désormais l'installation sans
adresse de base centrale **ni** code d'activation dès que l'application tourne
empaquetée (`paths.is_frozen()`). L'installation purement locale ne subsiste
qu'en développement, lancée depuis les sources.

**Pourquoi.** C'est ce que demandait le cahier des charges d'origine — « au tout
premier lancement, l'app EXIGE une connexion internet ». Mais surtout : le
rattachement est ce qui apporte les comptes. Un poste installé localement
engendrait ses propres comptes, avec ses propres mots de passe, sur sa propre
base — deux postes du même centre ne se seraient jamais reconnus, et l'agent
aurait eu des identifiants différents selon l'ordinateur devant lui.

### Réémission des codes et des mots de passe

**Problème.** `seed_mongo.py` n'émettait qu'à la création : un compte ou un
poste déjà présent était sauté en silence. Après la première mise en service,
relancer le script ne produisait donc plus rien. Or un code d'activation ne
sert qu'une fois (`claim_activation` le passe à `APPROVED`), et les mots de
passe ne sont stockés que hachés. Réinstaller un poste, ou récupérer des
identifiants perdus, était impossible depuis la base centrale.

**Décision retenue.** Deux options :

- `--codes` remplace les attentes d'activation par des codes neufs. Les postes
  déjà activés ne sont pas touchés : ils continuent de fonctionner.
- `--mots-de-passe` réémet les trois mots de passe, avec `rev` et `hlc`
  incrémentés pour que les postes déjà installés les adoptent au cycle suivant
  au lieu de garder l'ancien en se croyant plus à jour.

### Défauts trouvés au passage

**Les mots de passe créés n'étaient jamais affichés.** `print_reminders()`
recevait la liste des comptes en paramètre et ne s'en servait pas. Une
préparation de base centrale engendrait donc trois mots de passe définitifs,
non récupérables, et n'en montrait aucun. C'est exactement la panne déjà subie
une fois. Le bloc d'affichage manquant a été écrit.

**`build.ps1` ne s'analysait pas sous Windows PowerShell 5.1.** Le fichier
était en UTF-8 sans BOM ; 5.1 le lisait alors en ANSI, et les tirets cadratins
des messages cassaient les chaînes en cours. Le script échouait à l'analyse
tout en renvoyant un code de sortie 0 — une construction qui ne construit rien
et qui se déclare satisfaite. Un BOM a été ajouté ; le script fonctionne
maintenant sous les deux PowerShell.

---

## Journal — 2 novembre 2026 : API centrale

**Décision retenue.** Les postes ne se connectent plus directement à MongoDB.
L'API FastAPI est l'unique passerelle pour l'activation et la synchronisation
complète ; les opérations locales restent disponibles hors ligne sans limite
de durée. Une révocation est appliquée lorsque le poste reprend contact avec
l'API.

Chaque poste reçoit un jeton distinct de son type d'appareil et du rôle de son
compte utilisateur. Les condensats des jetons et des codes d'activation sont
stockés côté serveur. Les outils de gestion ciblent les postes par leur ID,
jamais par leur seul nom.

---

## Journal — 30 octobre 2026 : moteur de pointage multi-périodes

### Événements et transitions

Les mouvements distincts sont l'arrivée (`IN`), le début et la fin de pause
(`BREAK_OUT`, `BREAK_IN`), la sortie temporaire et le retour (`TEMP_OUT`,
`RETURN`), puis le départ définitif (`OUT`). Un départ définitif ferme une
période mais n'interdit pas une nouvelle arrivée le même jour. Les périodes
fermées restent toutes comptabilisées.

Un scan identique à moins de 3 minutes reste un doublon. Un mouvement explicite
entre 3 et 15 minutes demande confirmation. Une sortie explicite avant 3
minutes est autorisée après confirmation et porte une anomalie traçable ;
elle n'est jamais bloquée uniquement par le délai.

### Temps confirmé et pauses

Seules les périodes de présence encadrées par des événements valides de début
et de fin contribuent au temps confirmé. Une période ouverte ou un événement
orphelin est signalé comme incomplet, sans heure inventée ; il ne retire ni
n'invalide les durées confirmées dans les autres périodes.

Dès qu'une pause réelle est enregistrée, les événements de pause priment sur
la pause théorique : le temps hors présence est déjà exclu par les segments et
aucune déduction planifiée supplémentaire n'est appliquée. En l'absence de
pointage de pause, seule la partie de la pause théorique qui chevauche une
période de présence confirmée est déduite. Un pointage partiel de pause reste
délimité par les heures réellement enregistrées ; aucun reliquat théorique
n'est ajouté.

---

## Journal — 2 novembre 2026 : pointage hors horaires et confirmations

L'autorisation de pointer ne dépend pas de la plage planifiée : les arrivées et
les départs sont enregistrables à toute heure. Les horaires continuent de
déterminer retards, départs anticipés et durées attendues.

Après une arrivée (`IN`), le premier mouvement ne peut être enregistré qu'après
15 minutes ; une confirmation ne permet pas de contourner ce minimum. Pour les
mouvements suivants, l'anti-doublon de 3 minutes reste en vigueur et un
mouvement explicite dans les 15 minutes suivant le dernier événement requiert
une confirmation.

Une garde de nuit reste rattachée à sa date de début. Les périodes non fermées
ne sont pas comptées comme temps confirmé. La pause théorique existante reste
déduite lorsqu'aucun pointage de pause ne la remplace ; ainsi, une sortie
temporaire 10 h–11 h pendant un horaire 08 h–16 h avec pause planifiée
12 h 30–13 h 30 donne 6 h confirmées. Les 7 h de l'exemple s'appliquent à un
horaire sans pause théorique.

Si une garde nocturne reste ouverte après sa fin prévue, elle demeure rattachée
à sa date de début jusqu'au prochain début d'horaire planifié. Le kiosque
propose alors les transitions valides de cette garde. À partir du prochain
début planifié, un nouveau pointage ouvre la journée courante ; la période
précédente non fermée reste incomplète et n'est pas comptée.
