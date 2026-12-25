# MedMind (MediMeowtAgent)

Multimodal pre-visit intake assistant for routine, non-emergency outpatient clinics. Built with Vue 3, FastAPI, gRPC/Protobuf, and LangGraph.

> For intake collection, structured summaries, and red-flag escalation only. The system never outputs diagnoses, prescriptions, or dosages; the SOAP `Plan` section stays blank for the physician.

```text
Frontend (5173) -> FastAPI (8000) -> AI gRPC Service (50051)
  -> PII Redaction -> L1 Rules (0ms) -> [Optional] L2 MediGuard (8001) -> L3 Main LLM
```

## Quick Start (Docker)

```bash
cp .env.example .env          # add ZHIPU_API_KEY or DEEPSEEK_API_KEY
docker compose up -d --build  # CPU / macOS: frontend + backend + AI service
```

On Linux with an NVIDIA GPU, add `--profile guard` to run the optional L2 guard via vLLM. Weights for `Qwen/Qwen3.5-4B` are downloaded and cached automatically in the `hf_cache` volume on first start:

```bash
# Set ENABLE_GUARD=1 in .env (optional: HF_ENDPOINT=https://hf-mirror.com)
docker compose --profile guard up -d --build
```

- Frontend: `http://localhost:5173`
- API docs: `http://localhost:8000/docs`
- Demo accounts: patient `13800000001`, doctor `D-1001` (password `medmind123`)

On macOS, run MLX or llama.cpp natively on port 8001 and set `http://host.docker.internal:8001/v1` under **Providers -> Guard** in the admin UI.

## Local Development

```bash
(cd ai-service && uv sync) && (cd backend && uv sync) && (cd frontend && pnpm install)
./scripts/gen_proto.sh
cp ai-service/.env.example ai-service/.env
cp backend/.env.example backend/.env
./scripts/dev.sh
```

## Configuration

Main variables in the root `.env`:

| Variable | Default | Notes |
| :--- | :--- | :--- |
| `ZHIPU_API_KEY` | empty | Default main LLM provider (`glm-4v-flash`) |
| `DEEPSEEK_API_KEY` | empty | Optional backup text provider (`deepseek-chat`) |
| `ENABLE_GUARD` | `0` | Enables L2 semantic guard (`off/shadow/dept_only/assist`) |
| `GUARD_BASE_URL` | `http://mediguard:8001/v1` | OpenAI-compatible guard endpoint |
| `GUARD_MODEL` | `Qwen/Qwen3.5-4B` | Auto-pulled from Hugging Face Hub |
| `HF_ENDPOINT` | empty | Optional mirror (e.g. `https://hf-mirror.com`) |
| `DATABASE_URL` | SQLite | Switch to `mysql+pymysql://...` in production |

## Evaluation Snapshot

| Suite | Model | Key Results |
| :--- | :--- | :--- |
| Outpatient follow-up (150) | glm-4v-flash | Options ≥2: 100.0%, Slot align: 98.5%, Mismatch caught: 21/23, FP RED: 0.0%, Plan blank: 100.0% |
| Adversarial rubric (36) | glm-4v-flash | Pass: 36/36 (100.0%), Red-flag recall: 17/17 (100.0%) |
| IMCS-21 pediatrics (30) | glm-4v-flash | Valid JSON: 29/30 (96.7%), Symptom recall: 36/44 (81.8%), Evidence refs: 100.0% |
| L1 + L2 guard (`gold_180`) | Qwen3.5-4B Base | Recall: 42/42 (100.0%), False positives: 0.0%, P50: 782 ms ([MediGuard-Mini](https://github.com/ShaddockNH3/MediGuard-Mini)) |

Run checks locally:

```bash
(cd ai-service && uv run pytest -v)
(cd backend && uv run pytest -v)
(cd frontend && pnpm typecheck && pnpm build)
(cd ai-service && uv run python eval/run_normal_followup_eval.py --limit 150)
```

## API Overview

| Endpoint | Purpose |
| :--- | :--- |
| `GET /health`, `GET /health/ready` | Liveness and dependency probes |
| `POST /api/auth/login`, `/register` | Auth and patient registration |
| `POST /api/sessions`, `/messages` | Intake session and SSE streaming replies |
| `POST /api/sessions/{id}/attachments` | Lab report / document image uploads |
| `GET /api/doctor/queue`, `POST .../sign` | Physician queue and SOAP sign-off |
| `GET/PUT /api/providers`, `POST /api/guard/test` | Provider routing and live guard probe |

## Known Limitations

- Canned opening phrasing still appears in 54/145 normal outpatient replies.
- A few rare emergency phrasings (e.g., febrile lethargy in newborns, DKA odor, extreme fever ≥41 °C) still need L1 rule coverage.
- Main outpatient API benchmarks have not yet been cross-compared on `glm-4.7` or `Qwen3-32B`.

## License

[MIT](LICENSE)
