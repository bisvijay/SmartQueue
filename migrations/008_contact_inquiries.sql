-- Contact-page inquiries: messages visitors send from the /contact form.
-- Everything about the inquiry (name, email, phone, message) lives in
-- app_data; the table itself only carries the id and creation time,
-- following the ad_events pattern.
CREATE TABLE IF NOT EXISTS contact_inquiries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    created_at timestamptz NOT NULL DEFAULT now(),
    app_data jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS contact_inquiries_created_idx
    ON contact_inquiries (created_at DESC);
-- Migration 007 enables RLS only on tables that exist when it runs, so a
-- table created afterwards must enable it itself (no policies: the app
-- connects as the table owner, which bypasses RLS).
ALTER TABLE contact_inquiries ENABLE ROW LEVEL SECURITY;
