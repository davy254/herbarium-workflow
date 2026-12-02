-- 001_init.sql  ·  Herbarium Workflow: shared team database (Neon / PostgreSQL)
-- Applied once by migrate.py. Never edit this file after it has been applied;
-- put later changes in 002_*.sql, 003_*.sql, ...

-- ─── Lifecycle of a specimen ────────────────────────────────────────────────
--   processing    claimed by a user, extraction running
--   needs_review  extracted but flagged (no coordinates, MGRS mismatch, ...)
--   processed     reviewed, ready for the next BRAHMS export
--   exported      included in an export batch
--   in_brahms     confirmed by importing a BRAHMS export
--   left_out      skipped on purpose; a note is REQUIRED
--   failed        extraction crashed; can be retried
CREATE TYPE specimen_status AS ENUM (
  'processing', 'needs_review', 'processed',
  'exported', 'in_brahms', 'left_out', 'failed'
);

-- ─── Users (accounts are created by an admin; there is no sign-up) ──────────
CREATE TABLE users (
  id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  email         text NOT NULL,
  name          text NOT NULL,
  password_hash text NOT NULL,
  role          text NOT NULL DEFAULT 'member' CHECK (role IN ('admin', 'member')),
  is_active     boolean NOT NULL DEFAULT true,
  created_at    timestamptz NOT NULL DEFAULT now()
);
-- case-insensitive unique email
CREATE UNIQUE INDEX users_email_lower_idx ON users (lower(email));

-- ─── Export batches (one row per "Export to BRAHMS" click) ──────────────────
CREATE TABLE export_batches (
  id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  created_by     uuid REFERENCES users(id),
  created_at     timestamptz NOT NULL DEFAULT now(),
  label          text,
  specimen_count int NOT NULL DEFAULT 0
);

-- ─── Specimens ──────────────────────────────────────────────────────────────
-- Images are NOT stored here. Users keep the photos on their own computers,
-- named <barcode>.<ext>, which is how BRAHMS links an image to its record.
CREATE TABLE specimens (
  id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),

  -- identity
  barcode         text NOT NULL UNIQUE CHECK (length(barcode) BETWEEN 1 AND 20),
  image_filename  text NOT NULL UNIQUE,     -- barcode.jpg : BRAHMS image link key
  sha256          char(64) NOT NULL UNIQUE, -- fingerprint of the original photo
  original_name   text,                     -- file name the user uploaded
  institute_code  text NOT NULL DEFAULT 'DRSRS',

  -- workflow
  status          specimen_status NOT NULL DEFAULT 'processing',
  status_note     text,                     -- why left out / why failed
  claimed_by      uuid REFERENCES users(id),
  claimed_at      timestamptz,
  export_batch_id uuid REFERENCES export_batches(id),
  version         int NOT NULL DEFAULT 1,   -- optimistic locking (409 on conflict)

  -- taxonomy
  species         text,
  author          text,
  family          text,

  -- collection event
  collector       text,
  field_number    text,
  collected_date  text,
  day             text,
  month           text,
  year            text,

  -- place
  locality_raw    text,
  locality_used   text,
  geo_source      text,
  lat             double precision,
  lon             double precision,
  recorded_mgrs   text,
  final_mgrs      text,
  grid_scheme     text,
  elevation_m     numeric(7,1)
                  CHECK (elevation_m IS NULL OR elevation_m BETWEEN -500 AND 9000),

  -- description
  habitat         text,
  habit           text,

  -- provenance
  extraction_method text,
  final_note        text,
  extra             jsonb NOT NULL DEFAULT '{}',  -- cross-check details, raw extraction

  -- bookkeeping
  created_by      uuid REFERENCES users(id),
  updated_by      uuid REFERENCES users(id),
  created_at      timestamptz NOT NULL DEFAULT now(),
  updated_at      timestamptz NOT NULL DEFAULT now(),

  -- The database itself refuses a left-out specimen without a reason.
  CONSTRAINT left_out_needs_note
    CHECK (status <> 'left_out' OR length(btrim(coalesce(status_note, ''))) > 0)
);

CREATE INDEX specimens_status_idx  ON specimens (status);
CREATE INDEX specimens_claimed_idx ON specimens (claimed_by)
  WHERE status IN ('processing', 'needs_review');
CREATE INDEX specimens_batch_idx   ON specimens (export_batch_id);
-- soft-duplicate lookup: "same collector + field number" on a re-photographed sheet
CREATE INDEX specimens_collector_fieldno_idx
  ON specimens (lower(collector), lower(field_number));

-- keep updated_at honest on every UPDATE
CREATE FUNCTION touch_updated_at() RETURNS trigger AS $$
BEGIN
  NEW.updated_at = now();
  RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER specimens_touch_updated_at
  BEFORE UPDATE ON specimens
  FOR EACH ROW EXECUTE FUNCTION touch_updated_at();

-- ─── Audit trail: every status change, who did it, and why ──────────────────
CREATE TABLE specimen_events (
  id          bigserial PRIMARY KEY,
  specimen_id uuid NOT NULL REFERENCES specimens(id) ON DELETE CASCADE,
  user_id     uuid REFERENCES users(id),
  from_status specimen_status,
  to_status   specimen_status,
  note        text,
  created_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX specimen_events_specimen_idx ON specimen_events (specimen_id, created_at);
