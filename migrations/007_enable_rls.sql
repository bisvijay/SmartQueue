-- Migration 007: Enable Row-Level Security on all app tables.
--
-- Supabase Security Advisor flags every public table without RLS as
-- publicly accessible (rls_disabled_in_public): anyone holding the
-- project URL and the public anon key could read/write the table through
-- the PostgREST API. The app never uses PostgREST or the anon key - it
-- connects directly to Postgres as the table owner, and the owner
-- bypasses RLS - so enabling RLS with NO policies closes the API door
-- without changing app behaviour. Do not add permissive policies.
-- The DO block skips tables that do not exist yet, so the same script
-- runs cleanly on projects that have not applied every migration.
DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY[
        'media_assets', 'accounts', 'providers', 'provider_services',
        'provider_hours', 'provider_hour_exceptions', 'provider_favorites',
        'queue_visits', 'queue_events', 'daily_queue_metrics',
        'provider_reviews', 'provider_photos', 'advertisements',
        'ad_media', 'ad_events', 'customer_reviews'
    ]
    LOOP
        IF EXISTS (
            SELECT 1 FROM information_schema.tables
            WHERE table_schema = 'public' AND table_name = t
        ) THEN
            EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t);
        END IF;
    END LOOP;
END $$;
