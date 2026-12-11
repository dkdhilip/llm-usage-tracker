# LLM Usage Tracker

Picture this: your team lead gives four developers one shared $100 LLM API key. Everyone builds and experiments.
The next morning the credits are gone, and nobody can say who used them, which app made the calls, or what was sent.

That's the problem this project solves. Instead of sharing one real key, every developer (or app) gets their own
**virtual key**. All calls go through this gateway, which forwards them to the real provider and records what
happened: who made the call, which model, how many tokens, what it cost, and, if you turn it on, the prompt and the response.

**Live app:** https://llm-usage-tracker-97q0.onrender.com

Works with OpenAI, Anthropic, Google Gemini, OpenRouter and Amazon Bedrock.

![Dashboard](docs/images/dashboard.png)

## What you get

- **A dashboard** with cost, requests, tokens and which provider is using the most.
- **Usage per key**, so you can see exactly who is spending what.
- **A request log.** Click any request to inspect it.
- **Prompts, responses and images**, if you turn logging on for a key.
- **Budgets** per key, so one runaway script can't drain the account.
- **Content rules** that block or flag prompts matching words or patterns you choose (for example, prompt injection).
- **Workspaces** for each team, with admins who manage everything and team members who see only the keys assigned to them.

![Usage by key](docs/images/usage-by-key.png)

![Requests](docs/images/requests.png)

## How it works

1. An admin adds the real provider keys (OpenAI, Anthropic, ...) to the workspace. They stay on the server.
2. The admin creates a virtual key (`vk_...`) for each person or app, and chooses which providers and models it can use, its budget, and whether to log prompts.
3. The app uses the virtual key and this gateway's URL, instead of the real key and the provider's URL.
4. The gateway checks the key, budget and rules, makes the real call, and records the result.

![Create a virtual key](docs/images/create-key.png)

A few things worth knowing:

- Every request is a real provider call. If a key is paused, a provider key is missing, or a model isn't allowed, you get an error, never a fake answer.
- **Cost:** OpenRouter reports the real charge. For OpenAI, Anthropic, Gemini and Bedrock the cost is an estimate from a price table that's kept up to date by hand. If a model isn't in the table, the cost shows as unknown instead of a made-up number.
- **Logging is off by default.** You turn it on per key. Logged prompts and responses are encrypted, deleted after 30 days, and only admins can read them.
- Content rules are a helpful guardrail, not a security wall. Word matching can be dodged with misspellings or other languages. See [docs/guardrails.md](docs/guardrails.md).

## Use it in your own code

Change two things in your app: the **base URL** and the **key**.

```env
# OpenAI and OpenRouter (the openai SDK): the URL ends in /v1
OPENAI_API_KEY=vk_your_virtual_key
OPENAI_BASE_URL=https://llm-usage-tracker-97q0.onrender.com/v1

# Anthropic: no /v1, the SDK adds it
ANTHROPIC_API_KEY=vk_your_virtual_key
ANTHROPIC_BASE_URL=https://llm-usage-tracker-97q0.onrender.com

# Google Gemini: no /v1, the SDK adds it
GEMINI_API_KEY=vk_your_virtual_key
GOOGLE_GEMINI_BASE_URL=https://llm-usage-tracker-97q0.onrender.com
```

