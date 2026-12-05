-- Countercheck schema, Round 1. Safe to run many times (IF NOT EXISTS everywhere).
-- Run with:  python -m app.db.migrate

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- pgvector: Neon has it. If a local Postgres lacks it, we skip the vector column instead of failing.
DO $$ BEGIN
  CREATE EXTENSION IF NOT EXISTS vector;
EXCEPTION WHEN OTHERS THEN
  RAISE NOTICE 'pgvector not available here; doc_chunks.embedding will be skipped';
END $$;

-- ---------- access ----------
CREATE TABLE IF NOT EXISTS orgs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL
);
CREATE TABLE IF NOT EXISTS roles (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id),
  name text NOT NULL,
  approval_limit_inr numeric NOT NULL DEFAULT 0,
  UNIQUE (org_id, name)
);
CREATE TABLE IF NOT EXISTS users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id),
  role_id uuid NOT NULL REFERENCES roles(id),
  email text NOT NULL UNIQUE,
  name text NOT NULL,
  password_hash text NOT NULL,
  is_admin boolean NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS skills (
  id text PRIMARY KEY,                       -- e.g. auditor.cartel_lens
  agent text NOT NULL,
  name text NOT NULL,
  description text NOT NULL,
  irreversible boolean NOT NULL DEFAULT false,
  status text NOT NULL DEFAULT 'real',       -- real | stub
  version text NOT NULL DEFAULT '1.0.0'
);
CREATE TABLE IF NOT EXISTS role_skill_access (
  role_id uuid NOT NULL REFERENCES roles(id),
  skill_id text NOT NULL REFERENCES skills(id),
  level smallint NOT NULL DEFAULT 0,         -- 0 off, 1 view, 2 run, 3 run + approve
  PRIMARY KEY (role_id, skill_id)
);
CREATE TABLE IF NOT EXISTS role_data_scopes (
  role_id uuid NOT NULL REFERENCES roles(id),
  scope text NOT NULL,                       -- projects | vendor_prices | vendor_email
  value text NOT NULL,                       -- all | assigned | hidden | visible
  PRIMARY KEY (role_id, scope)
);
CREATE TABLE IF NOT EXISTS api_keys (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id),
  role_id uuid NOT NULL REFERENCES roles(id),
  name text NOT NULL,
  key_prefix text NOT NULL,
  key_hash text NOT NULL UNIQUE,
  daily_quota integer NOT NULL DEFAULT 500,
  revoked boolean NOT NULL DEFAULT false,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS api_key_usage (
  api_key_id uuid NOT NULL REFERENCES api_keys(id),
  day date NOT NULL,
  calls integer NOT NULL DEFAULT 0,
  PRIMARY KEY (api_key_id, day)
);

-- ---------- domain ----------
CREATE TABLE IF NOT EXISTS projects (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id),
  name text NOT NULL,
  meta jsonb NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS project_members (
  project_id uuid NOT NULL REFERENCES projects(id),
  user_id uuid NOT NULL REFERENCES users(id),
  PRIMARY KEY (project_id, user_id)
);
CREATE TABLE IF NOT EXISTS vendors (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id),
  name text NOT NULL,
  short text NOT NULL,                       -- A, B, C, D in the demo
  email text,
  phone text,
  on_time_rate numeric                       -- from track record, 0..1
);
CREATE TABLE IF NOT EXISTS packages (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  name text NOT NULL,
  stage text NOT NULL DEFAULT 'bids_in',
  need_by date,
  estimate_inr numeric,
  rfq_text text NOT NULL DEFAULT ''          -- the buyer's own wording, removed before text matching
);
CREATE TABLE IF NOT EXISTS documents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  kind text NOT NULL,                        -- bid | spec | email | delivery_note
  filename text NOT NULL,
  sha256 text NOT NULL,
  content bytea NOT NULL,
  pdf_meta jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS doc_chunks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  document_id uuid NOT NULL REFERENCES documents(id),
  page integer NOT NULL,
  text text NOT NULL
);
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector') THEN
    ALTER TABLE doc_chunks ADD COLUMN IF NOT EXISTS embedding vector(768);
  END IF;
