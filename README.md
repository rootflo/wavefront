<p align="center">
  <a href="https://rootflo.ai">
  <img src="./images/wavefront-icon.png" alt="Wavefront" width="300"/>
  </a>
</p>
<h2 align="center">The Open Source Agent Factory for the Enterprise</h2>
<h3 align="center">Spin up compliance-ready AI agents in no time, for any enterprise problem</h3>
<h4 align="center">An open source alternative to Microsoft Copilot Studio, Salesforce Agentforce, UnifyApps and Lyzr</h4>

<p align="center">
  <a href="https://github.com/rootflo/flo-ai/stargazers">
    <img src="https://img.shields.io/github/stars/rootflo/flo-ai?style=for-the-badge&logo=github&logoColor=white&color=yellow" alt="GitHub stars">
  </a>
  <a href="https://github.com/rootflo/flo-ai/releases">
    <img src="https://img.shields.io/github/v/release/rootflo/flo-ai?style=for-the-badge&logo=rocket&logoColor=white&color=blue&display_name=release" alt="GitHub release">
  </a>
  <a href="https://github.com/rootflo/flo-ai/graphs/commit-activity">
    <img src="https://img.shields.io/github/commit-activity/m/rootflo/flo-ai/develop?style=for-the-badge&logo=github&logoColor=white&color=orange" alt="Commit activity">
  </a>
  <a href="#">
    <img src="https://img.shields.io/badge/✓_tests-passing-brightgreen?style=for-the-badge&logoColor=white" alt="Tests Passing">
  </a>
  <br/>
</p>
<p align="center">
  <br/>
   <a href="https://github.com/rootflo/flo-ai">GitHub</a>
   •
    <a href="https://rootflo.ai" target="_blank">Website</a>
   •
    <a href="https://wavefront.rootflo.ai" target="_blank">Documentation</a>
   •
    <a href="https://discord.gg/BPXsNwfuRU" target="_blank">Discord</a>
  </p>

  <p align="center">
  <a href="https://github.com/rootflo/flo-ai/tree/develop/flo_ai">
    <img src="https://img.shields.io/badge/🤖_Built_with-flo--ai-blueviolet?style=for-the-badge&logoColor=white" alt="Built with flo-ai">
  </a>
  <br/>
  <sub>✨ <i>Powered by the flo-ai framework</i> ✨</sub>
</p>

  <hr />

## What is Wavefront?

Wavefront is an **Agent Factory**: one place to build, govern and run all of your company's AI agents, on your own infrastructure.

The first agent is rarely the hard part. The tenth is, when every team has wired up its own data access, permissions, logging and deployment. Wavefront builds those once, and every agent you make uses them:

1. **Connect** your databases, files, APIs and models once, for every agent to reuse.
2. **Build** agents, multi-agent workflows, chatbots and voice agents in YAML, with any hosted or self-hosted LLM.
3. **Govern** them with access control, guardrails and an audit trail.
4. **Ship** by saving. Each save is a validated version that you can promote or roll back, without redeploying.
5. **Observe** every run with OpenTelemetry, in the monitoring tools you already use.

