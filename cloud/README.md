# DLX Tray Cloud AI proxy

The service provides translation, document term extraction, and editorial checks for authorized team members.
It runs separately from the Windows desktop app.

## Run locally

From the repository root, build and start the Linux image with Docker:

```powershell
docker build -f cloud/Dockerfile -t dlx-cloud .
docker run --rm -p 127.0.0.1:8080:8080 -e PORT=8080 dlx-cloud
```

In a second terminal, `Invoke-RestMethod http://127.0.0.1:8080/health` should return
`{"status":"ok"}`. The health endpoint checks the process. Use `/health` on public
Cloud Run URLs because their frontend can intercept `/healthz`. Both paths work
for container-local probes. Interactive OpenAPI routes (`/docs`, `/redoc`, `/openapi.json`)
are disabled, and all responses send `Cache-Control: no-store`. The authenticated routes need the
credentials below and return 503 when either secret is absent. For a credential-free test of the
whole API, run `uv run --locked pytest tests/cloud --cov=dlx_cloud --cov-fail-under=85` from the
repository root.

## Configure and deploy the service

| Environment variable | Value |
| --- | --- |
| `DLX_CLOUD_TOKEN_PEPPER` | A random secret of at least 32 characters, shared by the service and token admin CLI. Changing it invalidates existing tokens. |
| `DLX_CLOUD_GEMINI_API_KEY` | API key for the Gemini Developer API. The key must have access to the configured model. |
| `DLX_CLOUD_FIRESTORE_PROJECT` | Google Cloud project ID. When omitted, Application Default Credentials supply the project. |
| `DLX_CLOUD_FIRESTORE_DATABASE` | Firestore Native mode database ID. Defaults to `(default)`. |
| `DLX_CLOUD_MODEL` | Defaults to `gemini-helium`. It replaces `DLX_CLOUD_MODEL_STANDARD` and `DLX_CLOUD_MODEL_DEEP`. |
| `DLX_CLOUD_CACHE_TTL_DAYS` | Defaults to 60 days. |
| `DLX_CLOUD_MAX_BODY_SIZE` | Maximum POST body size in bytes. Defaults to 524288. |
| `DLX_CLOUD_REQUESTS_PER_MINUTE` | Per-token sliding-window request limit within each Cloud Run instance. Defaults to 120. |

Provision a dedicated user-managed service account (never the default Compute Engine service
account), grant it Firestore data access on the target database plus `roles/secretmanager.secretAccessor`
bound individually to the two secrets, and deploy the deny-all `cloud/firestore.rules` ruleset so
Firebase client/mobile SDKs cannot read or write Firestore directly. Enable a Firestore TTL policy
for the `expires_at` field of the `translation_cache` collection group. The proxy treats expired
documents as misses while Firestore deletes them asynchronously.

Build from the repository root (`.gcloudignore` restricts the upload archive to the server build
inputs) and deploy by image digest with bounded scaling and concurrency:

```bash
gcloud run deploy dlx-cloud \
  --image "$IMAGE_DIGEST" \
  --region europe-central2 \
  --service-account "dlx-cloud-run@${PROJECT_ID}.iam.gserviceaccount.com" \
  --set-secrets "DLX_CLOUD_TOKEN_PEPPER=dlx-token-pepper:latest,DLX_CLOUD_GEMINI_API_KEY=dlx-gemini-api-key:latest" \
  --max-instances 5 \
  --concurrency 20 \
  --timeout 260 \
  --cpu 1 \
  --memory 512Mi \
  --allow-unauthenticated
```

## Administer tokens

From the public repository root on PowerShell, use an identity with Firestore access. Configure
the Firestore environment and load the same pepper securely into the environment before running
the commands below. Token administration needs no Gemini API key.

```powershell
$env:PYTHONPATH = "cloud"
uv run --locked python -m dlx_cloud.cli create "Seminar reader" --allow-deep-tier
uv run --locked python -m dlx_cloud.cli list
uv run --locked python -m dlx_cloud.cli usage <token_hash>
uv run --locked python -m dlx_cloud.cli rotate <token_hash>
uv run --locked python -m dlx_cloud.cli revoke <token_hash>
```

