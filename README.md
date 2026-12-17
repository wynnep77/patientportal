# Patient Management System (PMS)

A hospital-group patient management system built on the lab's Emerald Health
sample dataset: normalized clinical schema, validated bulk imports with a
quarantine workflow, de-identified/synthetic data modes, role-based access
control, a KPI dashboard, CSV/JSON exports, full audit logging, and a "Care
Assist" chat popup that books appointments and explains lab results.

Delivered as a **stateless API behind an nginx load balancer**, runnable
locally, as a podman demo on the lab container host, or as a Kubernetes
deployment (manifests included).

---

## Features

- **Normalized relational schema** — patients, encounters, diagnoses,
  medications, appointments, lab results, attachments, with foreign keys,
  soft deletes and indexes (`app/migrations/001_init.sql`).
- **Bulk import pipeline** — CSV / JSON / JSONL / FHIR Bundle ingestion with
  header aliasing and entity inference; every row is validated, bad rows go to
  a **quarantine queue** (fix-with-corrections → import, or dismiss), and
  warning-level issues are imported but recorded.
- **Synthetic mode** — import with `mode=synthetic` to replace identities with
  generated names/contacts while keeping clinical structure.
- **De-identified mode** — one click pseudonymizes all patients (stable
  pseudonyms, masked MRN/phone/email, year-only DOB) with an automatic DB
  backup; all API output and exports respect the flag.
- **RBAC** — `admin` (everything), `clinician` (clinical records),
  `reception` (demographics + scheduling). Enforced per-route.
- **KPI dashboard** — active patients, readmissions (true 30-day inpatient
  readmission linking), no-show rate, missing-field rate, ED volume, census,
  abnormal labs, upcoming appointments.
- **Care Assist chat** — LLM-driven assistant (falls back to a rule-based
  engine when the LLM is unavailable) that can find patients, list/book/
  reschedule/cancel appointments, and explain lab results with a built-in
  glossary. All actions are tool-executed against the DB and audited.
- **Patient portal** — patients sign in with their MRN + date of birth (no
  staff account) to request services (appointments, refills, documents,
  transport, …), track them, and cancel pending ones. Staff triage the queue
  (accept / reject-with-note / schedule / fulfil) from the **Requests** tab;
  scheduling an appointment request books a real appointment and links it back.
  Verification is rate-limited and portal sessions are separate from staff
  sessions (`app/migrations/002_service_requests.sql`, `static/portal.*`).
- **Care Assist for patients** — a chat popup in the portal that helps with
  every service (lists them, submits a request, checks/cancels it, shows
  upcoming appointments and cancels one) and answers general portal
  questions. Like the staff
  assistant it is LLM-driven with a rule-based fallback, but every tool is
  scoped to the signed-in patient — the model never sees or acts on another
  patient's records (`app/portal_chat.py`, `POST /api/portal/chat`).
- **Billing** — sample invoices per patient with varying states: no bill at
  all (~30% of patients), paid, unpaid, partially paid, and overdue (derived
  from the due date, never stored). Staff manage the queue from the
  **Billing** tab (filters, search, KPI chips, mark-as-paid for admin +
  reception, audited); patients see their own invoices and outstanding
  balance in the portal (`app/migrations/003_invoices.sql`, seeding in
  `scripts/seed.py`).
- **Audit log** — every create/update/delete/import/settings/chat action is
  recorded with actor, field-level old/new values.
- **Exports** — CSV/JSON per entity; patient exports are masked in
  de-identified mode.

## Architecture

