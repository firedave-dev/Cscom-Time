# Fabriquer l'exécutable et l'installeur

---

## En un mot

```powershell
.\build\build.ps1
```

Le script enchaîne tout : vérifications, tests, PyInstaller, Inno Setup. Il
s'arrête au premier problème avec un message explicite. Le résultat est
`build\output\CSCOM-Socoura-Setup-1.0.0.exe`.

Le reste de ce document explique ce qui se passe et comment intervenir quand
quelque chose cloche.

---

## 1. Installer Inno Setup — une seule fois

PyInstaller produit un **dossier**, pas un installeur. Inno Setup transforme ce
dossier en un `.exe` d'installation Windows classique.

**Télécharger** : <https://jrsoftware.org/isdl.php> → « Inno Setup 6.x.x »
(fichier `innosetup-6.x.x.exe`, environ 6 Mo, gratuit).

À l'installation, laisser toutes les options par défaut. Le compilateur se
retrouve dans `C:\Program Files (x86)\Inno Setup 6\ISCC.exe` — c'est ce chemin
que `build.ps1` cherche.

> Sans Inno Setup, `build.ps1` produit quand même l'exécutable et vous prévient
> qu'il n'a pas pu fabriquer l'installeur. Le dossier
> `build\dist\CSCOM Socoura\` reste utilisable en le copiant à la main.

---

## 2. Ce que fait chaque étape

### PyInstaller — `build\cscom.spec`

Rassemble Python, PyQt6, OpenCV, les modèles ONNX et le code en un dossier
autonome. La machine du centre n'a **pas besoin de Python installé**.

Deux choix méritent d'être connus :

**Mode `--onedir`, pas `--onefile`.** Un `--onefile` se décompresse
intégralement dans un dossier temporaire à *chaque* lancement : trois à cinq
secondes de plus au démarrage, tous les jours. Sur un poste de pointage allumé
le matin, `--onedir` est le bon compromis, au prix d'un dossier au lieu d'un
fichier unique.

**Les modèles de reconnaissance faciale sont embarqués** (39 Mo). C'est ce qui
permet à l'application de fonctionner sans jamais rien télécharger — l'exigence
« 100 % hors ligne » du cahier des charges. Le script de construction vérifie
leur présence et refuse de continuer s'ils manquent : un installeur sans
modèles produirait un kiosque incapable de reconnaître qui que ce soit.

Taille attendue : **environ 320 Mo** pour le dossier, **environ 130 Mo** pour
l'installeur compressé.

### Inno Setup — `build\installer.iss`

Fabrique le programme d'installation. Trois points de conception :

**Les données vivent hors de `Program Files`.** L'installeur crée
`C:\ProgramData\CSCOM\` avec les droits d'écriture pour tous les utilisateurs.
Mettre la base dans le dossier du programme la ferait remplacer à chaque mise à
jour — autrement dit, perdre les pointages au premier correctif.

**La désinstallation ne touche jamais aux données.** Elle le dit d'ailleurs
explicitement à l'écran, parce que tout le monde croit le contraire. Un centre
qui désinstalle pour réinstaller retrouve son historique intact.

**Le lancement au démarrage passe par le dossier Démarrage**, pas par une clé
de registre `Run`. Les antivirus bloquent souvent la seconde méthode, en
silence. La case est décochée par défaut : elle ne sert qu'au poste de
pointage.

---

## 3. Installer sur le poste du centre

1. Copier `CSCOM-Socoura-Setup-1.1.0.exe` sur une clé USB.
2. Sur le poste : clic droit → **Exécuter en tant qu'administrateur**.
   Les droits sont nécessaires pour écrire dans `Program Files` et créer les
   dossiers de données accessibles à toutes les sessions Windows.
3. Sur le **poste de pointage uniquement**, cocher
   « Lancer automatiquement au démarrage de l'ordinateur ».
4. Au premier lancement, saisir l'**adresse de la base centrale** et le
   **code d'activation** fournis par `tools\seed_mongo.py`. Dans
   l'application livrée, les deux sont obligatoires : c'est le rattachement
   qui apporte les comptes, et sans lui deux postes du même centre ne se
   reconnaîtraient pas. Une connexion internet n'est nécessaire que pour
   cette étape ; ensuite le poste fonctionne hors ligne indéfiniment.
5. Se connecter avec les identifiants du centre — les mêmes sur tous les
   postes. Il n'y a plus rien à noter au premier lancement.

---

## 4. Mettre à jour une installation existante

Relancer simplement le nouvel installeur par-dessus l'ancien. Il remplace les
binaires et laisse les données intactes. Les migrations de base s'appliquent
toutes seules au premier démarrage, après une sauvegarde automatique.

**Fermer l'application avant.** L'installeur refuse de continuer si elle
tourne — le remplacement des fichiers échouerait à mi-chemin et laisserait une
installation cassée. Ce contrôle repose sur un verrou nommé
`CscomSocouraRunning`, posé par `config/single_instance.py` ; les deux noms
doivent rester identiques.

---

## 5. Quand ça ne marche pas

| Symptôme | Cause et remède |
|---|---|
| « Inno Setup 6 introuvable » | Pas installé, ou installé ailleurs. Voir §1. |
| « Modèle manquant » | `assets\models\` est vide. Les deux fichiers ONNX viennent du dépôt OpenCV Zoo ; sans eux, pas de reconnaissance faciale. |
| « Absent de l'application produite » | Le fichier existe dans les sources mais `build\cscom.spec` ne le copie pas : ajouter l'entrée manquante à `datas`. Ce contrôle inspecte le dossier **produit**, pas les sources — c'est ainsi que l'animation de démarrage, absente de la version 1.0.0 livrée, a été rattrapée. |
| « Jeton inattendu » en lançant `build.ps1` | Le fichier a perdu sa marque d'ordre d'octets (BOM). Windows PowerShell 5.1 le relit alors en ANSI et les accents cassent les chaînes. Le réenregistrer en « UTF-8 avec BOM ». |
| Le poste refuse de s'installer sans code | C'est voulu depuis la 1.1.0. Réémettre un code : `python tools\seed_mongo.py --codes`. |
| Mots de passe des comptes perdus | Ils ne sont stockés que hachés, donc irrécupérables. Les réémettre : `python tools\seed_mongo.py --mots-de-passe`. Les postes déjà installés adoptent les nouveaux à leur prochaine synchronisation. |
| Les tests échouent | La construction s'arrête volontairement. Corriger d'abord : livrer un installeur dont les tests échouent, c'est livrer un problème. |
| L'antivirus met l'exe en quarantaine | Fréquent avec PyInstaller non signé. Ajouter une exception, ou signer l'exécutable (voir §6). |
| « CSCOM Socoura est actuellement ouvert » | Fermer l'application, y compris dans la zone de notification. |
| L'application ne démarre pas après installation | Lancer `CSCOM Socoura.exe` depuis une invite de commandes : les erreurs de démarrage s'affichent alors. |

---

## 6. Signature de code — optionnel

Un exécutable non signé déclenche l'avertissement « Éditeur inconnu » de
Windows SmartScreen, et certains antivirus le mettent en quarantaine.

Un certificat de signature de code coûte de 200 à 400 € par an. Pour une
application distribuée à deux postes par clé USB, ce n'est probablement pas
justifié — mais si vous en obtenez un un jour :

```powershell
signtool sign /f certificat.pfx /p MOTDEPASSE /tr http://timestamp.digicert.com `
    /td sha256 /fd sha256 "build\output\CSCOM-Socoura-Setup-1.0.0.exe"
```

L'horodatage (`/tr`) est important : sans lui, la signature devient invalide à
l'expiration du certificat, même pour les copies déjà distribuées.

---

## 7. Changer le numéro de version

Trois endroits, à garder d'accord :

| Fichier | Ligne |
|---|---|
| `src/cscom/constants.py` | `APP_VERSION = "1.0.0"` |
| `build/installer.iss` | `#define AppVersion "1.0.0"` |
| `build/version_info.txt` | `filevers` et `prodvers` |

Le numéro apparaît dans le pied de page des PDF, dans les propriétés de
l'exécutable, et dans la liste « Applications installées » de Windows.
