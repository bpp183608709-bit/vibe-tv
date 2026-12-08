-- config_audit.source gains 'migrate' (2026-12-08).
--
-- The 0 → 720 rewrite of `daily_by_weekday` (server/tools/migrate_daily_zero.py) is neither the phone
-- nor the television pushing a setting: it is a one-off script changing what a stored number means.
-- The row it leaves behind has to say so, otherwise "why did this device's Monday go from 0 to 720"
-- would be answered with a lie about who wrote it.
--
-- SQLite has the CHECK constraint inside its CREATE TABLE, so there the new value comes with the
-- schema file; this ALTER is MySQL's.
ALTER TABLE config_audit
    MODIFY source ENUM('h5','tv','migrate') NOT NULL;