```
                 ┌────────────────────────────────────────────┐
   browser ────▶ │ nginx (LB)          deploy/nginx/          │
                 │  · serves static SPA + /static             │
                 │  · least_conn → pms_app upstream           │
                 │  · retries, gzip, upload size limit        │
                 └───────────────┬────────────────────────────┘
                                 │  /api/*  (round-robin / least_conn)
                 ┌───────────────┼────────────────────────────┐
                 ▼               ▼                            ▼
          ┌────────────┐  ┌────────────┐               ┌────────────┐
          │ pms-app :1 │  │ pms-app :2 │      ...      │ pms-app :N │
          │ FastAPI    │  │ FastAPI    │               │ FastAPI    │   (stateless,
          │ uvicorn    │  │ uvicorn    │               │ uvicorn    │    any replica
          └─────┬──────┘  └─────┬──────┘               └─────┬──────┘    can serve)
                │               │                            │
                └───────────────┴────────────┬───────────────┘
                                             ▼
                            shared volume  /data  (SQLite + uploads + session key)
```

- **App**: Python 3.13 / FastAPI / SQLite (WAL). No build step on the
  frontend — vanilla JS SPA in `static/`.
- **Statelessness**: replicas share one SQLite database and one uploads
  directory via a mounted volume; the session-signing key lives in the same
  volume, so any replica can validate any session.
- **Source data**: `scripts/export_health.py` pulls the `health` schema from
  the lab Postgres into `seed_export/*.csv`; `scripts/seed.py` imports those
  through the normal validated pipeline and creates demo users.

## Quick start (local)

