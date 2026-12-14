# Partitions

Bibliothèque de partitions auto-hébergée (PDF et images) pour chantres et chorales : indexation automatique du
dossier du NAS, recherche plein texte tolérante, fiches éditables, aperçu, et préparation des **dossiers de messe**.

- **Indexation incrémentale** du dossier (scrutation périodique + bouton « Réindexer ») : texte de chaque page,
  OCR (Tesseract latin + français) des pages scannées et des images, miniature de la 1re page.
  Un fichier déplacé ou renommé est reconnu par son empreinte et **garde ses métadonnées**.
- **Métadonnées éditables** : titre, incipit, compositeur, type (Introït, Kyrie, Alléluia, Offertoire, Communion,
  chant d'assemblée…), temps liturgique, langue, source (Liber Usualis, Graduale…), cote, notes.
  Listes de suggestions + valeurs libres. Filtre « À cataloguer » pour les fichiers sans type.
- **Recherche** plein texte (SQLite FTS5) insensible à la casse et aux accents, ligatures latines (æ, œ) et graphies
  i/j, u/v confondues (`iesu` trouve « Jesu ») ; recherche par préfixe ; `"expression exacte"` ;
  filtres type / temps / langue / source ; indication des **pages** où le terme apparaît dans un recueil.
- **Aperçu** page par page (rendu serveur, fonctionne sur tablette), ouverture du PDF à la page voulue,
  téléchargement du fichier ou d'une seule page.
- **Dossier de messe** : pièces ajoutées depuis la fiche (avec plage de pages pour les recueils), libellé,
  réordonnancement, tri automatique dans l'ordre de la messe, puis export :
  - **PDF fusionné** avec signets numérotés (`01 - Introït - Ad te levavi`) ;
  - **copie** dans un dossier du NAS : `<export>/2026-11-29 - 1er dimanche de l'Avent/01 - Introït - Ad te levavi.pdf`.

Le dossier des partitions est monté **en lecture seule** : l'application ne modifie jamais vos fichiers.
Les métadonnées sont dans la base SQLite (`data/partitions.db`).

## Synology (Container Manager, DSM 7.2)

1. Créer `/volume1/docker/partitions` et y copier le dépôt (File Station ou `git clone` en SSH), ainsi qu'un
   sous-dossier vide `data`.
2. Relever l'UID de l'utilisateur DSM : `id <utilisateur>` en SSH (ex. `uid=1026 gid=100(users)`).
   Lui donner : **lecture** sur le dossier des partitions, **écriture** sur `docker/partitions/data`
   et sur le dossier d'export (s'il est utilisé).
3. Ouvrir `compose.synology.yml`, ajuster `user:`, les chemins des volumes (`/volume1/Partitions`,
   `/volume1/Partitions-Messes`) et `PARTITIONS_PASSWORD`, puis l'enregistrer sous `compose.yaml`.
4. Container Manager → Projet → Créer : chemin `/volume1/docker/partitions`, « Utiliser le compose.yaml existant ».
   Le premier lancement construit l'image (quelques minutes).
5. Accès local : `http://<nas>:8090`. Le premier passage indexe tout le dossier (l'OCR est le plus long :
   compter de quelques secondes à une minute par page scannée sur un NAS modeste).
6. HTTPS (facultatif) : Panneau de configuration → Portail de connexion → Avancé → Proxy inversé ;
   source `HTTPS` `partitions.<domaine>` port 443 → destination `HTTP` `localhost` port 8090.

Mise à jour : remplacer les fichiers du dossier, puis Projet → Action → Construire, et redémarrer.
La base est conservée dans `data/`.

## Configuration

| Variable | Défaut | Rôle |
|---|---|---|
| `PARTITIONS_PASSWORD` | *(vide)* | Active l'authentification HTTP Basic. **À définir dès que le service est joignable par d'autres machines.** |
| `PARTITIONS_USER` | `admin` | Identifiant HTTP Basic. |
| `PARTITIONS_LIBRARY_DIR` | `/library` | Dossier des partitions (lecture seule). |
| `PARTITIONS_DATA_DIR` | `/data` | Base SQLite, miniatures, cache des pages rendues. |
| `PARTITIONS_EXPORT_DIR` | *(vide)* | Dossier cible de « Copier vers le NAS » ; vide = fonction masquée. |
| `PARTITIONS_SCAN_INTERVAL` | `300` | Secondes entre deux analyses du dossier (`0` = seulement à la demande). |
| `PARTITIONS_OCR` | `true` | OCR des pages sans texte et des images. |
| `PARTITIONS_OCR_LANG` | `lat+fra` | Langues Tesseract. |
| `PARTITIONS_OCR_MAX_PAGES` | `30` | Pages OCR maximum par document (gros recueils scannés). |
| `PARTITIONS_MAX_FILE_MB` | `500` | Taille maximale d'un fichier indexé. |

Fichiers pris en charge : `.pdf`, `.png`, `.jpg`, `.jpeg`, `.tif`, `.tiff`, `.webp`. Les dossiers cachés et
les dossiers techniques Synology (`@eaDir`, `#recycle`, `#snapshot`) sont ignorés.

Limites connues :
- l'OCR d'un texte latin placé sous des neumes est partiel ; renseigner titre et incipit reste la source fiable ;
- la surveillance se fait par scrutation (intervalle réglable), pas par notifications système, qui sont peu fiables
  pour les fichiers déposés par SMB ou Synology Drive sur un volume monté dans Docker.

## Sécurité

- aucun shell : Tesseract est appelé directement (`pytesseract`), aucune option utilisateur transmise ;
- chemins confinés : les documents sont désignés par identifiant ; tout chemin est résolu et vérifié sous la racine
  (`..`, chemins absolus et liens symboliques sortants refusés) ; noms de fichiers d'export assainis ;
- recherche : la requête est reconstruite mot à mot, aucune syntaxe FTS5 brute n'est transmise à SQLite ;
- protection CSRF (en-tête `X-Requested-With` obligatoire sur toute requête non GET) ;
- CSP stricte sans script ni style en ligne, anti-iframe, `nosniff`, `no-referrer` ;
- conteneur non root, système de fichiers en lecture seule, bibliothèque montée `:ro`, capacités retirées,
  `no-new-privileges` ; authentification HTTP Basic optionnelle (comparaison à temps constant).

## Développement

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt     # tesseract-ocr (+ lat, fra) facultatif pour le test OCR
pytest
python scripts/mesure_memoire.py --docs 1000   # RSS pendant l'indexation de PDF synthétiques
PARTITIONS_LIBRARY_DIR=./exemples PARTITIONS_DATA_DIR=./data PARTITIONS_EXPORT_DIR=./export \
  python -m partitions.main             # http://localhost:8000
```

Structure : `partitions/main.py` (API), `db.py` (SQLite + FTS5), `indexer.py` (scrutation), `files.py`
(extraction, OCR, rendu, confinement), `export.py` (dossiers de messe), `liturgy.py` (vocabulaires),
`textnorm.py` (normalisation de recherche), `static/` (interface sans build).