END $$;
CREATE TABLE IF NOT EXISTS bids (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  package_id uuid NOT NULL REFERENCES packages(id),
  vendor_id uuid NOT NULL REFERENCES vendors(id),
  document_id uuid REFERENCES documents(id),
  total numeric,
  currency text NOT NULL DEFAULT 'INR',
  UNIQUE (package_id, vendor_id)
);
CREATE TABLE IF NOT EXISTS bid_lines (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  bid_id uuid NOT NULL REFERENCES bids(id),
  line_no integer NOT NULL,
  item_code text NOT NULL,
  description text NOT NULL,
  kind text NOT NULL,                        -- equipment | labour
  qty numeric NOT NULL,
  unit text NOT NULL,
  unit_price numeric,                        -- NULL = excluded / not quoted
  status text NOT NULL DEFAULT 'included',   -- included | excluded | not_mentioned
  page integer,
  UNIQUE (bid_id, line_no)
);
CREATE TABLE IF NOT EXISTS purchase_orders (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  package_id uuid NOT NULL REFERENCES packages(id),
  vendor_id uuid NOT NULL REFERENCES vendors(id),
  item text NOT NULL,
  amount_inr numeric NOT NULL,
  need_by date NOT NULL,
  promised_date date NOT NULL,
  criticality numeric NOT NULL DEFAULT 0.5,
  expedite_fee_share numeric NOT NULL DEFAULT 0.1,
  status text NOT NULL DEFAULT 'open',
  state jsonb NOT NULL DEFAULT '{}'          -- follow-ups sent, escalated, alt quote...
);
CREATE TABLE IF NOT EXISTS vendor_messages (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  vendor_id uuid NOT NULL REFERENCES vendors(id),
  po_id uuid REFERENCES purchase_orders(id),
  package_id uuid REFERENCES packages(id),
  direction text NOT NULL,                   -- out | in
  body text NOT NULL,
  hedge numeric,
  at timestamptz NOT NULL DEFAULT now()
);