```bash
cd pms
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# optional: re-export the source dataset from lab Postgres (needs DATABASE_URL)
.venv/bin/python scripts/export_health.py

# create + seed the database (imports seed_export/*.csv, creates demo users)
.venv/bin/python scripts/seed.py --reset

# run (in the lab, use lab-serve so the preview tab appears)
lab-serve -- .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port {PORT}
# plain local run:
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

**Demo logins**

| user     | password   | role      |
|----------|------------|-----------|
| `admin`  | `admin123` | admin     |
| `drchen` | `clin123`  | clinician |
| `recep`  | `rec123`   | reception |

**Patient portal (sample patient).** The sign-in page has a **Patient** demo
button that opens the portal as a seeded sample patient — MRN `DEMO-0001`,
DOB `1985-03-15` (you can also type these into the portal's MRN + DOB form).
The patient can request services and track/cancel them; staff triage the queue
from the **Requests** tab. The sample patient is created by `ensure_demo_patient`
in `scripts/seed.py` (keep its MRN/DOB in sync with `DEMO_PATIENT` in
`static/portal.js`).

## Tests

```bash
.venv/bin/python -m pytest          # 127 tests, ~5s, fully offline
```

The suite runs against a throwaway `PMS_DATA_DIR` (set in `tests/conftest.py`
before app import) and forces the chat assistant onto its offline fallback
engine. Coverage: sanitizers/parsers, password+session tokens, RBAC matrix,
patient/appointment/encounter/lab validation, double-booking conflicts,
soft delete + restore, audit trail, document upload, import validation &
quarantine codes, synthetic mode, readmission linking, quarantine
resolve/dismiss, KPI math on a controlled dataset, de-identification masking
(API + exports), staff & patient-portal chat actions, file parsing (CSV
aliases, JSON, JSONL, FHIR), user management, exports.

## Containers

```bash
podman build -t localhost/pms-app:latest   -f deploy/Containerfile.app   .
podman build -t localhost/pms-nginx:latest -f deploy/Containerfile.nginx .
```

The app image bakes a fully seeded SQLite DB into `/opt/pms/data`; on start
the entrypoint copies it into the mounted `/data` volume (lock-guarded, so
only the first replica seeds). The nginx image serves the SPA and renders its
upstream config from `APP_UPSTREAM_SERVERS` via the official envsubst
template.

### Live demo on the lab container host (podman)

```bash
./deploy/demo-podman.sh        # PUBLISH_PORT=7002 to change the port
```

Creates a pod with **3 app replicas + nginx LB** sharing one volume, publishes
it on port **7001** (lab preview tab), and waits until the full chain
(nginx → app → DB) is ready. Proof of load balancing:

```bash
podman logs pms-nginx | grep upstream=     # rotates across :8001-:8003
```

### Chat assistant LLM (Care Assist)

Both chat assistants (staff and patient portal) are LLM-driven but **degrade
gracefully**: with no `MODEL_API_KEY`, or if the model is unreachable, they use
a built-in rule-based engine, so the UI always works offline.

- `MODEL_API_KEY` enables the live model. `deploy/demo-podman.sh` forwards it
  from your shell when present; in Kubernetes it comes from the `pms-secrets`
  secret (`50-secret.example.yaml`).
- The model service (`model.delllabs.local`) uses a lab-internal CA that
  certifi does not ship, so `Containerfile.app` bundles `deploy/lab-ca.crt`
  with certifi into `/opt/pms/ca-bundle.crt` and points `SSL_CERT_FILE` at it.
  Without this the containers silently fall back.
- Chain-of-thought is **off by default** (`PMS_LLM_THINKING=false`): the Qwen3
  reasoning model otherwise rambles (30k+ chars), exhausting `max_tokens` and
  returning a null reply. Set `PMS_LLM_THINKING=true` to re-enable reasoning.
  Other knobs: `PMS_LLM_BASE_URL`, `PMS_LLM_MODEL`, `PMS_LLM_MAX_TOKENS`,
  `PMS_LLM_TIMEOUT`.
- Each turn runs a **multi-round tool loop** (up to 3 model calls): after tools
  execute, the model sees the results and can call more tools (e.g. list
  requests → cancel by id) or write its final reply. The patient context also
  lists open requests and upcoming appointments **with their ids**, so a
  uniquely-matching cancel ("cancel my physio appointment") happens in the
  same turn instead of bouncing back a clarifying question.

## Kubernetes

All manifests are in `deploy/k8s/` (namespace `pms`):

| file | what |
|------|------|
| `00-namespace.yaml` | namespace |
| `10-configmap-nginx.yaml` | nginx template; upstream = `server pms-app:8000;` (Service DNS) |
| `20-pvc.yaml` | `pms-data` RWX PVC for SQLite/uploads/session key |
| `30-app-deployment.yaml` | 3 replicas, probes on `/api/readyz` + `/api/healthz`, uid/fsGroup 10001, optional `MODEL_API_KEY` from secret |
| `31-app-service.yaml` | ClusterIP :8000 |
| `32-app-hpa.yaml` | HPA 3→6 on CPU 70% |
| `40-nginx-deployment.yaml` | 2 LB replicas, config from ConfigMap |
| `41-nginx-service.yaml` | NodePort :30080 |
| `42-ingress.yaml` | optional Ingress |
| `50-secret.example.yaml` | `MODEL_API_KEY` for the chat LLM (optional) |

```bash
# 1. build & push the images to your registry, then edit the two image: lines
podman build -f deploy/Containerfile.app   -t registry.example.com/pms-app:v1 .
podman build -f deploy/Containerfile.nginx -t registry.example.com/pms-nginx:v1 .
podman push registry.example.com/pms-app:v1
podman push registry.example.com/pms-nginx:v1

# 2. (optional) chat LLM key
kubectl -n pms create secret generic pms-secrets --from-literal=MODEL_API_KEY='sk-...'

