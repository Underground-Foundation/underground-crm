# Underground CRM

Underground CRM is an open-source Django library that gives political movements
three core capabilities:

- **CRM** — a database of people and a full record of your ongoing relationship
  with each of them
- **CMS** — Wagtail-powered page editing for your volunteers
- **Bulk email** — SMTP2Go integration for member communications

Migration tooling is included to help you move from a previous CRM.

## Architecture

> ![An architecture diagram](./docs/Architecture.png)
> A recent screenshot of the architecture diagram at https://miro.com/app/board/uXjVHGTScEo=/?share_link_id=589300101768

Underground CRM is not quite a standalone project − it is intended to be extended (by you)
with the creation of a **theme project** that installs the library and provides
a site name, branding templates, and any organisation-specific page models.

The repository [fusion-underground](https://github.com/owen9825/fusion-underground/) is the
theme for the Fusion Party.

Once your theme is implemented, notice here the file [start_containers.sh](./start_containers.sh)
which starts the accompanying services for running this application.

## Infrastructure requirements

The `docker-compose.yml` in this repo runs Redis, OpenSearch, and
[Addressr](https://addressr.io) for address autocomplete. Addressr's data
loader holds each state's geocoding data in memory while indexing; New South
Wales alone has 5 million addresses. The loader crashes with Node.js's default
heap limit, so `docker-compose.yml` sets `NODE_OPTIONS=--max-old-space-size=8192`
to give it an 8 GB heap. Allow additional RAM for OpenSearch and the OS on top
of that.

## Setting up and running a theme project

```bash
mkdir my-theme && cd my-theme
python -m venv .venv && source .venv/bin/activate
pip install underground-crm
django-admin startproject my_site .
```

In `my_site/settings.py`, replace the generated contents with:

```python
import os
from pathlib import Path
from underground_crm.settings import *  # noqa: F401, F403

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "change-me")
DEBUG = os.environ.get("DJANGO_DEBUG", "true").lower() == "true"
ALLOWED_HOSTS = os.environ.get("DJANGO_ALLOWED_HOSTS", "localhost 127.0.0.1").split()

INSTALLED_APPS = ["my_app"] + INSTALLED_APPS  # noqa: F405

WSGI_APPLICATION = "my_site.wsgi.application"

STATIC_ROOT = BASE_DIR / "static"
MEDIA_ROOT = BASE_DIR / "media"

WAGTAIL_SITE_NAME = "My Organisation"
```

The base settings supply everything else: installed apps, middleware, URL
routing, auth model, database config (via `PG*` env vars), Wagtail, and
timezone. See `underground_crm/settings.py` for the full list.

Then apply migrations and create a superuser:

```shell
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver
```

In a second terminal, run the default queue cluster, which handles the CRM's own tasks:
```shell
python manage.py qcluster
```

In a third terminal, run the email queue cluster, which sends campaigns and applies
SMTP2Go's reports of spam and unsubscriptions. Nothing else runs those tasks, so every
deployment needs this cluster as well as the default one:
```shell
Q_CLUSTER_NAME=email python manage.py qcluster
```

In a fourth terminal, run the associated Docker containers:
```shell
./start_containers.sh
```

Your theme might require you to run further applications to load the full website functionality.

Visit one of these pages:
- Django admin: `/django-admin/`
- Wagtail CMS: `/cms/`
- Login: `/account/login/`

### Addressr setup
For the first time you run the containers, you'll need to explicitly load the g-naf data:
```shell
./update-gnaf.sh
```
You'll also need to run this script when data.gov.au releases new data (every [3 months](https://github.com/mountain-pass/addressr#self-hosted))

The run has three phases: a ~1.9 GB download from data.gov.au, an unzip and parse, then
the indexing itself. Only the third writes to OpenSearch, so

```shell
curl -sS localhost:9200/addressr/_count
```

answers `index_not_found_exception` for the first several minutes. That is the expected
state, not a failure; the count then climbs toward ~14 million. Address searches return
nothing until it completes, roughly 1–2 hours. Watch the phases with
`docker compose logs -f addressr-loader`.

Budget the disk as well as the RAM noted under
["Infrastructure requirements"](#infrastructure-requirements): the download and the
extracted PSV files land in `./data/addressr` and want tens of GB between them.

#### Indexing into a remote OpenSearch

The loader only talks to OpenSearch over the network, so it does not have to run where
OpenSearch does. A deployment that cannot spare 8 GB for a quarterly reindex can leave the
always-on query service in place and drive the load from a laptop, over an SSH tunnel:

```shell
LOADER_ELASTIC_HOST=host.docker.internal ./update-gnaf.sh
```

`host.docker.internal`, **never** `localhost` — the loader runs inside a container, where
a loopback address is the container itself and a tunnel's listener, bound on the machine
running `ssh`, is unreachable. The failure is silent: compose reports the loader
`Started`, and it then retries `trying to reach elastic search on localhost:9200` forever
without indexing anything. `update-gnaf.sh` rejects a loopback value up front for that
reason. The name is mapped to the host gateway by an `extra_hosts` entry on the
`addressr-loader` service; Docker Desktop supplies it automatically, Linux does not.

The tunnel must then listen where the container can reach it — the `docker0` gateway
rather than `127.0.0.1` — and stay up for the whole run, as the loader has no reconnect
logic. See the `addressr-loader` comments in `docker-compose.yml` for the exact `ssh`
invocation.

### Domain setup

You will need to visit …/django-admin/sites/site/ and …/cms/sites/ to change your Django and
Wagtail `Site` records from example.com to your actual domain. This gets exposed eg during
the password reset process and the sending of bulk emails.

### robots.txt and the sitemap

`/robots.txt` is generated by [django-robots](https://github.com/django-commons/django-robots)
and `/sitemap.xml` is generated by Wagtail. The sitemap lists every live page of the Wagtail
site that served the request. robots.txt always advertises that sitemap, on whichever host
it was asked for.

To keep crawlers out of a path, add a rule at …/django-admin/robots/rule/.

Wagtail only adds Wagtail Pages to the sitemap, so crawlers wouldn't know about some
authenticated pages such as `/django-admin/` and `/cms/`. It's best to keep them omitted from
robots.txt so any malicious visitors are forced to guess the administrative paths. If they
guess wrong, you can spot this and ban them, if you're using Cloudflare.

### Email webhook registration
We can receive a webhook call from SMTP2Go when someone eg marks our emails as spam:
```shell
python manage.py register_email_webhooks
```
This registers the default Wagtail site. To register another one, name it by its domain:
```shell
python manage.py register_email_webhooks --domain vic.example.org
```

### Running the tests

```shell
pip install -e '.[dev,migration]'
source .env.test
python manage.py test -v 3 --keepdb underground_crm.test underground_email.test underground_crm.management.commands.test underground_payments.test
```

The tests use SQLite and do not require the Docker services to be running. `--keepdb` avoids recreating the test 
database on each run, which makes subsequent runs faster.

### Translations

User-facing strings are collected into one catalog per app:
`underground_crm/locale/en/LC_MESSAGES/django.po` and
`underground_email/locale/en/LC_MESSAGES/django.po`. After adding or changing one,
regenerate the catalogs and compile them. The `.po` and `.mo` files are both
committed, because the site displays the compiled `django.mo`. These commands need
GNU gettext (`sudo apt-get install gettext`).

```shell
# Run from inside each app directory, not from the repository root
cd underground_crm
python ../manage.py makemessages -l en
cd ../underground_email
python ../manage.py makemessages -l en
cd ..
bash compile_translations.sh
```

- **Working directory:** `makemessages` scans the directory it is run from and stores the
  catalog in that directory's `locale/`. If it were run in the repository root, it would scan
  `build/` and `data/`, then fail.
- **`-l en`:** this names the locale, and it is required.
- **Do not pass `--no-obsolete`:** it deletes any commented-out entries instead of leaving
  them in the file.

Afterwards, check the catalog for entries marked `#, fuzzy`, which `makemessages` creates
when a new string resembles an existing one. It copies across the msgstr of the similar
string, which might not be correct. To correct a fuzzy entry, delete the `#, fuzzy` 
and `#|` lines and either correct the msgstr or empty it. An empty msgstr displays the msgid as written.

To reword a message that comes from Django or allauth, add it to
`underground_crm/third_party_message_overrides.py` and then write the new wording as its
msgstr. `makemessages` does not scan installed packages, so it comments out (`#~`) any
entry for a string that is not listed in that file, and the original wording returns.

### Backing up the remote database

`backup_remote_postgresql.sh` writes a backup of the remote PostgreSQL database to a
local file. It expects the SSH tunnel to be running already at `127.0.0.1:15432`, so
start this with tmux first. Then run the script:

```shell
./backup_remote_postgresql.sh --env-file …
```

The `pg_dump` client must be installed locally.

The backup is named `<database>-<timestamp>.dump`, in `pg_dump`'s custom format, which
is compressed and can be restored selectively. It is written under a temporary name and
renamed only on success, so an interrupted run never leaves a truncated file that looks
complete. To restore it, see the next section.

The backup contains personal data about members and donors, so store it accordingly.

### Restoring a backup

`restore_postgresql.sh` loads a backup made by `backup_remote_postgresql.sh` into a
database on a local or a remote server, creating the database first.

```bash
# Into a local database
./restore_postgresql.sh --backup-file backups/fusion_underground-<timestamp>.dump \
  --database fusion_underground
```

The destination is chosen through the same `PG*` environment variables, which
`--env-file` can load. Unlike the backup script, nothing defaults to the production
tunnel: with `PGHOST` and `PGPORT` unset, `libpq` connects to the local server. To
restore to a remote server, start the tunnel and supply the corresponding environment
variables.

The restoration runs in a single transaction and stops at the first error, so
a failure leaves the new database empty rather than half-populated. Ownership and
privileges are not carried over, so the source's roles need not exist at the destination;
the connecting role will own everything.
---

## Data migration

If you are migrating people and activity records from a previous CRM, fill
in the `LEGACY_*` environment variables in your `.env`:

| Variable | Description |
|---|---|
| `LEGACY_ADMIN_URL` | Base URL of the legacy CRM (no trailing slash). |
| `LEGACY_API_URL` | Base URL of the legacy REST API. |
| `LEGACY_API_TOKEN` | Bearer token for the legacy API. |
| `LEGACY_USER_AGENT` | Browser user-agent string for cookie-authenticated requests. |
| `LEGACY_ADMIN_COOKIE_FILE` | Path to a Netscape-format cookie file exported from your browser. |

### Import people from a CSV export

```bash
python manage.py import_people_csv people.csv
```

To also import interactions and private notes from the live legacy CRM during
the same run:

```bash
python manage.py import_people_csv people.csv --with-interactions --with-notes
```

Pass `--dry-run` to preview what would be imported without writing anything.
The command is idempotent — it is safe to run multiple times.

### Import private notes for a single person

```bash
python manage.py import_private_notes --legacy-person-id <legacy_person_id>
```

Requires a valid cookie file pointed to by `LEGACY_ADMIN_COOKIE_FILE` (or passed
via `--cookie-file`). The legacy admin session must still be active.

To save notes to a file first (e.g. for review, or to import later without a
live legacy admin session), use `export_legacy_private_notes` and then pass
the file to `import_private_notes` with `--from-file`:

```bash
python manage.py export_legacy_private_notes --legacy-person-id <legacy_person_id> --output-file notes.jsonl
python manage.py import_private_notes --legacy-person-id <legacy_person_id> --from-file notes.jsonl
```

Get the cookie file using e.g. the Chrome extension
[Get cookies.txt LOCALLY](https://chromewebstore.google.com/detail/get-cookiestxt-locally/cclelndahbckbenkjhflpdbgdldlbecc?hl=fr&utm_source=ext_sidebar):

![A screenshot of the cookies extension](./docs/cookies_extension.png)

Get the user agent from e.g. <https://whatmyuseragent.com/>

### Exporting from the legacy CRM

The export commands fetch records from the legacy CRM and write them as JSON Lines, for the
matching import command to read later:

```bash
python manage.py export_legacy_interactions --output-file interactions.jsonl                          # all people
python manage.py export_legacy_interactions --legacy-person-id 12345 --output-file interactions.jsonl  # one person
python manage.py export_legacy_private_notes --legacy-person-id 12345 --output-file notes.jsonl
```

They read their configuration from the `LEGACY_*` environment variables above.

### Import CMS pages

Pages are imported in three steps: fetching, parsing, then importing.

**Step 1 — fetch each page's JSON and HTML from the legacy CRM:**

```bash
python manage.py fetch_pages --domain fusionparty.org.au --slug climate_rescue
python manage.py fetch_pages --domain fusionparty.org.au --slug future_focused
```

This creates `<domain>/<slug>.json` (the JSON:API metadata record) and
`<domain>/<slug>.html` (the full rendered HTML) for each slug. Run it once
per page you want to migrate.

A paginated listing, such as a blog, shows only its first page of posts. Add
`--with-pagination` to also fetch the rest, following the links in the page's
`<ul class="pagination">`:

```bash
python manage.py fetch_pages --domain fusionparty.org.au --slug news --with-pagination
```

The further pages are saved beside the first as `<slug>?page=<number>.html`
(for example `news?page=2.html`).

#### Fetching every page of the site

To retrieve the whole site rather than individual slugs, we can use the legacy API to
build a page graph which will be used for both the fetching, then the later importing.

```bash
mkdir -p fusionparty.org.au
python manage.py build_page_graph --domain fusionparty.org.au --fetch-latest
```

This will use the legacy endpoint `/api/v2/pages` and write the page graph to
`<domain>/all_pages.json`.

This page graph can then be used to guide the fetching of legacy pages:

```bash
python manage.py fetch_pages --pages-file fusionparty.org.au/all_pages.json --domain fusionparty.org.au --with-pagination
```

Each page is saved as soon as it arrives, in a directory named after the site
(for example `./fusionparty.org.au/`) that mirrors the site's URL structure. A
page that is already saved is skipped, so an interrupted run
is resumed by repeating the same command.

A related command is fetch_legacy_site, which uses robots.txt and doesn't use cookies.
By using robots.txt instead of all_pages.json We would be skipping draft pages and various
"pages" that are actually meant to represent redirections.

**Step 2 — parse the HTML and import into Wagtail:**

```bash
python manage.py import_pages --domain fusionparty.org.au
```

For each `<slug>.html` in the domain directory, the script reads the
corresponding JSON, extracts the element with `id="content"` from the HTML
(writing it to `<domain>/importable/<slug>.html`), then creates the page in
Wagtail. The legacy `page_type_name` is mapped to a Wagtail model
(`"Basic"` → `BasicPage`); unrecognised types are logged as warnings and
skipped.

Run this from your theme project's root directory (where `manage.py` lives),
or set `DJANGO_PROJECT_DIR` to that path in your `.env`. The script also
requires `DJANGO_SETTINGS_MODULE`:

| Variable | Description |
|---|---|
| `DJANGO_SETTINGS_MODULE` | Python dotted path to your theme's settings module (e.g. `fusion_site.settings`). |
| `DJANGO_PROJECT_DIR` | Path to the theme project root, if it is not the working directory. |

If a page with the same slug already exists, pass `--replace` to delete and
recreate it:

```bash
python import_pages.py --domain fusionparty.org.au --replace
```

## Testing
```shell
python manage.py test
```