-- ---------- work ----------
CREATE TABLE IF NOT EXISTS jobs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid REFERENCES projects(id),
  goal text NOT NULL,
  template text,
  status text NOT NULL DEFAULT 'queued',     -- queued running waiting_human waiting_external done failed cancelled
  principal jsonb NOT NULL,                  -- who started it: {kind, id, role_id}
  permission_snapshot jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS job_steps (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id uuid NOT NULL REFERENCES jobs(id),
  step_key text NOT NULL,                    -- s1, s2 ...
  skill_id text NOT NULL REFERENCES skills(id),
  input jsonb NOT NULL DEFAULT '{}',
  depends_on text[] NOT NULL DEFAULT '{}',
  status text NOT NULL DEFAULT 'pending',    -- pending ready running done waiting_human waiting_external failed
  attempt integer NOT NULL DEFAULT 0,
  output jsonb,
  error text,
  idempotency_key text UNIQUE,
  locked_by text,
  locked_until timestamptz,
  wake_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (job_id, step_key)
);
CREATE INDEX IF NOT EXISTS job_steps_ready ON job_steps (status, created_at);
CREATE TABLE IF NOT EXISTS findings (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id uuid REFERENCES jobs(id),
  step_id uuid REFERENCES job_steps(id),
  project_id uuid REFERENCES projects(id),
  skill_id text NOT NULL,
  kind text NOT NULL,
  title text NOT NULL,
  payload jsonb NOT NULL DEFAULT '{}',
  confidence numeric,
  needs_human boolean NOT NULL DEFAULT false,
  reason text,
  sources jsonb NOT NULL DEFAULT '[]',
  status text NOT NULL DEFAULT 'open',       -- open dismissed resolved
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS approvals (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  finding_id uuid REFERENCES findings(id),
  job_id uuid REFERENCES jobs(id),
  step_id uuid REFERENCES job_steps(id),
  action text NOT NULL,                      -- send_question | send_followup | expedite | switch_vendor
  payload jsonb NOT NULL DEFAULT '{}',
  amount_inr numeric NOT NULL DEFAULT 0,
  required_count integer NOT NULL DEFAULT 1,
  approved_by uuid[] NOT NULL DEFAULT '{}',
  status text NOT NULL DEFAULT 'pending',    -- pending approved rejected
  reason text,
  created_at timestamptz NOT NULL DEFAULT now(),
  decided_at timestamptz
);
CREATE TABLE IF NOT EXISTS outbox (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  idempotency_key text NOT NULL UNIQUE,
  kind text NOT NULL,                        -- email | notification
  payload jsonb NOT NULL,
  status text NOT NULL DEFAULT 'pending',    -- pending sent failed
  attempts integer NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  sent_at timestamptz
);
CREATE TABLE IF NOT EXISTS notifications (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  finding_id uuid REFERENCES findings(id),
  role_id uuid REFERENCES roles(id),
  level integer NOT NULL DEFAULT 0,
  status text NOT NULL DEFAULT 'open',
  escalate_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- ---------- record ----------
CREATE TABLE IF NOT EXISTS ledger_events (
  id bigserial PRIMARY KEY,
  at timestamptz NOT NULL DEFAULT now(),
  project_id uuid,
  actor_type text NOT NULL,                  -- user | api_key | agent | system
  actor_id text NOT NULL,
  event_type text NOT NULL,
  subject text NOT NULL,
  payload jsonb NOT NULL DEFAULT '{}',
  prev_hash text,
  hash text NOT NULL
);
CREATE TABLE IF NOT EXISTS trace_spans (
  span_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  parent_span_id uuid,
  job_id uuid,
  step_id uuid,
  lane text NOT NULL,                        -- conductor auditor tracker receiver scout herald human llm model
  name text NOT NULL,
  started_at timestamptz NOT NULL,
  ended_at timestamptz,
  status text NOT NULL DEFAULT 'ok',
  decision jsonb,
  attrs jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS trace_spans_job ON trace_spans (job_id, started_at);
CREATE TABLE IF NOT EXISTS llm_cache (
  key text PRIMARY KEY,
  model text NOT NULL,
  response jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS llm_calls (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id uuid,
  step_id uuid,
  skill_id text,
  provider text NOT NULL,
  model text NOT NULL,
  task text NOT NULL,
  tokens_in integer NOT NULL DEFAULT 0,
  tokens_out integer NOT NULL DEFAULT 0,
  cache_hit boolean NOT NULL DEFAULT false,
  replay boolean NOT NULL DEFAULT false,
  latency_ms integer NOT NULL DEFAULT 0,
  error text,
  at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS replays (
  task text NOT NULL,
  key text NOT NULL,                         -- usually the llm_cache key
  response jsonb NOT NULL,
  PRIMARY KEY (task, key)
);

-- =====================================================================================
-- Phase 3 additions: web data, sandbox runs, artifacts, email ids, schedule, candidates
-- Everything scraped or produced by scripts has an expires_at and is deleted by cleanup_loop.
-- =====================================================================================
CREATE TABLE IF NOT EXISTS web_pages (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id uuid,
  step_id uuid,
  query text,
  url text NOT NULL,
  title text,
  content text NOT NULL,
  bytes integer NOT NULL DEFAULT 0,
  fetched_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS web_pages_expires ON web_pages (expires_at);
CREATE TABLE IF NOT EXISTS sandbox_runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id uuid,
  step_id uuid,
  skill_id text,
  backend text NOT NULL,                     -- e2b | unavailable
  code text NOT NULL,
  stdout text,
  stderr text,
  exit_code integer,
  duration_ms integer,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS work_artifacts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  job_id uuid,
  step_id uuid,
  sandbox_run_id uuid REFERENCES sandbox_runs(id) ON DELETE SET NULL,
  kind text NOT NULL,                        -- input | output | table | chart
  name text NOT NULL,
  mime text NOT NULL DEFAULT 'application/json',
  content jsonb,
  bytes integer NOT NULL DEFAULT 0,
  keep boolean NOT NULL DEFAULT false,       -- true = a person pinned it; cleanup skips it
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS work_artifacts_expires ON work_artifacts (expires_at) WHERE NOT keep;
ALTER TABLE vendor_messages ADD COLUMN IF NOT EXISTS subject text;
ALTER TABLE vendor_messages ADD COLUMN IF NOT EXISTS to_email text;
ALTER TABLE vendor_messages ADD COLUMN IF NOT EXISTS gmail_message_id text;
ALTER TABLE vendor_messages ADD COLUMN IF NOT EXISTS gmail_thread_id text;
ALTER TABLE vendor_messages ADD COLUMN IF NOT EXISTS delivery text NOT NULL DEFAULT 'simulated';  -- simulated | sent | received | blocked
CREATE UNIQUE INDEX IF NOT EXISTS vendor_messages_gmail_id ON vendor_messages (gmail_message_id) WHERE gmail_message_id IS NOT NULL;
CREATE TABLE IF NOT EXISTS vendor_candidates (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  package_id uuid REFERENCES packages(id),
  job_id uuid,
  name text NOT NULL,
  website text,
  city text,
  why text,
  sources jsonb NOT NULL DEFAULT '[]',
  found_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS schedule_activities (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  project_id uuid NOT NULL REFERENCES projects(id),
  code text NOT NULL,
  name text NOT NULL,
  duration_days integer NOT NULL,
  depends_on text[] NOT NULL DEFAULT '{}',
  po_id uuid REFERENCES purchase_orders(id),
  UNIQUE (project_id, code)
);

-- phase 3b: say WHY an email was not sent
ALTER TABLE vendor_messages ADD COLUMN IF NOT EXISTS delivery_note text;
DELETE FROM llm_cache WHERE coalesce(response->>'text', '') = '';

-- phase 4: agents that wake up on their own
CREATE TABLE IF NOT EXISTS agent_schedules (
  agent text NOT NULL,
  task text NOT NULL,
  title text NOT NULL,
  every_minutes integer NOT NULL,
  enabled boolean NOT NULL DEFAULT true,
  next_run_at timestamptz NOT NULL DEFAULT now(),
  last_run_at timestamptz,
  last_summary text,
  last_status text,
  PRIMARY KEY (agent, task)
);
CREATE TABLE IF NOT EXISTS agent_wakeups (
  id bigserial PRIMARY KEY,
  agent text NOT NULL,
  task text NOT NULL,
  reason text NOT NULL,                      -- schedule | event | manual | restart
  trigger text,                              -- what woke it, in words
  at timestamptz NOT NULL DEFAULT now(),
  job_ids uuid[] NOT NULL DEFAULT '{}',
  summary text,
  status text NOT NULL DEFAULT 'ok'          -- ok | idle | error
);
CREATE INDEX IF NOT EXISTS agent_wakeups_at ON agent_wakeups (at DESC);
ALTER TABLE approvals ADD COLUMN IF NOT EXISTS pushed_at timestamptz;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS notified_at timestamptz;

-- phase 4: lead-time history (synthetic, labelled) and Telegram links
CREATE TABLE IF NOT EXISTS delivery_history (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  vendor_id uuid NOT NULL REFERENCES vendors(id) ON DELETE CASCADE,
  item_kind text NOT NULL,             -- switchgear | busduct | panel | accessory
  promised_days int NOT NULL,
  actual_days int NOT NULL,
  delivered_on date NOT NULL,
  source text NOT NULL DEFAULT 'synthetic'
);
CREATE TABLE IF NOT EXISTS telegram_links (chat_id bigint PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  username text, linked_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS telegram_link_codes (code text PRIMARY KEY, user_id uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  expires_at timestamptz NOT NULL);

-- phase 5: what each Telegram message was about, so a reply acts on that exact message
CREATE TABLE IF NOT EXISTS telegram_messages (chat_id bigint NOT NULL, message_id bigint NOT NULL, kind text NOT NULL, ref text,
  created_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (chat_id, message_id));

-- phase 5: records from other systems (goods receipts, invoices) and the links between them
ALTER TABLE vendors ADD COLUMN IF NOT EXISTS gstin text;
CREATE TABLE IF NOT EXISTS goods_receipts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id),
  grn_no text NOT NULL,
  received_on date NOT NULL,
  description text NOT NULL,
  qty numeric NOT NULL,
  unit text NOT NULL,
  supplier_text text NOT NULL,
  source text NOT NULL DEFAULT 'synthetic'
);
CREATE TABLE IF NOT EXISTS invoices (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id),
  invoice_no text NOT NULL,
  invoice_date date NOT NULL,
  supplier_gstin text,
  supplier_text text NOT NULL,
  line_description text NOT NULL,
  qty numeric NOT NULL,
  unit text NOT NULL,
  amount_inr numeric NOT NULL,
  source text NOT NULL DEFAULT 'synthetic'
);
CREATE TABLE IF NOT EXISTS record_links (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  org_id uuid NOT NULL REFERENCES orgs(id),
  kind_a text NOT NULL,                      -- purchase_order
  id_a uuid NOT NULL,
  kind_b text NOT NULL,                      -- bid_line | goods_receipt | invoice | vendor_message
  id_b uuid NOT NULL,
  confidence numeric NOT NULL,
  method text NOT NULL,
  reasons jsonb NOT NULL DEFAULT '[]',
  status text NOT NULL DEFAULT 'auto',       -- auto | needs_review | confirmed | rejected
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (org_id, kind_a, id_a, kind_b, id_b)
);

-- Bids that arrive by email: each Gmail message is handled once (status: new, ingested, duplicate, unreadable, no_package, error)
CREATE TABLE IF NOT EXISTS email_intake (
  gmail_message_id text PRIMARY KEY,
  from_email text,
  subject text,
  package_id uuid,
  bid_id uuid,
  status text NOT NULL DEFAULT 'new',
  note text,
  at timestamptz NOT NULL DEFAULT now()
);

-- delivery tracking: drivers share their location for an order (Telegram or a web link)
CREATE TABLE IF NOT EXISTS tracking_links (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  po_id uuid NOT NULL REFERENCES purchase_orders(id) ON DELETE CASCADE,
  code text NOT NULL UNIQUE,
  driver_name text,
  chat_id bigint,
  created_at timestamptz NOT NULL DEFAULT now(),
  last_seen_at timestamptz
);
CREATE TABLE IF NOT EXISTS location_pings (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  po_id uuid NOT NULL REFERENCES purchase_orders(id) ON DELETE CASCADE,
  link_id uuid REFERENCES tracking_links(id) ON DELETE CASCADE,
  lat double precision NOT NULL,
  lon double precision NOT NULL,
  accuracy_m numeric,
  source text NOT NULL,                      -- telegram | telegram_live | web
  at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS location_pings_po_at ON location_pings (po_id, at DESC);
