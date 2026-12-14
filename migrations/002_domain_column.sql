DO $$
BEGIN
    IF to_regclass('{table_name}') IS NOT NULL THEN
        EXECUTE 'ALTER TABLE {table_name} ADD COLUMN IF NOT EXISTS domain TEXT NOT NULL DEFAULT ''default''';
        EXECUTE 'CREATE INDEX IF NOT EXISTS {domain_index} ON {table_name} (domain)';
    END IF;
END;
$$;
