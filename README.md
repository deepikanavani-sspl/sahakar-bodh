# Sahakar Saarthi Assistant (Python version)

A small chat page for Cloud Run in Mumbai (asia-south1). Python (Flask) on the server, one HTML page in the browser. No Node.

## Why the old version failed

Your screenshot shows two different failures on the service sspl-bot-3:

1. **"Build failed"**: Cloud Run could not even build the Node code. This usually means the deploy ran from a folder that was not the app's own folder (no package.json at the top), or the build service account lacked permission.
2. **"Container failed to start and listen on PORT=8080"**: the build worked, but the app stopped before it started listening. The Node app reads its settings file from your bucket (SETTINGS_GCS_URI) and checks the region at start-up, so a missing environment variable, a missing config.yaml, or no permission to read the bucket makes it quit, and Cloud Run reports that as a port problem.

The exact reason is in Cloud Run > sspl-bot-3 > Logs. The new version avoids both: it builds from a plain Dockerfile, and it contacts nothing at start-up, so it always starts. A wrong setting shows as a friendly message in the chat and an "ERROR Could not answer" line in the logs.

## The files

| File | What it is |
|---|---|
| main.py | The whole server: safety checks, search, Gemini calls, web routes |
| index.html | The chat page (HTML, CSS and JavaScript in one file) |
| guardrails.txt | The guardrail instructions from Step 4 of your setup guide. Edit and redeploy to change them |
| requirements.txt | The four Python packages it needs |
| Dockerfile | Tells Cloud Run how to build and start it on $PORT |

How a question is answered:
1. Money or transaction words, or a long number (account, phone, Aadhaar), get a fixed reply with no AI call.
2. Gemini turns the question and recent chat into one English search query, so Hindi or Marathi questions still find the English documents, and follow-ups like "and the deadline?" work.
3. RAG Engine searches your corpus (saarthi-all by default) for the 10 best passages.
4. Gemini answers from those passages only, following guardrails.txt, in the user's language, with a Sources line.

Chat memory is the last 10 messages, kept in the browser tab. A refresh starts a fresh chat.

## Before you deploy

- **Corpus:** the app searches one corpus. Use saarthi-all (Step 2 of the guide: one corpus with all five folders imported). To demo one topic, set CORPUS to that corpus's name instead, such as saarthi-security.
- **Model:** set MODEL to the exact Gemini Flash model ID that Vertex AI Studio lists for asia-south1. Google's model page says gemini-2.5-flash was due to retire on 20 October 2026, so check before using it. The default in the commands below, gemini-3.5-flash, is a guess until you see it in the Mumbai list.
- **Your words:** replace the [square brackets] in guardrails.txt (for example your SSPL contact).

## Deploy (Cloud Shell, about 10 minutes)

1. Open console.cloud.google.com with project sspl-bot selected, and click the Cloud Shell icon (>_).
2. In Cloud Shell's More menu (three dots), choose Upload and upload sahakar-saarthi-python.zip.
3. Paste these lines. Change MODEL and CORPUS if needed.

```
unzip -o sahakar-saarthi-python.zip
cd sahakar-saarthi-python
gcloud config set project sspl-bot
gcloud services enable aiplatform.googleapis.com run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com
PROJECT_NUMBER=$(gcloud projects describe sspl-bot --format='value(projectNumber)')
gcloud projects add-iam-policy-binding sspl-bot \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/aiplatform.user"
gcloud run deploy sspl-bot-3 --source . --region asia-south1 \
  --allow-unauthenticated --memory 512Mi --max-instances 3 \
  --set-env-vars GOOGLE_CLOUD_PROJECT=sspl-bot,CORPUS=saarthi-all,MODEL=gemini-3.5-flash
```

Answer Y if it asks to create a repository. It ends with a Service URL: that is your chat link. Anyone with the link can chat.

The add-iam-policy-binding line gives the app's service account the Vertex AI User role, which is the only role it needs (no bucket or BigQuery roles any more).

**If the build fails again**, give the same service account the Cloud Run Builder role, then run the deploy line again:

```
gcloud projects add-iam-policy-binding sspl-bot \
  --member="serviceAccount:${PROJECT_NUMBER}-compute@developer.gserviceaccount.com" \
  --role="roles/run.builder"
```

## Check it

Open the link and run the test table from Step 5 of your guide. If you get "Sorry, something went wrong", open Cloud Run > sspl-bot-3 > Logs and look for the line starting "ERROR Could not answer". The usual ones:

| Log says | Fix |
|---|---|
| 403 or Permission denied | Run the Vertex AI User line above, wait a minute, try again |
| No RAG corpus named 'saarthi-all' | Create that corpus in RAG Engine (asia-south1), or set CORPUS to a name the log lists |
| 404 for .../models/... | That model isn't offered in Mumbai. Set MODEL to one Studio lists for asia-south1 |

To change a setting without rebuilding: `gcloud run services update sspl-bot-3 --region asia-south1 --update-env-vars MODEL=...`

## Run it on your own computer (optional)

```
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
gcloud auth application-default login
GOOGLE_CLOUD_PROJECT=sspl-bot python main.py
```
Then open http://localhost:8080.

## Optional extras, left out to keep it simple

- **Usage log in BigQuery:** add a few lines after each answer to write a row with google-cloud-bigquery.
- **Settings file in the bucket:** today the settings are environment variables and guardrails.txt, changed with one gcloud command or a redeploy.
- **Topic routing across the five corpora:** one saarthi-all corpus does the same job with less code.
- **Sign-in for named people only:** deploy with --no-allow-unauthenticated and turn on Identity-Aware Proxy.

## Logo
Save the official SSPL logo next to `main.py` as `logo.png` (or `logo.svg` / `logo.jpg`) before you deploy. The page shows it in the header and as the browser tab icon. Without it, the header shows an orange "SSPL" badge.
