# Wolof Transcriber

Application de transcription audio en wolof basée sur Whisper, avec une interface web React et plusieurs backends d'inférence (local, Groq, Hugging Face, AWS et GPU Kaggle).

## Fonctionnalités

- Import de fichiers audio et vidéo : MP3, WAV, M4A, OGG, FLAC, WebM, MP4, AAC et WMA
- Enregistrement audio depuis le navigateur
- Transcription en wolof avec segments horodatés
- Lecture audio synchronisée avec les segments
- Recherche et correction manuelle du texte
- Export en TXT, JSON, PDF, SRT et VTT
- Traduction wolof vers le français avec NLLB
- Thème sombre/clair et raccourcis clavier
- Traitement asynchrone des fichiers longs via S3, SQS, DynamoDB et Kaggle GPU

## Architecture

```text
Frontend React/Vite
        |
        +--> API batch AWS : upload -> S3 -> SQS -> worker -> DynamoDB/S3
        |                                      |
        |                                      +--> CPU local pour les fichiers courts
        |                                      +--> Kaggle GPU pour les fichiers longs
        |
        +--> Backend FastAPI local (/api/transcribe, /api/translate)
                         |
                         +--> Whisper local, Groq ou Hugging Face
```

Le projet contient également une interface Hugging Face Spaces (`hf-space/`) et des scripts de fine-tuning dans `fine-tuning/`.

## Prérequis

- Python 3.10 ou supérieur
- Node.js 18 ou supérieur
- FFmpeg
- Une clé Groq, Hugging Face ou un modèle local selon le mode choisi

### Installer FFmpeg

Ubuntu/Debian :

```bash
sudo apt-get update
sudo apt-get install ffmpeg
```

macOS :

```bash
brew install ffmpeg
```

Windows :

```powershell
winget install Gyan.FFmpeg.Shared
```

## Installation locale

### Backend FastAPI

```bash
cd backend
python -m venv .venv

# Linux/macOS
source .venv/bin/activate

# Windows PowerShell
# .venv\Scripts\Activate.ps1

pip install -r requirements_local.txt
cp .env.example .env
uvicorn app:app --reload --host 0.0.0.0 --port 8000
```

Le backend est alors disponible sur `http://localhost:8000`.

### Frontend React

```bash
cd frontend
npm install
printf "VITE_API_URL=http://localhost:8000/api/" > .env
npm run dev
```

L'interface est disponible sur `http://localhost:5173`.

> Le frontend actuel utilise l'API batch asynchrone (`/upload`, `/status/:id`, `/result/:id`). Pour un déploiement AWS, définissez `VITE_API_URL` avec l'URL de cette API, en conservant le `/` final. Le backend FastAPI local expose en parallèle `/api/transcribe`, `/api/translate` et `/api/health`.

### Démarrage Windows

Les scripts `setup.bat` et `start.bat` automatisent l'installation et le lancement. Pour une installation Python fiable, utilisez `backend/requirements_local.txt` si `backend/requirements.txt` n'est pas présent.

## Configuration du backend

Copiez `backend/.env.example` vers `backend/.env`, puis adaptez les variables :

| Variable | Description |
| --- | --- |
| `WHISPER_MODEL` | Modèle Whisper local (`tiny`, `base`, `small`, `medium` ou `large-v3`) |
| `GROQ_API_KEY` | Clé API Groq pour l'inférence/correction distante |
| `USE_GROQ_WHISPER` | Active Groq si la valeur est `true` |
| `CUSTOM_MODEL_PATH` | Chemin vers un modèle ou adaptateur fine-tuné |
| `HF_MODEL_ID` | Identifiant du modèle sur Hugging Face |
| `HF_API_TOKEN` | Token Hugging Face, si nécessaire |
| `WOLOF_API_URL` | Endpoint d'un service d'inférence wolof externe |

Le backend choisit l'ordre suivant : endpoint wolof externe, modèle Hugging Face, Groq, puis modèle local. Les clés API ne doivent jamais être commit dans Git.

## API FastAPI locale

### `POST /api/transcribe`

Envoie un fichier multipart dans le champ `file`.

```bash
curl -X POST http://localhost:8000/api/transcribe \
  -F "file=@audio.wav"
```

Réponse :

```json
{
  "success": true,
  "text": "Transcription en wolof...",
  "language": "wo",
  "duration": 12.4,
  "segments": [
    { "start": 0.0, "end": 3.2, "text": "..." }
  ]
}
```

Autres endpoints :

- `POST /api/translate` : traduit un texte avec NLLB
- `GET /api/health` : vérifie l'état du service
- `WebSocket /ws/transcribe` : transcription avec événements de progression

## Déploiement AWS batch

L'architecture de production située dans `deploy-sqs-worker/` utilise :

1. Une API Lambda pour créer le job et générer une URL S3 présignée
2. S3 pour stocker l'audio envoyé
3. SQS pour mettre les jobs en file
4. Un worker Docker pour transcrire et traduire
5. DynamoDB pour suivre le statut
6. S3 pour stocker le résultat JSON
7. Kaggle GPU pour accélérer les fichiers de plus de deux minutes

Les scripts de déploiement sont regroupés dans :

- `deploy-sqs-worker/` : architecture batch recommandée
- `deploy-lambda/` : exécution directe avec Lambda container
- `deploy-fargate/` : variante ECS/Fargate
- `deploy-kaggle/` : kernel GPU et intégration Kaggle

Consultez `NOTES_DEPLOIEMENT_AWS.md` et les scripts de chaque dossier avant tout déploiement. Les ressources AWS peuvent générer des coûts selon l'usage et la configuration.

## Fine-tuning

Le dossier `fine-tuning/` contient les notebooks et scripts pour :

- préparer les datasets wolof ;
- fine-tuner Whisper avec LoRA ;
- convertir et publier le modèle ;
- exécuter l'entraînement sur Colab, Kaggle ou AWS.

Voir notamment `fine-tuning/DATASETS_WOLOF.md` et `fine-tuning/whisper_wolof_MEGA_finetune.ipynb`.

## Structure du projet

```text
backend/          API FastAPI et inférence locale
frontend/         Interface React/Vite
deploy-sqs-worker/ API Lambda et worker batch SQS
deploy-lambda/    Déploiement Lambda avec conteneur
deploy-fargate/   Déploiement ECS/Fargate
deploy-kaggle/    Intégration GPU Kaggle
hf-space/         Démo Hugging Face Spaces
fine-tuning/      Entraînement et préparation des modèles
```

## Licence

Aucune licence open source n'est actuellement déclarée dans le dépôt. Ajoutez un fichier `LICENSE` avant toute redistribution publique du code ou des modèles.