If you run your own copy, use your own URL instead (locally that's `http://localhost:8000`). Don't add `/v1` to the
Anthropic or Gemini address, or the request goes to `/v1/v1/...` and fails.

| Provider | SDK | Example model name |
|---|---|---|
| OpenAI | `openai` | `openai/gpt-6-luna` |
| Anthropic | `anthropic` | `claude-sonnet-5-5` |
| Google Gemini | `google-genai` | `gemini-3.8-flash` |
| OpenRouter | `openai` (same client) | `openrouter/<vendor>/<model>` |
| Amazon Bedrock | `openai` (same client) | `bedrock/<model-or-profile-id>` |

These are only examples. Use any model your virtual key allows. `GET /api/models` lists the models the gateway has prices for.

Then use the SDK as you normally would:

```python
import os
from dotenv import load_dotenv

load_dotenv()   # the SDKs don't read .env on their own

# OpenAI (reads OPENAI_API_KEY and OPENAI_BASE_URL)
from openai import OpenAI
client = OpenAI()
client.chat.completions.create(model="openai/gpt-6-luna", messages=[{"role": "user", "content": "hi"}])

# Anthropic
from anthropic import Anthropic
client = Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"], base_url=os.environ["ANTHROPIC_BASE_URL"])
client.messages.create(model="claude-sonnet-5-5", max_tokens=256, messages=[{"role": "user", "content": "hi"}])

# Google Gemini
from google import genai
client = genai.Client(api_key=os.environ["GEMINI_API_KEY"], http_options={"base_url": os.environ["GOOGLE_GEMINI_BASE_URL"]})
client.models.generate_content(model="gemini-3.8-flash", contents="hi")

# OpenRouter: the OpenAI client again, with an "openrouter/" model name
client = OpenAI()
client.chat.completions.create(model="openrouter/anthropic/claude-sonnet-5.5", messages=[{"role": "user", "content": "hi"}])

# Amazon Bedrock: the OpenAI client with a "bedrock/" model name (text and base64 images; no tools yet)
client.chat.completions.create(model="bedrock/global.anthropic.claude-sonnet-5-5", messages=[{"role": "user", "content": "hi"}])
```

Two things people trip over:

- **The base URL is required.** A virtual key on its own redirects nothing, and without the base URL the SDK sends your virtual key to the provider.
- **Add a provider key first** (Workspace → Providers), and make sure the virtual key allows that provider. Otherwise the gateway answers `402` or `403`.

Besides the OpenAI-style chat endpoint, the gateway also handles Anthropic Messages, the OpenAI Responses API, Gemini
`generateContent`, embeddings, images and audio. More in [docs/api.md](docs/api.md).

## Run it locally

You need Docker.

```bash
docker compose up --build
```

| What | Where |
|---|---|
| Frontend | http://localhost:5173 |
| Backend | http://localhost:8000 |
| API docs | http://localhost:8000/docs |

Then:

1. Open `/login`, create an account, and choose **Create a workspace**. You become its admin.
2. Go to **Workspace**, add a provider key (OpenRouter works well for trying things out), and **create a virtual key**. Copy the `vk_...` string.
3. Open **Playground**, paste the key and send a request. It shows up on the Dashboard and in Requests. (Without a provider key you get a `402`.)
4. To add a teammate: Workspace → **Generate invite**, and send them the code. They sign up, choose **Join a workspace**, and see only the keys you assign to them.

To wipe everything and start over: `docker compose down -v && docker compose up --build`

Running the tests: [docs/development.md](docs/development.md).

## Deploy

It's one Docker web service (the backend also serves the frontend) plus one Postgres database. It runs fine on the
Render and Neon free tiers, though the first request after a long idle can be slow. Create a Neon project, point
Render at this repo (it reads `render.yaml`), set `DATABASE_URL`, deploy, then open `/healthz`. Full steps, including
keeping the service warm: [docs/deployment.md](docs/deployment.md).

## Main settings

| Variable | What it does |
|---|---|
| `ENVIRONMENT` | Set to `production` on a deployed host. The app then refuses to start with the default `SECRET_KEY` or without an `ENCRYPTION_KEY`. |
| `DATABASE_URL` | Postgres connection string. |
| `SECRET_KEY` | Signs sessions and hashes virtual keys. Change it when you deploy. |
| `ENCRYPTION_KEY` | Encrypts stored provider keys and logged prompts. Required when deployed. |
| `REDIS_URL` | Optional. Shares rate limits across servers. If empty, an in-memory fallback is used. |

All settings: [docs/configuration.md](docs/configuration.md).

## More docs

| Topic | File |
|---|---|
| How workspaces, roles, keys and cost work | [docs/how-it-works.md](docs/how-it-works.md) |
| Content rules (block / flag) | [docs/guardrails.md](docs/guardrails.md) |
| Logging prompts, responses and images | [docs/content-logging.md](docs/content-logging.md) |
| HTTP API and SDK examples | [docs/api.md](docs/api.md) |
| Deploying to Render + Neon | [docs/deployment.md](docs/deployment.md) |
| Environment variables | [docs/configuration.md](docs/configuration.md) |
| Tests and smoke checks | [docs/development.md](docs/development.md) |
| Database tables and the price table | [docs/data-model.md](docs/data-model.md) |
| Design notes: adapters, billing, retries | [docs/architecture.md](docs/architecture.md) |
| Ideas for later | [docs/roadmap.md](docs/roadmap.md) |

## Built with

React, Vite, TypeScript and Tailwind on the front. FastAPI, SQLAlchemy and PostgreSQL on the back. Everything ships as
one Docker image. GitHub Actions runs the linter, the backend tests, the frontend tests and a Docker build on every
push and pull request ([workflow](.github/workflows/ci.yml)).

## License

[MIT](LICENSE). Copyright (c) 2026 Dhilip Kumar S.
