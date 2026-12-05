CREATE TABLE IF NOT EXISTS voice2ticket_visits (
    id text PRIMARY KEY,
    data jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
