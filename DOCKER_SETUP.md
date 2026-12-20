# Docker Setup Guide

Run Wavefront on one machine with Docker Compose. [`docker-compose.sample.yml`](docker-compose.sample.yml) uses the public images on GitHub Container Registry, so nothing is built and no cloud account is needed.

This setup is for evaluation and local use. For production, use the [Helm chart](wavefront/charts/wavefront/README.md). To work on Wavefront's own code, use [`dev-start.sh`](README.md#local-development-setup).

> [!WARNING]
>
> - This project is under active development and APIs may change without notice. Please check the [platform docs](https://wavefront.rootflo.ai) for the latest information.
> - The platform is not in the GA state, and there are unimplemented features. See [ROADMAP.md](ROADMAP.md) for what's available and what's missing.

## Quick start

You need Docker Compose 2.24 or later, about 4 GB of free memory for Docker and 10 GB of free disk space. The images are built for amd64. ARM machines, such as Apple Silicon Macs, emulate it and run slower.

1. Get the repository:

   ```bash
   git clone https://github.com/rootflo/wavefront.git
   cd wavefront
   ```

2. Create a `.env` file with generated passwords. Do this **once**: the database and stored credentials depend on these values, so don't regenerate them later.

   ```bash
   cat > .env <<END
   ADMIN_EMAIL=admin@example.com
   CONSOLE_PASSWORD=$(openssl rand -hex 12)
   FLOWARE_PASSWORD=$(openssl rand -hex 12)
   POSTGRES_PASSWORD=$(openssl rand -hex 24)
   PASSTHROUGH_SECRET=$(openssl rand -hex 32)
   LOCALSTACK_KEY_MATERIAL=$(openssl rand -base64 32)
   END
   ```

3. Start everything, and wait until it is ready. The first start downloads the images and takes several minutes.

   ```bash
   docker compose -f docker-compose.sample.yml up -d --wait
   ```

4. Open <http://localhost:3000> and sign in with `ADMIN_EMAIL` and `CONSOLE_PASSWORD` from your `.env` file.

The console already lists an app called `floware`. Follow the [Quickstart](https://wavefront.rootflo.ai/wavefront/quickstart) to create a model, an agent and a workflow.

To type less in the commands below, add this line to `.env` and leave out `-f docker-compose.sample.yml`:

```bash
COMPOSE_FILE=docker-compose.sample.yml
```

## Services

| Service | Address | Description |
|---------|---------|-------------|
| `web` | http://localhost:3000 | The console UI |
| `floconsole` | http://localhost:8002 | Console API: users, apps and the proxy to each app |
| `floware` | http://localhost:8001 | App server: agents, workflows, chatbots, datasources |
| `celery_worker` | – | Runs background agent and workflow executions |
| `postgres` | – | PostgreSQL with pgvector, holding both databases |
| `redis` | – | Cache, sessions and the background queue |
| `localstack` | – | Stands in for S3, SQS and KMS |

Ports are published on `localhost` only. Services without an address are reachable only from the other containers.

### Optional services

Add a profile to turn these on:

| Profile | Services | Notes |
|---------|----------|-------|
| `knowledge-base` | `rag_ingestion`, `inference_app` | Returns made-up embeddings by default, so search results mean nothing. See [Knowledge bases](#knowledge-bases) |
| `voice` | `call_processing` on port 8004 | Phone calls need `CALL_PROCESSING_PUBLIC_URL` |
| `tracing` | `jaeger` on port 16686 | See [Tracing](#tracing) |

```bash
docker compose -f docker-compose.sample.yml --profile voice up -d --wait
```

[Functions](https://wavefront.rootflo.ai/wavefront/functions) also need a `flo-hermes` sandbox, which is not included. Set `HERMES_URL` if you run one.

## Settings

Set these in `.env`, then run `up -d` again.

| Variable | Default | Description |
|----------|---------|-------------|
| `WAVEFRONT_VERSION` | `1.1.20` | Image version |
| `ADMIN_EMAIL` | `admin@example.com` | First console user and first floware user |
| `CONSOLE_PASSWORD` | required | Password of the first console user |
| `FLOWARE_PASSWORD` | required | Password of the first floware user |
| `POSTGRES_PASSWORD` | required | Letters and digits only, as it becomes part of a URL |
| `PASSTHROUGH_SECRET` | required | Shared by the services to trust each other |
| `LOCALSTACK_KEY_MATERIAL` | required | 32 random bytes, base64-encoded. Encrypts data the app encrypts |
| `GUARDRAILS_ENABLED` | `false` | Turn on guardrails |
| `GUARDRAILS_SPACY_MODEL_URL` | – | spaCy model archive, needed to detect personal data, e.g. `https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0.tar.gz` |
| `DATASOURCE_AUDIT_ENABLED_FLAG` | `false` | Turn on the [audit trail](https://wavefront.rootflo.ai/wavefront/audit-trail) |
| `HERMES_URL` | – | A `flo-hermes` function sandbox |
| `CALL_PROCESSING_PUBLIC_URL` | `http://localhost:8004` | How telephony providers and browsers reach `call_processing` |
| `WEBRTC_ICE_SERVERS` | a public STUN server | STUN/TURN URLs for browser voice sessions |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | – | Where to send traces and metrics |
| `REDIS_MAXMEMORY` | `2gb` | Redis memory limit |
| `REDIS_MAXMEMORY_CLIENTS` | `5%` | Limit on Redis client output buffers |

The admin email and passwords are read on the first start only. Change them in the console after that.

[Environment and configuration](https://wavefront.rootflo.ai/operations/environment) describes the other variables. Add them to the service's `environment` in the Compose file.

### Knowledge bases

For real embeddings, store the CLIP, DINOv3 and BGE-M3 models where the container can read them, and set in `.env`:

```bash
INFERENCE_MOCK_MODELS=false
CLIP_VIT_BASE_PATCH32_MODEL_URI=...
DINOV3_VITL16_HF_MODEL_URI=...
BGE_M3_MODEL_URI=...
```

Each is an `s3://` folder, or a path in a volume you mount into `inference_app`. All three models together need roughly 4–5 GB of memory.

### Tracing

Set `OTEL_EXPORTER_OTLP_ENDPOINT=http://jaeger:4317` in `.env`, then:

```bash
docker compose -f docker-compose.sample.yml --profile tracing up -d
```

Traces of `floware` and the background worker appear at <http://localhost:16686>. Jaeger has no login and the traces contain user ids, so don't expose it. To use another backend, point the variable at any OTLP endpoint that accepts gRPC, such as your own [OpenTelemetry Collector](https://opentelemetry.io/docs/collector/). The [OpenTelemetry guide](OPENTELEMETRY_ARCHITECTURE_GUIDE.md) describes what is recorded.

### Use a real cloud account

The sample uses LocalStack, so links to stored files don't open in a browser. To use AWS, Google Cloud or Azure instead, edit the Compose file:

1. In `x-cloud`, set `CLOUD_PROVIDER` and `CLOUD_REGION`, and remove `AWS_ENDPOINT_URL` and the `test` credentials. Provide real ones in the way your cloud's SDK expects.
2. In `x-floware`, set `APPLICATION_BUCKET`, `KMS_SIGNING_KEY` and `KMS_ENCRYPTION_KEY`. Give `floconsole` a `KMS_SIGNING_KEY` of its own.
3. Set `RAG_QUEUE` on `floware` and `rag_ingestion`.
4. Remove the `localstack` service and every `depends_on` entry for it.

Google Cloud and Azure need a few more variables. The Helm chart's [production guide](wavefront/charts/wavefront/README.md#production) lists the keys to create and the permissions they need.

> [!NOTE]
> Older versions of the sample used other names, such as `AWS_KMS_ARN` and `GCP_PROJECT_ID`. Current images ignore them: see [ENV_MIGRATION.md](wavefront/server/ENV_MIGRATION.md) for the new names.

## Common operations

```bash
export COMPOSE_FILE=docker-compose.sample.yml

docker compose ps                          # state of each service
docker compose logs -f floware             # follow one service's log
docker compose restart floware
docker compose down                        # stop, and keep the data
docker compose exec postgres psql -U postgres -d floware
docker compose exec redis redis-cli
```

**Upgrade:** set `WAVEFRONT_VERSION` in `.env`, then run `docker compose pull` and `docker compose up -d --wait`. The database is migrated on start, and going back to an older version does not undo that, so back it up first.

**Delete everything,** including all data: `docker compose down -v`.

## Troubleshooting

| Symptom | What to do |
|---------|------------|
| `set it in .env, see DOCKER_SETUP.md` | `.env` is missing or incomplete: see step 2 of the quick start |
| A service isn't healthy | Read its log. On ARM machines the first start can take longer than the health check allows; run `up -d` again |
| `port is already allocated` | Something else uses the port, often `dev-start.sh`. Stop it |
| The console loads but sign-in fails | The browser must reach http://localhost:8002. Check `docker compose ps floconsole` |
| `password authentication failed` | `.env` was regenerated after the database was created. Restore the old `POSTGRES_PASSWORD` |
| `input/output error`, or downloads that fail | The disk is probably full |
| `OOM command not allowed` | Redis is full. Raise `REDIS_MAXMEMORY`, or find what filled it with `redis-cli --bigkeys` |
| A `429` from the inference endpoints | The background queue is full. Check its length with `docker compose exec redis redis-cli llen '{celery}'` (the braces and quotes are part of the name), then add workers with `up -d --scale celery_worker=3` |
