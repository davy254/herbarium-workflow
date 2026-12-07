-- Which upload (one drop or file selection in the browser) a specimen came from.
-- The Team queue and the Processed specimens table use it to give specimens that were
-- added together the same row colour. Older specimens have no upload id (NULL).
ALTER TABLE specimens ADD COLUMN upload_id uuid;
CREATE INDEX specimens_upload_id_idx ON specimens (upload_id);