Use the hash returned by `list` in place of `<token_hash>`. The `create` command accepts
`--daily-limit`, `--monthly-limit` and `--expires-at` with a timezone-aware ISO 8601 timestamp.
`create` and `rotate` display the new bearer token once. Avoid recording their output in shell
transcripts or logs. Rotation revokes the old token atomically and carries its quota limits,
current usage, and expiration to the replacement.

## API

Send the personal token in the `Authorization: Bearer …` header of `/v1` requests.

- `GET /v1/me` returns token permissions and remaining daily and monthly quota units. Send
  `X-Cloud-Cache-Epoch: 1` to also receive `cache_epoch` in the JSON body. The epoch is always
  available in the successful response's `X-Cloud-Cache-Epoch` header.
- `POST /v1/translate` returns one result per input segment in input order. The
  `X-Cloud-Cache` header is `hit`, `mixed`, or `miss`. `X-Cloud-Cache-Epoch` identifies the
  proxy's prompt schema and model configuration, including on full cache hits.
- `POST /v1/extract-terms` with `X-DLX-Terms-Format: brief` accepts up to 45,000 sampled UTF-16
  units and returns a document brief and citation-form glossary candidates with part of speech and
  sense notes. Every valid token can use it. It uses low thinking by default and accepts
  `thinking_level: "medium"`. Requests without the header receive the v3.0 term fields. The proxy
  resamples legacy input above 45,000 units, up to the former 60,000-unit request limit.
- `POST /v1/translate` accepts the reviewed `document_brief` of up to 600 characters on each block.
  AI DOCX segments can set `hyperlink_markup: true` and include paired `<hl id="n">…</hl>`
  placeholders around link labels.
- `POST /v1/polish` accepts a translation block and its positional `drafts` array. It returns
  only indexed repairs with reasons. An empty `repairs` array keeps the entire draft.
  It uses medium thinking and charges standard quota units for source, draft, and
  forwarded context. The editorial check never uses a shared cache.

Update the proxy before using the expanded term review, AI DOCX links, or editorial checks
on the desktop.

All POST endpoints return `X-Quota-Daily-Remaining` and `X-Quota-Monthly-Remaining`
on success. Quotas reset at UTC day and month boundaries. Shared cache hits cost zero quota.
Each Gemini dispatch, including the single retry of a malformed response, reserves the larger of
a per-tier minimum (`500` UTF-16 units for `standard`, `1,500` for `deep`) and the combined UTF-16
units of the uncached segments plus forwarded context, style hint, brief and glossary entries.
On a partial hit, forwarded context includes the closest preceding source paragraphs and cached
source paragraphs between the first and last misses in that Gemini block.
The standard tier charges that amount. The deep tier multiplies it by 2.5 and rounds up per dispatch. New tokens
default to 900,000 units per UTC day and 1,800,000 per UTC month. Existing token limits and
current counters remain in effect. The model output ceiling is 32,768 tokens for standard and
65,536 for deep. Requests rejected before dispatch cost zero quota.

Gemini Interactions use `store=False`. Shared Firestore documents contain translated output,
notes, language and model-tier metadata, and timestamps under a SHA-256 key. The cache omits
caller identity and source fields. Pass 1 bypasses the shared cache. Pass 2 skips shared caching for
context-dependent segments with earlier source context or a document brief, and for notes with
forwarded preceding context, bridges, or a brief. The key includes the brief for eligible outputs.
Pass 2 also skips shared caching for DOCX segments carrying hyperlink placeholders.
The write filter rejects whole-source echoes, abnormal expansion, and substrings of 16 or more
characters from private inputs. It allows an exact source translation when the segment's glossary
explicitly maps the full source to itself. Desktop clients also cache locally.

See the [Gemini Interactions API](https://aistudio.google.com/docs/interactions-overview) and the
[Firestore TTL guide](https://docs.cloud.google.com/firestore/native/docs/ttl).
