-- Optional Source C setup: govern site imagery in Snowflake.
-- Create an SSE-encrypted stage (client-side encryption makes URLs unreadable),
-- a catalog table, and register each COG after upload.
-- The QGIS plugin opens items via GET_PRESIGNED_URL + /vsicurl/.

-- Adjust database/schema names for your account.
CREATE SCHEMA IF NOT EXISTS PUBLIC;

CREATE STAGE IF NOT EXISTS IMAGERY_STAGE
  ENCRYPTION = (TYPE = 'SNOWFLAKE_SSE')
  DIRECTORY = (ENABLE = TRUE);

CREATE TABLE IF NOT EXISTS IMAGERY_ITEMS (
  ITEM_ID        VARCHAR PRIMARY KEY,
  SITE           VARCHAR NOT NULL,
  ACQUISITION_DATE DATE NOT NULL,
  STAGE_PATH     VARCHAR NOT NULL,  -- relative path on IMAGERY_STAGE
  SRID           NUMBER,            -- mine-grid SRID (often 0)
  TITLE          VARCHAR,
  CREATED_AT     TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP()
);

-- Example: after PUT file://site_2026-01-15.tif @IMAGERY_STAGE/morenci/
-- INSERT INTO IMAGERY_ITEMS (ITEM_ID, SITE, ACQUISITION_DATE, STAGE_PATH, SRID, TITLE)
-- VALUES ('morenci-20260115', 'Morenci', '2026-01-15', 'morenci/site_2026-01-15.tif', 0, 'Morenci Jan 2026');

-- Presigned URL (1 hour). The plugin also calls this directly.
-- SELECT GET_PRESIGNED_URL(@IMAGERY_STAGE, 'morenci/site_2026-01-15.tif', 3600);
