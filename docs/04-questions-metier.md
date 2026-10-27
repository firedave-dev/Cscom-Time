# Questions à trancher avant le développement

> **Mode d'emploi** : chaque question a une **valeur par défaut proposée**.
> Réponds uniquement aux points où tu veux autre chose — pour tout le reste,
> écris « défaut OK ». Les questions marquées 🔴 sont **bloquantes** : je ne peux
> pas commencer le module concerné sans la réponse.

---

## A. Technique (à trancher en premier)

| # | Question | Défaut proposé |
|---|---|---|
| 🔴 T1 | Moteur de reconnaissance faciale : **InsightFace ONNX** (recommandé : plus précis, installation sans compilateur, +50 Mo) ou **face_recognition/dlib** (comme demandé, mais compilation C++ probable et +120 Mo) ? | InsightFace, avec dlib en option de repli |
| 🔴 T2 | J'installe **Python 3.11.9** en parallèle de ton 3.14 (venv dédié) ? Sinon plusieurs dépendances ne s'installeront pas. | Oui, venv `.venv` en Python 3.11 |
| T3 | Combien de postes au total, et de quel type ? | 1 kiosque de pointage + 1 poste administration |
| T4 | Modèle de webcam prévu (résolution, USB) ? Éclairage à l'entrée (contre-jour ?) | webcam USB 1080p, éclairage correct |
| T5 | Un « anti-photo » (détection de vivacité : clignement / micro-mouvement) est-il souhaité ? Il ajoute ~1 s au pointage. | Oui, version légère (mouvement) |
| T6 | Résolution d'écran du poste de pointage ? | 1920×1080 |
| T7 | Thème par défaut : clair, sombre, ou les deux au choix ? | Les deux, clair par défaut |
| T8 | Langue : français uniquement, ou prévoir bambara plus tard ? | Français seul, mais textes externalisés pour traduction future |

## B. Sécurité & synchronisation