# 3. apply in order
kubectl apply -f deploy/k8s/00-namespace.yaml
kubectl apply -f deploy/k8s/10-configmap-nginx.yaml
kubectl apply -f deploy/k8s/20-pvc.yaml
kubectl apply -f deploy/k8s/30-app-deployment.yaml
kubectl apply -f deploy/k8s/31-app-service.yaml
kubectl apply -f deploy/k8s/32-app-hpa.yaml
kubectl apply -f deploy/k8s/40-nginx-deployment.yaml
kubectl apply -f deploy/k8s/41-nginx-service.yaml
kubectl apply -f deploy/k8s/42-ingress.yaml   # optional
```

Notes:

- The PVC needs **ReadWriteMany** storage (NFS/CephFS/Longhorn/EFS). On a
  single-node cluster (kind/minikube/k3s) RWO also works. For large
  production deployments, replace SQLite with managed Postgres and drop the
  PVC — the schema is portable SQL.
- Scaling: `kubectl scale deploy/pms-app -n pms --replicas=5` — new replicas
  pick up the shared DB automatically; nginx/Service spread traffic. The HPA
  does this on CPU pressure.

## Import & quarantine workflow

1. **Imports tab** → upload a CSV/JSON/JSONL/FHIR file (admin only), choose
   `real` or `synthetic` mode.
2. Rows with errors are **quarantined** (never silently dropped); warning-only
   rows are imported and recorded.
3. **Quarantine tab** → inspect issues per row, then either
   *fix with corrections* (edits are re-validated before insert) or *dismiss*.
4. Every import batch is listed under Imports with counts; everything is
   audited.

Recognized CSV header aliases include `surname/family/given/forename`,
`hospital_number/chart_number`, `date_of_birth/birthdate`, `gender`,
`telephone/mobile`, `icd10`, `loinc`, etc. — see `ALIASES` in
`app/filesource.py`. FHIR Bundles map `Patient/Encounter/Condition/
MedicationRequest/Appointment/Observation` automatically.

## API overview

Auth: `POST /api/login` (sets an HTTP-only signed session cookie),
`POST /api/logout`, `GET /api/me`, `GET /api/healthz`, `GET /api/readyz`.

Resources (list/get/create/update/delete as roles allow): `/api/patients`,
`/api/encounters`, `/api/diagnoses`, `/api/medications`, `/api/appointments`,
`/api/lab_results`, plus `/api/patients/{id}/documents`,
`/api/patients/{id}/history`, `/api/appointments/{id}/status`,
`/api/imports`, `/api/quarantine`, `/api/quarantine/{id}/resolve`,
`/api/audit`, `/api/kpis`, `/api/settings`, `/api/settings/deidentify`,
`/api/users`, `/api/export/{entity}.{csv|json}`, `/api/chat`.

Patient portal (patient session via `POST /api/portal/verify` with MRN + DOB;
separate cookie from staff): `/api/portal/me`, `/api/portal/logout`,
`/api/portal/requests` (list/create), `/api/portal/requests/{id}/cancel`,
`/api/portal/appointments/{id}/cancel` (patient cancels a scheduled appointment),
`/api/portal/invoices` (patient's own invoices + outstanding summary),
`/api/portal/chat` (Care Assist — patient-scoped service/request helper).
Staff request queue: `/api/requests` (list/filter),
`/api/requests/{id}/review` (accept/reject/fulfil),
`/api/requests/{id}/schedule` (books an appointment).
Staff billing: `/api/invoices` (list/filter by status incl. derived
`overdue`, search, global summary), `/api/invoices/{id}/pay` (full or
partial payment; admin + reception only). Portal page: `GET /portal`.

## Project layout

```
app/            FastAPI app: main.py (routes), ingest.py, filesource.py,
                kpis.py, chat.py (staff Care Assist), portal_chat.py (patient
                Care Assist), deidentify.py, auth.py, sanitize.py, db.py,
                migrations/001_init.sql · 002_service_requests.sql ·
                003_invoices.sql
static/         vanilla-JS SPA (dashboard, patients, appointments, imports,
                quarantine, audit, users, settings, chat popup) + patient
                portal (portal.html / portal.js)
scripts/        export_health.py · seed.py · migrate.py · entrypoint.py
seed_export/    CSVs exported from the lab `health` sample (source data)
tests/          pytest suite (127 tests, offline)
deploy/         Containerfile.app · Containerfile.nginx · nginx/ · k8s/ ·
                lab-ca.crt (lab CA so containers can reach the model service) ·
                demo-podman.sh
```