Build your first agent and workflow in about 15 minutes with the [Quickstart](https://wavefront.rootflo.ai/wavefront/quickstart).

## What can you build?

If the work involves reading, deciding, writing or talking, you can build an agent for it. Some examples:

| Team | Example agents |
|---|---|
| **Customer support** | Answer questions from your knowledge base, triage incoming email, take phone calls |
| **Marketing** | Draft campaign content, check it against your brand rules, adapt it for each audience |
| **Lead generation and sales** | Research and score leads, draft outreach, make qualification calls |
| **Finance and lending** | Verify documents, support underwriting, follow up on collections by phone |
| **Risk and compliance** | Audit records against policy, review contact center calls, flag exceptions for a person to decide |
| **Operations and IT** | Extract data from documents, reconcile systems, run scheduled reports |

The [guides](https://wavefront.rootflo.ai/guides/document-verification) build several of these patterns end to end.

## Built for compliance

Every agent runs behind the same set of controls, so you don't have to build them again for each use case.

| Control | What it does | Default |
|---|---|---|
| **[Access control](https://wavefront.rootflo.ai/wavefront/users-and-access)** | Users, groups and roles, plus single sign-on with Google and Microsoft once you configure it | On |
| **[Row-level data permissions](https://wavefront.rootflo.ai/wavefront/users-and-access#data-permissions)** | Limits which rows each user sees. Your dynamic queries opt in with `{{rls}}` | On |
| **Guardrails** | Detects and redacts personal data and filters unsafe content, in what goes into and comes out of the model. Covers agents, workflows and chatbots, not voice calls yet | Off |
| **[Audit trail](https://wavefront.rootflo.ai/wavefront/audit-trail)** | Records who changed which data through the datasource API, and every file transfer | Off |
| **[Versioning](https://wavefront.rootflo.ai/wavefront/versions)** | Keeps each version of an agent or workflow, with rollback | On |
| **[Rules outside the prompt](https://wavefront.rootflo.ai/guides/rules-and-scoring)** | Leaves final decisions to functions and configurations you can review, not to the model | You design it |
| **Your infrastructure** | Runs in your own cloud, with a separate database, storage and secrets for each application | On |

These controls help you meet your obligations. They don't certify an agent by themselves: whether one complies also depends on your use case, configuration and processes. Turn on guardrails and the audit trail in [Environment and configuration](https://wavefront.rootflo.ai/operations/environment).

## How Wavefront compares

| If you are considering | Choose Wavefront when |
|---|---|
| **Agent builders from large vendors**, such as Microsoft Copilot Studio or Salesforce Agentforce | Your agents need to work across many systems, clouds and models, instead of centering on one vendor's suite |
| **Enterprise agent platforms**, such as UnifyApps or Lyzr | You want to read the source code, change it, and run the whole platform yourself |
| **Workflow and LLM app builders**, such as n8n, Dify or Langflow | You want agents defined as versioned YAML, with data permissions, guardrails, an audit trail and phone agents in the same platform. If you mainly want a drag-and-drop canvas, these tools suit you better |

<p align="center">
  <img src="./images/wavefront-home.png" alt="Rootflo" />
</p>

| Project Information | Details |
|-----------|------------|
|**Release Status** | Beta Release| 
|**Wavefront License** | GNU AFFERO GENERAL PUBLIC LICENSE 3.0 |
|**FloAI License** | MIT LICENSE |

## ✨ Key Capabilities

- **🤖 Agents & Workflows**  
  Define agents and multi-agent workflows in YAML, built on [flo-ai](flo_ai). Every save creates a new version, validated by building the agent or compiling the workflow, and you can promote or roll back versions. Workflows can reference saved agents, define agents inline, or embed other workflows. Run them synchronously with streamed events, or asynchronously on background workers.

- **💬 Chatbots & Sessions**  
  Configure a chatbot as a system prompt bound to a model. Each user gets persistent chat sessions with stored history and streaming replies. Sessions keep a snapshot of the prompt they started with, so editing a chatbot never rewrites past conversations.

- **🔊 Voice Agents**  
  Voice-to-voice agents for inbound and outbound phone calls, built on [Pipecat](https://github.com/pipecat-ai/pipecat). They support multiple languages, tool calls during a call, smart turn detection, and LLM-based evaluation after each call.
  - Telephony: Twilio, Exotel, Smartflo
  - Speech-to-text: Deepgram, AssemblyAI, Whisper, Google, Azure, Sarvam, ElevenLabs
  - Text-to-speech: ElevenLabs, Deepgram, Cartesia, Azure, Google, AWS, Sarvam

- **🌐 Data Connectivity**  
  Connect to BigQuery, Redshift, PostgreSQL and SQL Server as datasources, and to S3, Google Cloud Storage and Azure Blob Storage for files. Write through an OData-style API, and read with parameterised dynamic queries defined in YAML, with row-level data permissions. Writes and file transfers can be recorded in an [audit trail](https://wavefront.rootflo.ai/wavefront/audit-trail). API services connect any REST backend, with API key, Basic and Bearer authentication.

- **⚙️ Functions & Configurations**  
  Sandboxed JavaScript functions for the deterministic steps of a workflow (computing, comparing, deciding), and namespaced JSON configurations that workflows read at run time, so thresholds, rule tables and scoring models can change without a redeploy. See [Functions](https://wavefront.rootflo.ai/wavefront/functions) and [Configurations](https://wavefront.rootflo.ai/wavefront/configurations).

- **🧠 Knowledge Bases & RAG**  
  Upload documents to knowledge bases, with background ingestion and embedding. Retrieval combines vector (pgvector) and keyword search with reranking, and supports image search.

- **🛠️ Tools & Triggers**  
  Agents can use datasources, knowledge bases, API services, email and your own functions as tools. Triggers start an agent or workflow from external events, starting with Gmail.

- **🤖 Open Source & Proprietary Model Support**  
  OpenAI, Azure OpenAI, Anthropic, Google Gemini, Groq, Ollama and vLLM, managed centrally as reusable model configurations. flo-ai also supports Vertex AI and AWS Bedrock.

- **🔐 Authentication & Authorization**  
  Email/password, Google OAuth, Microsoft OAuth (Entra) and Microsoft ADFS sign-in. Role-based access control with users, groups, roles and resources, plus account lockout and reCAPTCHA protection.

- **📊 Observability, Monitoring & Evaluation**  
  Built-in OpenTelemetry telemetry pushed to any APM backend — local Jaeger, Azure Application Insights, AWS X-Ray/CloudWatch, GCP Cloud Trace, or any OTLP-compatible vendor. See the [OpenTelemetry guide](OPENTELEMETRY_ARCHITECTURE_GUIDE.md).

- **🖥️ Web Console**  
  A web console for configuring agents, workflows, chatbots, voice agents, datasources, knowledge bases, triggers and model providers across all your applications.

## Architecture

Each application runs as its own deployment, and a single console manages all of them.

```
                ┌──────────────────────────────┐
                │  floconsole                  │  manages apps, builders and access
                └──────┬───────────────┬───────┘
                       │               │
          ┌────────────▼───┐     ┌─────▼──────────┐
          │ floware (app A)│     │ floware (app B)│  one core server per application
          └────────────────┘     └────────────────┘
```

| Service | Role |
|---------|------|
| **floconsole** | Creates and manages applications, their users and access, and proxies requests to each app's floware |
| **floware** | The core server for one application: agents, workflows, chatbots, datasources, knowledge bases, tools, RBAC |
| **call_processing** | The real-time voice runtime that handles phone calls for voice agents |
| **Background jobs** | Celery workers for async agent and workflow runs, RAG ingestion, and scheduled workflow jobs |
| **inference_app** | Hosts custom PyTorch models |

Because each application has its own floware, each gets its own database, storage and secrets.

## Quick Start

**Option 1**: [Schedule a demo](https://calendly.com/meetings-rootflo/30min) and we help you build immediately. 

**Option 2**: Self-host for maximum control and customization. Install on Kubernetes with the [Helm chart](#kubernetes-with-helm), or start with the [Docker setup guide](DOCKER_SETUP.md). Then see [Architecture](https://wavefront.rootflo.ai/operations/architecture) and [Environment and configuration](https://wavefront.rootflo.ai/operations/environment) in the documentation.

**Option 3**: Run Wavefront locally for development with the interactive scripts.

### Kubernetes with Helm

The [Wavefront Helm chart](wavefront/charts/wavefront) installs the console, floware and the background worker from public images. By default it also runs PostgreSQL, Redis and LocalStack in the cluster, so you can evaluate Wavefront without a cloud account. You need Kubernetes 1.25+ with amd64 nodes, and Helm 3.8+.

```bash
helm install wavefront oci://ghcr.io/rootflo/charts/wavefront \
  --namespace wavefront --create-namespace
```

The command prints how to open the console and get the admin password. Document ingestion, inference and voice agents are off by default.

The default setup is for evaluation only. For production, use managed PostgreSQL, Redis and cloud services on AWS, Google Cloud or Azure: see the [chart README](wavefront/charts/wavefront/README.md#production).

### Local development setup

[`wavefront/dev-start.sh`](wavefront/dev-start.sh) sets up and starts selected services on your machine. [`wavefront/dev-stop.sh`](wavefront/dev-stop.sh) stops them (running ones are pre-checked). Both are safe to re-run: services that are already running are left as they are on start.

**Prerequisites**: Python 3.14 (uv installs it), [uv](https://docs.astral.sh/uv/), Docker (running), Node.js 20+, pnpm (`corepack enable`) and openssl. `dev-start.sh` checks for all of them first.

```bash
cd wavefront
./dev-start.sh   # first-time setup + start selected services
./dev-stop.sh    # stop selected services
```

`dev-start.sh`:
1. Lets you choose which apps to start (floconsole, floware, web client, celery, RAG ingestion, inference, call processing).
2. Creates each selected service's `.env` from its checked-in sample (`.env.example` / `.env.sample`). Existing `.env` files are kept by default; turn on **replace .env files** to recreate them (with a backup). Secrets such as `PASSTHROUGH_SECRET` are generated or synced across services.
3. Starts Postgres (pgvector), Redis and [LocalStack](https://github.com/localstack/localstack) with `server/docker-compose.yml`. LocalStack provides S3, SQS and KMS locally, so no cloud account is needed.
4. Creates the databases, the S3 bucket, the RAG ingestion queue and the KMS keys used to sign tokens.
5. Installs the Python dependencies into `server/.venv` and the web client's dependencies (when selected).
6. Starts each selected service in its own terminal window, and waits until it is healthy.

| Service | URL | Reloads on code changes |
|---------|-----|-------------------------|
| Web client | http://localhost:5173 | Yes |
| floconsole | http://localhost:8002 | Yes |
| floware | http://localhost:8001 | Yes |
| inference_app *(optional)* | http://localhost:8003 | Yes |
| call_processing *(optional)* | http://localhost:8004 | Yes |
| Celery worker *(optional)* | Redis queue | No, restart it |
| RAG ingestion worker *(optional)* | LocalStack SQS queue | No, restart it |

Optional services default to off in the checkbox. The inference app downloads its models (several GB) from Hugging Face on first run, and needs a Hugging Face token with access to the gated DINOv3 model. It runs on CPU on Linux and Apple Silicon Macs; with all three models loaded (CLIP, DINOv3 and BGE-M3) it needs roughly 4–5 GB of free memory. Intel Macs have no PyTorch build at the supported version (2.6 or later), so there it runs in mock mode: the same API returning synthetic embeddings, for integration testing, with no models to download. Set `INFERENCE_MOCK_MODELS=true` to use mock mode anywhere.

When the script finishes:
1. Open the web client at http://localhost:5173 and log in with the seed user from `server/apps/floconsole/floconsole/.env` (`CONSOLE_EMAIL` / `CONSOLE_PASSWORD`).
2. Add floware as an app: **Apps → Create new app**, with App Name `localhost`, Deployment Type **Manual**, and `http://localhost:8001` as both the Public and Private URL. With `VITE_APP_ENV=local` in `client/.env`, you can tick “Create local app for development” to fill these in.
3. Start building: follow the [Quickstart](https://wavefront.rootflo.ai/wavefront/quickstart) to create a model, an agent and a workflow, and run them from the console and the API.

To stop services, run `./dev-stop.sh` (or close their terminal windows). To start again, re-run `./dev-start.sh`.


## Documentation

The full documentation is at **[wavefront.rootflo.ai](https://wavefront.rootflo.ai)**. Where to start:

| If you want to… | Read |
|---|---|
| Understand the building blocks | [How Wavefront fits together](https://wavefront.rootflo.ai/wavefront/overview), [Concepts](https://wavefront.rootflo.ai/wavefront/concepts), [Tour of the Wavefront Console](https://wavefront.rootflo.ai/wavefront/console-tour) |
| Build something in 15 minutes | [Quickstart](https://wavefront.rootflo.ai/wavefront/quickstart) |
| Create agents | [LLM Repository](https://wavefront.rootflo.ai/wavefront/llm-configs), [Agents](https://wavefront.rootflo.ai/wavefront/agents), [Structured output](https://wavefront.rootflo.ai/wavefront/structured-output), [Tools](https://wavefront.rootflo.ai/wavefront/tools), [Images, documents and video](https://wavefront.rootflo.ai/wavefront/media) |
| Build workflows | [Workflows](https://wavefront.rootflo.ai/wavefront/workflows), [How a workflow runs](https://wavefront.rootflo.ai/wavefront/workflow-execution-model), [Passing data between nodes](https://wavefront.rootflo.ai/wavefront/workflow-data-flow), [Sub-workflows](https://wavefront.rootflo.ai/wavefront/sub-workflows), [Routing and iteration](https://wavefront.rootflo.ai/wavefront/routing-and-iteration), [Function nodes](https://wavefront.rootflo.ai/wavefront/function-nodes), [Versions](https://wavefront.rootflo.ai/wavefront/versions) |
| Work with data | [Datasources](https://wavefront.rootflo.ai/wavefront/datasources), [Dynamic queries](https://wavefront.rootflo.ai/wavefront/dynamic-queries), [File storage](https://wavefront.rootflo.ai/wavefront/file-storage), [Configurations](https://wavefront.rootflo.ai/wavefront/configurations), [Audit trail](https://wavefront.rootflo.ai/wavefront/audit-trail) |
| Connect your application | [Running workflows](https://wavefront.rootflo.ai/wavefront/running-workflows), [Integrating an application](https://wavefront.rootflo.ai/wavefront/integrating-an-app), [Users and access](https://wavefront.rootflo.ai/wavefront/users-and-access), [Chatbots](https://wavefront.rootflo.ai/wavefront/chatbots), [Deploying from git](https://wavefront.rootflo.ai/wavefront/deploy-as-code) |
| Follow an end-to-end example | Guides: [document verification](https://wavefront.rootflo.ai/guides/document-verification), [configurable rules and scoring](https://wavefront.rootflo.ai/guides/rules-and-scoring), [a chat assistant beside a record](https://wavefront.rootflo.ai/guides/record-chat-assistant), [a review dashboard](https://wavefront.rootflo.ai/guides/review-dashboard) |
| Fix a problem | [Troubleshooting](https://wavefront.rootflo.ai/wavefront/troubleshooting) (including known issues), [Patterns and best practices](https://wavefront.rootflo.ai/wavefront/patterns) |
| Run Wavefront | [Helm chart](wavefront/charts/wavefront/README.md), [Architecture](https://wavefront.rootflo.ai/operations/architecture), [Environment and configuration](https://wavefront.rootflo.ai/operations/environment), [Running several apps](https://wavefront.rootflo.ai/operations/multi-app), [Upgrades](https://wavefront.rootflo.ai/operations/upgrades) |
| Use the FloAI engine directly | [FloAI documentation](https://wavefront.rootflo.ai/flo-ai) |

The documentation source lives in [`documentation/`](documentation); run `mint dev` there to preview it locally.

## Platform Components

| Component | Description |
|---------|-------------|
| **flo-ai** | [FloAI](https://github.com/rootflo/flo-ai/tree/develop/flo_ai) library for Agent Building & A2A Orchestration. Detailed documentation is available [here](https://wavefront.rootflo.ai/flo-ai). |
| **wavefront-server** | The backend services: floconsole, floware, call processing and background workers. See [Architecture](https://wavefront.rootflo.ai/operations/architecture). |
| **wavefront-client** | The Wavefront Console, for configuring agents, workflows, chatbots, voice agents, models, datasources and RBAC. See the [console tour](https://wavefront.rootflo.ai/wavefront/console-tour). |
| **wavefront-cli** | For configuring through the command line, for full developer control (**Coming Soon**) |

## Roadmap

See [ROADMAP.md](ROADMAP.md) for detailed feature plans and contribution opportunities.

## ⭐ Show Your Support

If you find Wavefront AI useful, please consider:

- Starring this repository ⭐
- Sharing with your network
- Contributing to the project
- Providing feedback and feature requests

---

## Next Steps

- [Join our Discord](https://discord.gg/BPXsNwfuRU)
- [Read our docs](https://wavefront.rootflo.ai/)
- [Submit an issue](https://github.com/rootflo/wavefront/issues/new/choose)
- [Talk to us](https://calendly.com/meetings-rootflo/30min)

Text us! <br>
[![Twitter Vishnu](https://img.shields.io/twitter/follow/viz_satiz?style=flat-square&logo=X)](https://x.com/viz_satiz)
[![Twitter Nitin](https://img.shields.io/twitter/follow/ntinkster?style=flat-square&logo=X)](https://x.com/ntinkster)