| # | Question | Défaut proposé |
|---|---|---|
| 🔴 S1 | Option de sécurité Mongo : **A** (URI dans l'exe), **B** (URI + activation par poste + chiffrement des champs sensibles), **C** (API HTTPS intermédiaire) ? Voir `03-mongodb-sync.md` §1. | **B** |
| 🔴 S2 | As-tu déjà un cluster Atlas ? Sinon je fournis le script de création + le `seed_mongo.py` à lancer une fois. | À créer (M0 gratuit) |
| S3 | Fréquence de tentative de synchronisation ? | 60 s + au retour réseau + bouton manuel |
| S4 | Durée de conservation des logs d'audit avant archivage ? | 3 ans, purge DEV uniquement |
| S5 | Sauvegarde locale automatique : fréquence et rétention ? | Quotidienne, 30 jours |
| S6 | Faut-il pouvoir exporter une sauvegarde chiffrée sur clé USB (pour la direction) ? | Oui, bouton dédié ADMIN |

## C. Horaires & pointage 🔴

| # | Question | Défaut proposé |
|---|---|---|
| 🔴 H1 | **Horaires standards du CSCOM** ? (heure d'arrivée, de départ, pause déjeuner) | 08:00–16:00, pause 12:30–13:30 |
| 🔴 H2 | **Jours travaillés** ? Samedi travaillé (matin seulement) ? Dimanche ? | Lundi–vendredi + samedi 08:00–12:00 |
| 🔴 H3 | Nombre de pointages par jour : **2** (arrivée / départ) ou **4** (avec sortie/retour de pause) ? | 2 — plus simple, moins d'erreurs |
| 🔴 H4 | **Tolérance de retard** : à partir de combien de minutes un retard est-il compté ? | 15 min |
| 🔴 H5 | Le retard est-il compté **depuis l'heure théorique** (arrivée 08:20 → 20 min) ou **depuis la fin de tolérance** (→ 5 min) ? | Depuis l'heure théorique, mais non comptabilisé sous 15 min |
| H6 | Au-delà de quel retard la journée bascule-t-elle en **absence** ? | 4 heures (240 min) |
| H7 | Départ anticipé : tolérance ? | 10 min |
| H8 | Les **heures supplémentaires** doivent-elles être calculées ? | Affichées mais non valorisées |
| H9 | Ces horaires sont-ils **identiques pour tous** ou différents par service (maternité, laboratoire, administration) ? | Un horaire administratif par défaut + horaires spécifiques par service |
| H10 | Délai anti-double-pointage : deux scans rapprochés du même badge | 3 minutes ignorées avec message |
| H11 | Fenêtre de pointage : à partir de quelle heure le kiosque accepte-t-il une arrivée ? | 05:00 → 23:59 ; hors plage = anomalie |
| H12 | Arrivée sans départ (oubli) : que fait l'app à minuit ? | Journée marquée `INCOMPLETE` + alerte à l'admin le lendemain matin (**pas** de fermeture automatique inventée) |
| H13 | Un employé sans pointage du tout : absence automatique après combien de temps ? | À 20:00 le jour même → `ABSENT_UNJUSTIFIED`, régularisable |
| H14 | Seuil de reconnaissance faciale et nombre de tentatives avant échec ? | Similarité ≥ 0,60 (InsightFace), 3 tentatives sur 6 s |
| H15 | En cas d'échec facial persistant, le pointage est-il **refusé** ou **enregistré en attente de validation admin** ? | Refusé + incident automatique (l'admin régularise ensuite) |

## D. Congés & absences 🔴

| # | Question | Défaut proposé |
|---|---|---|
| 🔴 C1 | **Liste exacte des types de congés** et droits annuels associés ? | Annuel 30 j calendaires (Code du travail malien : 2,5 j ouvrables/mois), Maladie (justificatif obligatoire, hors solde), Maternité 14 semaines, Exceptionnel/événement familial (mariage, décès, naissance), Sans solde, Récupération |
| 🔴 C2 | Le décompte se fait en **jours ouvrables** (hors dimanche/fériés) ou **calendaires** ? | Ouvrables pour l'annuel, calendaires pour maternité |
| 🔴 C3 | **Année de référence** des congés : civile (janv–déc) ou anniversaire d'embauche ? | Civile |
| 🔴 C4 | Le solde non pris est-il **reporté** l'année suivante ? Plafond ? Date limite d'utilisation ? | Report autorisé, plafond 10 jours, à consommer avant le 31 mars |
| C5 | Acquisition : **au fil des mois** (2,5 j/mois) ou **crédit annuel au 1er janvier** ? | Au fil des mois |
| C6 | Les demi-journées de congé sont-elles autorisées ? | Oui |
| C7 | Délai de prévenance minimum pour un congé annuel ? | 7 jours, contournable par l'admin |
| 🔴 C8 | **Qui valide** un congé : un seul niveau (ADMIN) ou deux (chef de service puis direction) ? | Un seul niveau (ADMIN) — le workflow à deux niveaux est prévu en base mais désactivé |
| C9 | Un congé peut-il être annulé après validation, et par qui ? | Oui, par l'ADMIN, avec motif, avec re-crédit automatique du solde |
| C10 | Un maximum de personnes simultanément en congé par service ? | Non bloquant, mais avertissement visuel si > 30 % du service |
| C11 | Justificatif d'absence : délai de dépôt avant bascule en non justifiée ? | 48 h ouvrées |

## E. Gardes 🔴

| # | Question | Défaut proposé |
|---|---|---|
| 🔴 G1 | **Types de gardes réels** au CSCOM et leurs horaires ? | Jour 08:00–20:00, Nuit 20:00–08:00, Garde 24h 08:00–08:00, Astreinte (à domicile) |
| G2 | Quels services sont concernés par les gardes ? | Maternité, consultations, laboratoire |
| G3 | Une garde de nuit du 24 au 25 est rattachée à quelle journée pour les statistiques ? | Au **jour de début** (24) |
| G4 | Repos de sécurité obligatoire après une garde de nuit / 24h ? | 24 h après une garde 24h — avertissement, non bloquant |
| G5 | Le planning de garde est-il saisi **manuellement** ou faut-il une **génération automatique** (rotation équitable) ? | Manuel + duplication du mois précédent + détection des trous |
| G6 | Périodicité de publication du planning ? | Mensuel |
| G7 | Les employés en garde pointent-ils normalement au kiosque ? | Oui, sauf astreinte |
| G8 | Les échanges de garde entre collègues doivent-ils être tracés/validés ? | Oui, validation ADMIN |

## F. Rapports & PDF

| # | Question | Défaut proposé |
|---|---|---|
| 🔴 R1 | As-tu le **logo du CSCOM de Socoura** en fichier (PNG/SVG haute résolution) ? | À fournir — sinon en-tête typographique provisoire |
| R2 | **Mentions exactes de l'en-tête** des documents officiels ? (République du Mali, région, cercle, district sanitaire, ASACO, devise…) | À fournir |
| R3 | Faut-il un emplacement **signature + cachet** en bas des rapports ? Nom et titre du signataire ? | Oui : « Le Directeur Technique du Centre » |
| R4 | Numérotation officielle des documents (ex : `N° 042/CSCOM-S/2026`) ? | Oui, compteur annuel par type |
| R5 | Format papier ? | A4 portrait (paysage pour les tableaux mensuels) |
| R6 | Export Excel/CSV en plus du PDF ? | Oui |
| R7 | Les rapports doivent-ils être **archivés** dans l'app (historique des éditions) ? | Oui, avec traçabilité de qui a généré quoi |
| R8 | Un rapport doit-il partir **automatiquement** (ex : synthèse mensuelle sur Discord le 1er du mois) ? | Oui, embed récapitulatif mensuel |

## G. Alertes

| # | Question | Défaut proposé |
|---|---|---|
| A1 | Seuil « retards répétés » ? | 3 retards sur 30 jours glissants → alerte WARNING |
| A2 | Seuil « absences injustifiées » ? | 2 sur 30 jours → CRITICAL |
| A3 | Seuil « solde de congés bientôt épuisé » ? | ≤ 3 jours restants → INFO |
| A4 | Alerte « pointage incomplet » ? | Le lendemain 08:00 |
| A5 | Ces alertes partent-elles aussi sur Discord ? | Oui, sauf INFO |

## H. Données & organisation

| # | Question | Défaut proposé |
|---|---|---|
| 🔴 D1 | **Liste des services** du CSCOM ? | À fournir (ex : Direction, Consultations, Maternité, Laboratoire, Pharmacie, Hygiène/Assainissement, Administration) |
| 🔴 D2 | **Liste des postes/fonctions** ? | À fournir (Médecin, Infirmier, Sage-femme, Matrone, Technicien de labo, Gérant de pharmacie, Agent d'hygiène, Gardien, Secrétaire, Comptable…) |
| 🔴 D3 | Format du **matricule** ? Auto-généré ou saisi ? | `CSC-AAAA-NNN` auto-généré, modifiable |
| D4 | Effectif réel actuel ? | ~30 |
| D5 | Les données des employés existants sont-elles dans un fichier Excel à importer ? | Si oui, je prévois un import CSV/Excel guidé |
| D6 | Faut-il gérer les **stagiaires** différemment (pas de congés, pointage simplifié) ? | Oui : `contract_type = STAGE`, pas de solde de congés |
| D7 | Un employé peut-il appartenir à **plusieurs services** ? | Non — un service principal |
| D8 | Faut-il gérer les salaires / la paie ? | **Non** (hors périmètre) |

## I. Discord

| # | Question | Défaut proposé |
|---|---|---|
| W1 | Un seul webhook/salon ou 4 salons séparés (pointages, modifications, sécurité, connexions) ? | 4 salons, configurables |
| W2 | Les pointages sont-ils envoyés **un par un** ou **agrégés toutes les 30 min** ? (voir §6 : 200 messages/jour est ingérable) | Agrégés, sauf anomalies |
| W3 | Les noms des employés apparaissent-ils en clair sur Discord ? (question de confidentialité) | Oui pour les anomalies, initiales seulement pour les pointages normaux |
| W4 | Une mention `@here` sur les événements de sécurité ? | Oui, uniquement CRITICAL |

## J. Planning de livraison

| # | Question | Défaut proposé |
|---|---|---|
| P1 | Date cible de mise en service ? | À préciser |
| P2 | Ordre de livraison souhaité ? | Lot 1 : socle + employés + badges → Lot 2 : pointage kiosque → Lot 3 : congés/absences → Lot 4 : gardes → Lot 5 : rapports/PDF/stats → Lot 6 : sync Mongo + Discord → Lot 7 : packaging + installeur |
| P3 | Souhaites-tu une **démo intermédiaire** à la fin de chaque lot ? | Oui |
