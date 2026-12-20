# FastAPI + Vanilla HTML Uppy Dashboard Example

This example demonstrates a complete Python backend + browser-direct Uppy Dashboard upload workflow with **zero JavaScript build tooling**, reusing the exact same portable Assembly steps across all 5 Transloadit onboarding workflows and 4 storage targets:

- **Use cases (`TRANSLOADIT_RECIPE`):** `image` (default), `video`, `document` (PDF thumbnails), `audio` (MP3 + waveform), `ai-bgremove`
- **Storage targets (`TRANSLOADIT_STORAGE`):** `transloadit-storage` (zero-config default with owner-bound signed Smart CDN `307` redirects), `aws-s3` (`/s3/store` with `acl: "bucket-default"`), `cloudflare-r2` (`/cloudflare/store`), `google-cloud-storage` (`/google/store` with `acl: null`)

## Run locally (zero-config Transloadit Storage)

```bash
pip install -e . -r examples/fastapi_uppy/requirements.txt

TRANSLOADIT_KEY=your-auth-key \
TRANSLOADIT_SECRET=your-auth-secret \
TRANSLOADIT_WORKSPACE=your-workspace-slug \
TRANSLOADIT_DEMO_USER_ID=demo-user \
  uvicorn examples.fastapi_uppy.app:app --reload
```

Open `http://127.0.0.1:8000` and drop an image, video, PDF, or audio file into Uppy.

## Switch to Amazon S3 or Cloudflare R2

```bash
TRANSLOADIT_KEY=your-auth-key \
TRANSLOADIT_SECRET=your-auth-secret \
TRANSLOADIT_STORAGE=aws-s3 \
TRANSLOADIT_STORAGE_CREDENTIALS=MY_S3_CREDENTIALS \
TRANSLOADIT_DEMO_USER_ID=demo-user \
  uvicorn examples.fastapi_uppy.app:app --reload
```
