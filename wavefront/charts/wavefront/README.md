# Wavefront Helm chart

Installs [Wavefront](https://github.com/rootflo/wavefront), the open-source Agent Factory for building, governing and running enterprise AI agents, on Kubernetes.

With no configuration you get a self-contained evaluation setup. For production, point the chart at managed PostgreSQL, Redis and cloud services: see [Production](#production).

## Requirements

- Kubernetes 1.25 or later, with **amd64** nodes (the images are not built for arm64)
- Helm 3.8 or later
- For the evaluation setup: a default StorageClass, and about 4 GiB of free memory and 10 GiB of disk for images

## Quick start

```bash
helm install wavefront oci://ghcr.io/rootflo/charts/wavefront \
  --namespace wavefront --create-namespace
```

Wait until every pod is ready, which takes a few minutes the first time:

```bash
kubectl -n wavefront get pods -w
```

The browser talks to both the console and its API, so forward both and keep them running:

```bash
kubectl -n wavefront port-forward svc/wavefront-web 3000:3000
kubectl -n wavefront port-forward svc/wavefront-floconsole 8002:8002
```

Open <http://localhost:3000> and sign in as `admin@example.com` with the password from:

```bash
kubectl -n wavefront get secret wavefront -o jsonpath='{.data.console-admin-password}' | base64 -d; echo
```

The console already lists an app called `floware`, the app server this chart installed. To run an agent, add an API key for an LLM provider in the console first.

To check that the services respond:

```bash
helm test wavefront -n wavefront
```

### Limits of the evaluation setup

PostgreSQL, Redis and LocalStack each run as a single pod, without backups or failover. LocalStack stands in for S3, SQS and KMS and has no real access control. Links to stored files point at LocalStack's in-cluster address, so a browser cannot open them.

## What gets installed

| Component | Default | Purpose |
|---|---|---|
| `web` | on | The console UI |
| `floconsole` | on | Console API: users, apps, and the proxy to each app |
| `floware` | on | App server: agents, workflows, chatbots, datasources, knowledge bases |
| `celeryWorker` | on | Runs background agent and workflow executions |
| `ragIngestion` | off | Reads uploaded documents into knowledge bases; needs an inference app |
| `inferenceApp` | off | Text and image embeddings for knowledge bases; needs model files |
| `callProcessing` | off | Real-time runtime for voice agents |
| `postgresql`, `redis`, `localstack` | on | Evaluation stand-ins for managed services |

[Functions](https://wavefront.rootflo.ai/wavefront/functions) also need a `flo-hermes` sandbox, which this chart does not include. Set `hermesUrl` if you run one.

## Production

Start from the example for your cloud, [AWS](examples/values-aws.yaml), [Google Cloud](examples/values-gcp.yaml) or [Azure](examples/values-azure.yaml), and replace every example value. The steps below create what those files refer to.

### 1. PostgreSQL and Redis

Use PostgreSQL with the [pgvector](https://github.com/pgvector/pgvector) extension available. On start-up the chart creates two databases, `floware` and `floconsole`, enables `vector`, and runs the schema migrations. The database user therefore needs to create databases and extensions. To create the databases yourself, set `database.create=false`.

Redis must be a single endpoint. Redis Cluster mode is not supported.

Passwords for both become part of a URL, so use only letters, digits, `-`, `_`, `.` and `~`.

### 2. Storage, queue and keys

| | AWS | Google Cloud | Azure |
|---|---|---|---|
| Object storage | S3 bucket | Cloud Storage bucket | Blob container |
| Queue, for `ragIngestion` | SQS queue | Pub/Sub topic and subscription | Storage queue |
| Two signing keys | KMS, `SIGN_VERIFY`, `RSA_2048` | Cloud KMS, `RSA_SIGN_PSS_2048_SHA256` | Key Vault, RSA 2048 |
| One encryption key | KMS, `ENCRYPT_DECRYPT`, symmetric | Cloud KMS, symmetric | Key Vault, RSA 2048 |

The signing keys sign login tokens, one for `floware` and one for `floconsole`.

### 3. Cloud permissions

All pods share one service account. Bind it to a cloud identity through `serviceAccount.annotations`, as the examples do, and grant that identity:

- **AWS**
  - Bucket: `s3:ListBucket`, `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject`
  - Queue: `sqs:SendMessage`, `sqs:ReceiveMessage`, `sqs:DeleteMessage`
  - Signing keys: `kms:Sign`, `kms:Verify`, `kms:GetPublicKey`
  - Encryption key: `kms:Encrypt`, `kms:Decrypt`
- **Google Cloud**
  - Bucket: `roles/storage.objectAdmin`
  - Queue: `roles/pubsub.publisher` on the topic, `roles/pubsub.subscriber` on the subscription
  - Signing keys: `roles/cloudkms.signerVerifier`
  - Encryption key: `roles/cloudkms.cryptoKeyEncrypterDecrypter`
  - On itself, to sign file links: `roles/iam.serviceAccountTokenCreator`
- **Azure**
  - Storage account: `Storage Blob Data Contributor`, `Storage Queue Data Contributor`
  - Key vault: `Key Vault Crypto User`

### 4. Secret

Create the Secret named in `secrets.existingSecret`:

```bash
kubectl create namespace wavefront
kubectl -n wavefront create secret generic wavefront-secrets \
  --from-literal=postgres-password='<database password>' \
  --from-literal=redis-password='<redis password>' \
  --from-literal=console-admin-password="$(openssl rand -hex 16)" \
  --from-literal=floware-admin-password="$(openssl rand -hex 16)" \
  --from-literal=passthrough-secret="$(openssl rand -hex 32)"
```

| Key | Used for |
|---|---|
| `postgres-password` | The database user |
| `redis-password` | Redis. Not needed with `externalRedis.auth=false` |
| `console-admin-password` | The first console user. Read on first install only |
| `floware-admin-password` | The first floware user. Read on first install only |
| `passthrough-secret` | Calls between services, see [Service authentication](#service-authentication) |
| `localstack-key-material` | Only with `localstack.enabled`: 32 random bytes, base64-encoded |

Without `existingSecret` the chart generates a Secret and keeps its values across upgrades. That relies on reading the cluster while rendering, so **always set `existingSecret` with Argo CD, `helm template` or any other tool that renders offline**. Otherwise the passwords change on every render.

### 5. Install

```bash
helm install wavefront oci://ghcr.io/rootflo/charts/wavefront \
  --namespace wavefront --values my-values.yaml
```

Pin the chart with `--version` so that later installs give the same result.

### Ingress

`ingress.hosts.web` and `ingress.hosts.floconsole` are required when the ingress is on, because the browser calls both. They can share a host with `floware`. `callProcessing` needs a host of its own, on which the chart exposes only the telephony webhooks (`/webhooks/…`) and browser signaling (`/api/webrtc/offer`).

Agent responses can be slow and file uploads large, so raise your controller's limits. For ingress-nginx:

```yaml
ingress:
  annotations:
    nginx.ingress.kubernetes.io/proxy-read-timeout: "600"
    nginx.ingress.kubernetes.io/proxy-body-size: 100m
```

If a gateway or load balancer outside the chart fronts the services, leave the ingress off and set `publicUrls`.

### Stored credentials

Credentials saved in the console, such as LLM provider keys and datasource passwords, are stored **unencrypted** in PostgreSQL by default. Wavefront can encrypt them with the encryption key, using `ENVELOPE_ENCRYPTION_ENABLED`. Do not just set that variable: floware refuses to start with it until its `python -m floware.app_migrations upgrade` migration has been applied.

## Service authentication

`serviceAuth.mode` decides how Wavefront services trust each other.

- **`passthrough`** (default): services share `passthrough-secret`. Works on any cluster.
- **`mesh`**: services trust Istio mTLS identities. Istio sidecar injection must be working in the cluster.

In `mesh` mode the identity arrives in a request header, which anyone outside the mesh could forge. The chart therefore adds a `PeerAuthentication` that rejects plaintext traffic. Keep `serviceAuth.mesh.strictMtls` on unless your mesh already enforces this, and make sure your ingress gateway replaces `X-Forwarded-Client-Cert` headers sent by clients. Do not use this mode without a mesh: call processing would accept requests from anyone.

Call processing has routes that only Wavefront services may call, and in this mode it does not check callers itself. The chart therefore adds an Istio `AuthorizationPolicy`: those routes accept only workloads in the release namespace and in `serviceAuth.mesh.extraAllowedNamespaces`. Telephony webhooks (`/webhooks/…`) and browser signaling (`/api/webrtc/offer`) stay public. If you route traffic to call processing yourself, for example with an Istio `VirtualService`, expose only those paths too.

With `namespaces.enforcement` on, a mesh caller can work in only one namespace at a time, unless it is one of Wavefront's own services. The chart lists its own service account as one, in the trust domain `cluster.local`. Add others, such as a function sandbox or an account in another trust domain, to `namespaces.extraPlatformServices`. If you set `serviceAccount.create=false` without a name, the pods share the `default` account, which the chart does not list.

## Optional services

### Knowledge bases

Ingestion needs both the worker and an inference app. Copy the model files to your bucket, then:

```yaml
ragIngestion:
  enabled: true
inferenceApp:
  enabled: true
  models:
    clip: s3://my-wavefront-bucket/models/clip-vit-base-patch32
    dinov3: s3://my-wavefront-bucket/models/dinov3-vitl16
    bgeM3: s3://my-wavefront-bucket/models/bge-m3
```

`inferenceApp.mockModels=true` starts without models and returns made-up embeddings. Use it only to try the API, as search results mean nothing.

### Voice agents

```yaml
callProcessing:
  enabled: true
```

Telephony providers and browsers must be able to reach it, so also set `ingress.hosts.callProcessing` or `publicUrls.callProcessing`. Browser calls usually need a TURN server in `callProcessing.iceServers`. Running more than one replica needs sticky routing.

## Configuration

[`values.yaml`](values.yaml) documents every setting. To print it:

```bash
helm show values oci://ghcr.io/rootflo/charts/wavefront
```

The most common ones:

| Value | Default | Description |
|---|---|---|
| `publicUrls.*` | derived | Browser-facing URL of each service |
| `ingress.enabled` | `false` | Create Ingress resources |
| `ingress.hosts.*` | `""` | Host per service; empty means not exposed |
| `serviceAuth.mode` | `passthrough` | `passthrough` or `mesh` |
| `namespaces.enforcement` | `"off"` | `off`, `report` or `enforce`. Keep the quotes |
| `namespaces.extraPlatformServices` | `[]` | Mesh mode: SPIFFE ids of other services that may use every namespace |
| `secrets.existingSecret` | `""` | Your own Secret instead of a generated one |
| `postgresql.enabled` | `true` | In-cluster PostgreSQL; otherwise use `database.*` |
| `redis.enabled` | `true` | In-cluster Redis; otherwise use `externalRedis.*` |
| `localstack.enabled` | `true` | In-cluster LocalStack; otherwise use `cloud.*` |
| `cloud.provider` | `""` | `aws`, `gcp` or `azure` |
| `floconsole.admin.email` | `admin@example.com` | First console user |
| `floware.workers` | `1` | Server processes per pod, about 1 GiB of memory each |
| `<service>.enabled` | see above | Turn a service on or off |
| `<service>.replicas` | `1` | Number of pods |
| `<service>.autoscaling.enabled` | `false` | Scale on CPU use |
| `<service>.image.tag` | chart `appVersion` | Image version |
| `<service>.resources` | set | Requests and limits |
| `extraEnv` | `[]` | Environment for every Python service; replaces variables the chart sets |
| `<service>.extraEnv` | `[]` | Environment for one service |
| `podDisruptionBudget.enabled` | `false` | Keep pods up during node maintenance |
| `telemetry.otlpEndpoint` | `""` | OpenTelemetry collector, OTLP over gRPC |

## Upgrade

```bash
helm upgrade wavefront oci://ghcr.io/rootflo/charts/wavefront \
  --namespace wavefront --values my-values.yaml --version <new version>
```

Schema migrations run before the new pods start. Back up the database first: `helm rollback` does not undo them.

The admin emails and passwords are only read on first install. Change them in the console afterwards.

## Uninstall

```bash
helm uninstall wavefront -n wavefront
```

This keeps the generated Secret and the PostgreSQL, Redis and LocalStack volumes, so installing again under the same name picks up where you left off. To **permanently delete** that data as well:

```bash
kubectl -n wavefront delete pvc,secret -l app.kubernetes.io/instance=wavefront
```

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Pods stay in `Init` | The database is unreachable. Run `kubectl logs <pod> -c db-init` |
| `exec format error` | The node is arm64 |
| The console loads but sign-in fails at once | The browser cannot reach `floconsole`. Check the second port-forward, or `publicUrls.floconsole` |
| Errors about keys at sign-in | The pods lack permission on the signing key, or its type is wrong |
| Background runs stay pending | Look at the logs of the `celery-worker` pod |

## License

The chart and the Wavefront services it installs are under the [Wavefront License](https://github.com/rootflo/wavefront/blob/develop/LICENSE): AGPL-3.0 with additional restrictions. **Commercial use, which includes running it for business operations, and whitelabeling need a written commercial license from Rootflo.**
