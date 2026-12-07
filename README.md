# Herbarium MGRS Validator

A team tool for digitizing herbarium specimen labels. A single-file browser front end (`index.html`) reads a photo of a specimen sheet, extracts the taxonomic and collection data, validates or derives its MGRS grid reference, geocodes localities that don't already have coordinates and assigns a unique barcode. A small Flask backend with a PostgreSQL database keeps every specimen, shared by the whole team behind a sign-in. Admins export processed specimens to BRAHMS as time-stamped workbooks and confirm the import.

Built for digitizing Kenyan herbarium collections (originally for DRSRS), but the extraction prompts, geocoding bounds, and known-landmark anchors are the only Kenya-specific pieces — everything else generalizes to other regions with modest edits.

## What it does

- **Vision-based extraction** — sends each label photo to a vision-capable LLM (`qwen3-vl-plus` by default) to read species name, author citation, collector, field number, date, habitat, habit, MGRS grid reference, and every place name mentioned on the label.
- **OCR fallback** — if the vision call fails, falls back to Tesseract OCR (tuned page-segmentation mode for label layouts) plus a text-only LLM pass over the raw OCR text.
- **MGRS cross-validation** — cross-checks the recorded grid reference against a second, narrower vision re-read and a regex scan of the OCR text, and picks the reading that parses cleanly when they disagree.
- **Character-confusion-aware parsing** — corrects common OCR/vision misreads within the numeric easting/northing digits (e.g. `O`/`D`/`Q`→`0`, `I`/`L`→`1`, `B`→`8`) before giving up on a malformed-looking grid reference.
- **AL → AA scheme conversion** — detects and converts legacy AL-scheme 100 km-square lettering to the current AA (WGS84/NGA) scheme, based on the specimen's collection date and a configurable cutoff year. Specimens with an unknown date are left unconverted by default rather than risking a silent, incorrect shift; a per-specimen override is available.
- **Tiered geocoding** — when no MGRS is present on the label, geocodes the extracted locality candidates against GeoNames and Nominatim, trying exact matches on specifically-named places first, then fuzzy matches, then bare generic feature words (river, hill, valley, etc.) as a last resort. Known landmark anchors (Mount Kenya, Tsavo, Maasai Mara, major towns, etc.) are used as a distance sanity check to reject implausible matches, and county/district names on the label are used to disambiguate places with duplicate names.
- **Inline correction** — every extracted field is click-to-edit directly in the results panel, with an explicit "Save corrections" step (nothing auto-saves per keystroke) and a "re-geocode from corrected locality" action.
- **Unique barcode generation** — assigns each processed specimen a unique, randomly-generated barcode (a UUID, compacted to 20 hex characters to fit BRAHMS's field limit) and a matching photo filename, so the barcode, photo, and workbook row all line up for BRAHMS's image importer.
- **Institute code** — tags every specimen with a configurable institute code (defaults to `DRSRS`), written to its own column in the export.
- **Batch processing** — drag/drop or select multiple images; they queue and process one at a time, with every result kept in a running table.
- **Sign-in and roles** — every user signs in with an email and password. Roles are `member` (digitizes specimens) and `admin` (also manages users and exports to BRAHMS).
- **Saved specimens (team queue)** — each processed specimen is saved to the database, so it survives a page reload and is visible to the team. Photos are never uploaded; they stay on the computer that processed them.
- **Status workflow** — every specimen is `processing`, `needs_review`, `processed`, `exported`, `in_brahms`, `left_out` or `failed`. The queue has a tab and a live count for each, a search box, a "mine" filter, and shows 10 rows per page.
- **Safe teamwork** — a specimen being worked on is claimed by one person for 30 minutes, and edits use version numbers, so two people cannot silently overwrite each other. Duplicate photos are detected by their hash.
- **Re-extract** — if the AI could not read a label (or a person wants a fresh reading), the **Re-extract** button on a Processed specimens row or a Team queue row runs the extraction again for the same specimen, keeping its barcode and photo name. It is offered for failed, needs-review and processed specimens. The photo is used straight away if this browser still has it; otherwise you are asked to choose the photo file, and it is checked against the specimen first. Re-extracting replaces the earlier data, including manual corrections, so it asks to confirm unless the specimen failed.
- **Same colour for photos added together** — photos added in one drop or file selection share a row colour and an "Upload N" tag, in both Processed specimens and the Team queue. The upload is saved with each specimen (`upload_id`), so the colours stay grouped after a reload. The numbers themselves are counted per page visit.
- **Leave out** — a specimen that should not go to BRAHMS can be left out. A note is required, and it can be restored later. Every status change is kept in an audit trail.
- **Export batches (admins only)** — "Export to BRAHMS" takes the processed specimens (all of them, or only the ones from the current page), marks them `exported` for the whole team in one step and builds the BRAHMS `.xlsx` workbook. Each export is kept as a batch, so its workbook can be downloaded again at any time.
- **Confirm in BRAHMS (admins only)** — after the workbook is imported into BRAHMS, confirm the whole batch, or paste or load a list of barcodes, to move specimens to `in_brahms`. Exported and in-BRAHMS specimens are locked; only an admin can re-open them back to `processed`.
- **Time-stamped files and progress bars** — workbook names carry the date and time, so a file is never overwritten. Exports, workbook downloads and photo ZIPs show a progress bar.
- **Folders chosen at sign-in** — after signing in, everyone is asked for a **photos folder**, and admins also for an **Excel folder** (Chrome, Edge and Opera). The browser shows only a folder's name, not its full path. The choices are remembered per user in the browser, so after a reload you only click **Allow access**. The header's **Folders** button reopens the dialog, and **Save photos to folder** writes the page's photos (named after their barcodes) into the photos folder.
- **Save your photos before leaving** — photos exist only in the browser tab, so **Sign out** and a keyboard reload (F5, Ctrl+R, Cmd+R) first open a dialog when some photos are unsaved. It offers saving to the photos folder, a ZIP download, leaving without saving, or staying. The browser's own reload button and closing the tab cannot show a custom dialog, so there the browser's standard "Leave site?" warning appears instead.
- **Responsive layout** — the page works on phones, tablets and desktops: panels stack, the header and status bar wrap, tables scroll sideways inside their box, and less important columns are hidden on narrow screens.
- **Save to a folder** — in Chrome, Edge and Opera the export dialog asks which folder to save the workbook (and, optionally, the batch photos in a `photos` subfolder) into. Other browsers download normally.

## Quick start

The front end is a single static HTML file with no build step. The backend must be running first (see below).

1. Set up the backend and create the first admin account (see **Backend setup**).
2. Serve `index.html` locally, **or** host it anywhere static:
   ```bash
   python3 -m http.server 8000
   # then open http://localhost:8000/index.html
   ```
3. Sign in. Admins can add team members from the **Team** button.
4. Click **Test connection** to confirm the backend is reachable.
5. Drop in one or more specimen photos and let them process. Finished specimens appear in **Processed specimens** and in the **Team queue**.

> Opening the file with `file://` works for most features, but serving it over `http://localhost` avoids browser restrictions. Folder saving needs `http://localhost` or HTTPS.

## How it is organized on the page

1. **Processed specimens** — this session's results, with the photos on this computer.
2. **Team queue** — everything saved in the database, with status tabs, filters, paging, Leave out, and Re-open for admins.
3. **Export batches** — admins only. Lists every export with its workbook file name, status and actions: Workbook, Photos (ZIP), View, Confirm in BRAHMS.

Empty result fields show greyed placeholder text instead of dashes, and empty fields are highlighted green so missing data is easy to spot.

## Backend setup

The browser never calls an LLM provider directly (that would expose an API key). It calls the backend, which also holds the sign-in, the database and the export logic. Files in the repository:

| File | Purpose |
|---|---|
| `backend.py` | Flask app: `/api/chat` (LLM proxy, sign-in required by default), `/api/health`, registers the blueprints below |
| `auth.py`, `auth_routes.py` | Password hashing, JWT sign-in, `login_required` / `admin_required`, user management (`/api/admin/users`) |
| `specimens_routes.py` | Saving, editing, claiming, status changes, the queue and its summary counts, audit trail |
| `export_routes.py` | Export batches and BRAHMS import confirmation (admin only) |
| `db.py`, `migrate.py`, `migrations/` (`001_init.sql`, `002_upload_id.sql`) | PostgreSQL connection pool and the schema |
| `create_admin.py` | Creates the first admin (or resets an admin's password) |
| `scripts/` | Smoke tests to run against a real server and database |

Setup:

1. Create a PostgreSQL database (for example on [Neon](https://neon.tech)).
2. Set environment variables (Render dashboard, or a local `.env` file):

   | Variable | Purpose |
   |---|---|
   | `DATABASE_URL` | PostgreSQL connection string |
   | `JWT_SECRET` | Random secret, at least 32 characters, used to sign logins |
   | `MULE_API_KEY` | Key for the LLM provider |
   | `CORS_ORIGINS` | Optional: comma-separated list of allowed front-end origins |
   | `REQUIRE_LOGIN_FOR_CHAT` | Optional: set to `false` to allow `/api/chat` without sign-in (default `true`) |

3. Install and prepare:
   ```bash
   pip install -r requirements.txt
   python migrate.py          # creates or updates the tables (run it again after every update that adds a file to migrations/)
   python create_admin.py     # first admin account
   python backend.py          # or deploy with gunicorn
   ```
4. Point `BACKEND_URL` (near the top of the `<script>` block in `index.html`) at your deployment.
5. Optional: run `python scripts/smoke_test_step8.py [backend-url]` as an admin. It exercises the export API on the real database and cleans up after itself, apart from one empty batch labelled "SMOKE TEST (safe to ignore)".

Model IDs used by default (also configurable at the top of the script):

| Constant | Default | Purpose |
|---|---|---|
| `VISION_MODEL` | `qwen3-vl-plus` | Reads the label photo directly |
| `TEXT_MODEL` | `qwen-plus` | OCR-fallback extraction, locality spelling suggestions |

Because the backend is often on a free-tier host (e.g. Render's free plan), the first request after idling can take 20–30 seconds to wake up. The connection test surfaces this rather than failing silently.

## Who can do what

| Action | Member | Admin |
|---|---|---|
| Process and edit specimens, claim, Leave out and restore | Yes | Yes |
| Delete a specimen (**Remove** button in Processed specimens and the Team queue; also deletes its history) | Only ones they added, not while someone else is working on them | Any, except exported ones |
| See the team queue | Yes | Yes |
| Re-open `exported` / `in_brahms` specimens | No | Yes |
| Manage users | No | Yes |
| See export batches, export to BRAHMS, re-download workbooks, confirm imports | No | Yes |

The server enforces this: the export endpoints return 403 for members, and the buttons are hidden for them.

## Exporting to BRAHMS (admins)

1. Make sure the specimens you want are `processed` (review or leave out the rest in the Team queue).
2. Click **Export to BRAHMS…**. Choose all processed specimens or only this page's, add an optional label (for example "Week 49"), and, in Chrome, Edge or Opera, keep **Save into a folder I choose** ticked to pick a folder. Closing the folder picker cancels the export.
3. The specimens become `exported` and locked, and the workbook is saved as `herbarium_brahms_YYYY-MM-DD_HH-MM-SS_label.xlsx`. The batch table shows this file name.
4. Import the workbook into BRAHMS, then click **Confirm in BRAHMS…** on the batch.
5. A later **Workbook** download of the same batch is saved as a new file (`…_re-downloaded_<date>_<time>.xlsx`). If a file with the same name already exists in the chosen folder, a number is added instead of replacing it.
6. **Photos (ZIP)** zips the batch's photos that are on this computer, named to match the workbook. Photos from other computers have to be zipped there. The browser does not remember the chosen folder after a reload.

## Configuration

All of the following are editable directly in the running app (no code changes needed for day-to-day use):

| Setting | Where | Purpose |
|---|---|---|
| **AL → AA cutoff year** | Status bar | Specimens dated before this year are treated as legacy AL-scheme MGRS and converted; on/after, left as current AA scheme. Default `2001` — adjust to match when your region's surveys switched schemes. |
| **Institute code** | Status bar | Identifies the herbarium/institution digitizing the batch (defaults to `DRSRS`). Written into the **Institute Code** column of the exported workbook. Its *current* value is captured into each specimen's record at the moment that specimen is processed, so changing it mid-batch only affects specimens processed afterward. |
| **Grid Scheme override** | Per-specimen, results panel | Forces a specimen's recorded MGRS to be interpreted as AL or AA, overriding the date-based default — useful when a label has no parseable date or the date parsing misfires. |

Code-level configuration (top of the `<script>` block, or the `GEONAMES_USER` constant):

- `BACKEND_URL`, `VISION_MODEL`, `TEXT_MODEL` — see above. The institute code and AL → AA cutoff are saved per specimen, as described above.
- `GEONAMES_USER` — your [GeoNames](https://www.geonames.org/login) account username (free registration; needed for the GeoNames geocoding tier). Nominatim (OpenStreetMap) is used as a fallback and needs no key.
- `KENYA_BOUNDS`, `KENYA_COUNTIES`, `KNOWN_ANCHORS` — adjust or replace these if you're digitizing a different country's collections. `KNOWN_ANCHORS` in particular is what gives the geocoder a sanity-check radius around well-known landmarks; add your own region's equivalents.

## Barcode & filename convention

Each processed specimen is assigned:

- **Barcode:** a randomly-generated, unique ID derived from a UUID (v4), with hyphens stripped and truncated to 20 uppercase hex characters — e.g. `8EA2BB6537E243E09EDF`. That's 80 bits of randomness, far more than enough to avoid collisions across any realistic batch, while fitting within BRAHMS's `SpecimenBarcode` field limit of 20 characters. No prefix or counter is involved, so barcodes need no coordination across sessions, browsers, or collaborators. Editable per-specimen if you need to correct or reassign it.
- **Image filename:** `barcode.<ext>` — the photo is simply named after its specimen's barcode, e.g. `8EA2BB6537E243E09EDF.jpg`.

This filename is written into the exported workbook's **Image Filename** column and is exactly how the photo is named in the downloaded ZIP, so BRAHMS's image importer can match photo files to specimen records directly on import.

## BRAHMS export column mapping

The exported `.xlsx` follows BRAHMS's standard field structure:

- **Taxonomic:** Family *(blank — not extracted from labels)*, Genus, Species, Author, #Full Name
- **Collection event:** Collector, Field Number, Date Collected, Day, Month, Year, Determined By / Determination Date *(blank — filled in during identification, not present on collection labels)*
- **Geographic:** Country, Gazetteer (matched/most specific place name), Locality Notes (other candidates), Latitude, Longitude, Map Grid Area (final MGRS), Georef Source
- **Descriptive:** Habitat, Habit
- **Linking:** Image Filename
- **Voucher:** Barcode (generated by this tool), Institute Code (from the status bar's Institute code field), Accession Number / Herbarium Code / Type Status / Duplicates *(blank — assigned at accessioning)*
- **Provenance:** Extraction Method, Notes

Rename headers in `downloadBrahmsWorkbook()` if your BRAHMS import template differs — row content is unaffected either way. The workbook is built in the browser from the batch's rows on the server, so it can be rebuilt at any time.

## Tech stack

A framework-free HTML/CSS/JS front end (no build step) plus a Flask backend with PostgreSQL.

- [Tailwind CSS](https://tailwindcss.com/) (CDN) — base styling utility classes
- [Tesseract.js](https://github.com/naptha/tesseract.js) — in-browser OCR fallback
- [JSZip](https://stuk.github.io/jszip/) — bundling exported photos into a ZIP
- [SheetJS (xlsx)](https://github.com/SheetJS/sheetjs) — building the `.xlsx` workbook
- [mgrs](https://github.com/proj4js/mgrs) — MGRS ↔ lat/lon conversion
- [GeoNames](https://www.geonames.org/) and [Nominatim](https://nominatim.org/) — geocoding
- [Flask](https://flask.palletsprojects.com/), [psycopg](https://www.psycopg.org/) and [PyJWT](https://pyjwt.readthedocs.io/) — API, database access and sign-in
- [PostgreSQL](https://www.postgresql.org/) (for example on Neon) — specimens, users, export batches and the audit trail
- A backend route that proxies to an LLM provider (vision + text)

## Known limitations

- Geocoding and the known-landmark anchors are scoped to Kenya (`KENYA_BOUNDS`, `KENYA_COUNTIES`, `KNOWN_ANCHORS`) — using this for another country's collections requires updating those constants.
- Handwritten labels remain the hardest case for both the vision model and Tesseract; always spot-check extracted fields, especially the MGRS reading, against the source image.
- Family is not extracted (not reliably present on most labels) and is left blank in the export for manual entry.
- Photos are not stored on the server. Each photo stays in the browser that processed it, so after a reload or on another computer the specimen record is there but its photo is not, and **Photos (ZIP)** only includes photos that are on the computer you are using.
- Barcodes are random (not sequential), so there is no way to tell at a glance which batch or session a barcode came from. The export batch records that link instead.
- Folder saving uses the browser's File System Access API (Chrome, Edge, Opera). Firefox and Safari download to the default folder, and the chosen folder is not remembered after a reload.
- The export SQL has been tested against a stand-in database in development. Run `scripts/smoke_test_step8.py` against your real database before relying on it.

## Roadmap ideas

- Export barcodes as printable labels (e.g. Code128/QR) alongside the workbook.
- Optional photo storage on the server so photos are available on every device.
- Region-agnostic geocoding config (swap country bounds/anchors via a settings panel instead of code edits).



## Acknowledgments

Built for herbarium specimen digitization workflows at the Directorate of Resource Surveys and Remote Sensing (DRSRS), Kenya.