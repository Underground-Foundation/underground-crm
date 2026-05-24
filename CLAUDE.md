# Claude guidance for underground-crm

## What this project is

Underground CRM is a pip-installable Django library providing CRM, CMS, and bulk email
capabilities for political parties and grassroots movements. It is intentionally
open-source and vendor-neutral, designed to be reused by any party, not just Fusion.

Downstream **theme projects** install this library and contribute only what is
organisation-specific: a site name, branding templates, and any custom page models.
The sibling repo `fusion-underground` is the reference theme for the Fusion Party.

## Repo layout

```
underground_crm/          Django app (the pip-installable library)
  models/                 Core data models
  migrations/             Owned exclusively by this library — downstream themes never modify these
  management/commands/    CLI-only tools (no UI exposure)
  templates/              Base templates, overridable by downstream themes
  admin.py                Django admin registrations
  wagtail_hooks.py        Wagtail snippet and image format registrations
  settings.py             Base Django settings — theme projects import and extend these
  site_urls.py            Default root URL configuration — theme projects may override if needed
  legacy_html.py          Rebuilds a legacy page's HTML as StreamField blocks (rich text,
                          image, button) for import_pages' Blog Post builder, and cuts from a
                          post's body whatever its stub's intro already says
                          (remove_duplicated_intro) — pure bs4, no Django/Wagtail import,
                          tested in underground_crm/test/ without a database
  legacy_images.py        Fetches images a decomposed legacy page references and stores
                          them in the Wagtail image library, for legacy_html.py's
                          `image_resolver`

underground_email/        Bulk email through SMTP2Go: campaigns, senders, subscription pages
                          and unsubscription
underground_payments/     Stripe donations and the migration of a legacy CRM's donors and
                          recurring donations (see docs/migrating_finances.md)
```

When making tests, don't just dump everything as an immediate child in a `test` directory −
please replicate the nested directories of the file being tested.

## Key models

| Model | Purpose |
|-------|---------|
| `Person` | Custom auth user model (`AUTH_USER_MODEL`). Email is the login field, no username. |
| `Tag` | M2M tags on Person. |
| `Address` | Reusable address record. Person has several address FKs. |
| `Donation` | Individual donation transactions. Person also holds aggregate totals. |
| `Membership` / `MembershipType` | Party membership records with expiry and suspension. |
| `Engagement` | Single-action engagement log (signup, donated, attended_event, etc.). |
| `Interaction` | Logged staff–person contact (phone call, face-to-face, email, SMS, etc.). |
| `PersonNote` | Freetext staff notes about a person, with optional author FK. |
| `BasicPage` | Wagtail page with StreamField body (RichText, RawHTML, Image, BlockQuote blocks). |
| `FeedPage` | Index page listing dated items (child `BlogPost`s/`EventPage`s merged with subscribed external feed items), with RSS/Atom feeds of its local items at `rss/` and `atom/`. Ordering is a per-page choice: newest first (blog) or soonest first, upcoming only (events calendar). |
| `FeedSubscription` | External RSS/Atom feed shown on a FeedPage (edited inline on the page). Items are fetched on demand at render time through an in-process TTL cache (`underground_crm.external_feeds`), never stored, and never re-syndicated in our own feed output (prevents subscription loops). |

### Vocabulary
Users who can log into the admin panel shall be known as "staff", even though they are not
necessarily paid or officially "employed". They have the flag `is_staff` set.

"Administrators" have the `is_admin` flag set. Notice that they have the permission 
`granted_writing_notes` and `granted_minimal_reading` applied, by virtue of this flag.

Superusers are the only ones who can bestow the `is_admin` role upon other users. We should avoid
restricting too much to superusers, as this leads to the role being granted to too many people. 

## Important field conventions

- **Primary keys:** A model needs `UUIDField(primary_key=True, default=uuid.uuid4,
  editable=False)` only if its records would make sense to merge into the rest of the
  federation: people, their memberships, donations, notes, and other data that independent
  CRM instances share. UUID PKs let them merge such records without integer PK collisions.
  A model that is only relevant to the operation of one instance can keep whatever ID it
  gets by default. Examples are permission records (Django's `Group`, Wagtail's
  `GroupPagePermission`), since each instance enforces its own, and `HistoricalPerson`,
  the record of edits made on that instance.
- **M2M through tables:** Django auto-generates through tables for `ManyToManyField`
  without an explicit `through=` argument. Any M2M relationship whose rows would be merged
  into the federation must use an explicit through model that declares its own `UUIDField`
  PK, following the convention above. `AppConfig.default_auto_field`
  is set to `UUIDAutoField` as a safety net, but it must never be relied upon as a
  substitute for an explicit through model — a missing `through=` would not be caught
  until the mismatch between the migration and the database causes a runtime error.
- **Page models:** Wagtail's `Page` base class uses integer PKs internally (required by
  `treebeard`, the tree library Wagtail uses for page trees). The PK type cannot be
  changed. If federation across CRM instances requires stable page identifiers, add a
  secondary `UUIDField` (non-PK, `unique=True`) to the relevant page model rather than
  attempting to change the PK.
- `Person.legacy_id` — integer ID from the previous CRM, used only during migration for
  lookups and deduplication. Nullable, unique. (Apart from the IDs of tables that only one
  instance uses, the only sequential integers are these `legacy_*` fields imported from the
  previous system.)
- `PersonNote.legacy_activity_id` — deduplication key for imported note activities. Nullable, unique.
- Money fields use `django-money` (`MoneyField`), default currency AUD.
- All timestamps are `DateTimeField` with `USE_TZ = True` (Australia/Melbourne).

## Internationalization
All strings being presented to users should be sent for translation. This is supported in
Django templates and in Python code (`from django.utils.translation import gettext_lazy as _`).

## Migration philosophy

- This library owns its migrations. Downstream themes (`fusion-underground` etc.) must
  never create migrations that touch `underground_crm` models.
- Downstream themes extend Person via `OneToOneField` or `JSONField`, never by modifying
  the library's models directly.
- When cleaning up migration history, apply migrations first, then edit the files — Django
  only validates that the current model state matches the current DB state.

## Migrating from a previous CRM

The one-off imports from a previous CRM are Django management commands (listed below). Those
that reach the legacy CRM are configured by `LEGACY_*` environment variables (`LEGACY_ADMIN_URL`,
`LEGACY_API_TOKEN`, `LEGACY_USER_AGENT`, `LEGACY_ADMIN_COOKIE_FILE` and others; see
`.env.example`), which `require_env` in `management/commands/importing.py` reads.

**The migration flow is intentionally general.** Legacy-system specifics stay behind those
environment variables, and the commands should not be written in a way that is overfit to any
particular competitor product. If you find yourself hardcoding vendor-specific API paths,
endpoint names, or data structures as constants in the business logic, move them behind the
`LEGACY_*` env var abstraction instead.

Commands that export from the legacy CRM write JSON Lines to the file named by `--output-file`,
so that the matching import command can read it back with `--from-file`.

## Django management commands

Management commands live in `underground_crm/management/commands/` and are
invoked via `python manage.py <command>` from the theme repo (`fusion-underground`).
They are intentionally CLI-only — none of them are exposed through the Wagtail or
Django admin UI.

Current commands in `underground_crm`:
- `fetch_pages`, `build_page_graph`, `migrate_assets` and `import_pages` — fetch the legacy
  website's pages, map how they link to each other, bring their images and documents across,
  and import them as Wagtail pages.
- `import_people_csv <path>` — imports people from the legacy CRM's CSV export,
  optionally with their interactions and private notes.
- `export_legacy_interactions` and `import_interactions` — fetch interactions from the legacy
  CRM's API and import them as `Interaction`s.
- `export_legacy_private_notes --legacy-person-id <id> --output-file <path>` — fetches private
  notes for one person from the legacy CRM and writes them to a JSON Lines (`.jsonl`) file.
  Requires `LEGACY_ADMIN_URL`, `LEGACY_USER_AGENT`, and `LEGACY_ADMIN_COOKIE_FILE` env vars
  (or `--cookie-file` override).
- `import_private_notes --legacy-person-id <id>` — imports private notes for one person into
  `PersonNote`. With `--from-file <path>`, reads notes from a file previously written by
  `export_legacy_private_notes`; otherwise fetches them directly from the legacy CRM using the
  same cookie-based auth as that command. Idempotent via `legacy_activity_id` deduplication.
- `geocode_addresses` — geocodes unverified addresses through Addressr.
- `get_volunteers_with_field` — exports the people who answered yes to a given form field.
- `grant_permissions_to_authors [--dry-run]` — for every page with an `author` (currently
  `BlogPost`) whose author has an active membership, makes sure that the author can edit the
  page in the CMS. An author who cannot is added to a page-editing group granting CMS access
  and Wagtail's "change" permission on that page alone; such a group is reused when it already
  exists. Page permissions themselves are Wagtail's own (`GroupPagePermission`), not
  django-guardian's. The command never revokes anything.

`underground_email` adds `email_campaigns` (listing campaigns and recording their results from
SMTP2Go) and `register_email_webhooks`.

The donation migration commands live in `underground_payments/management/commands/` and are described
in `docs/migrating_finances.md`.

## Mapping a People filter

A saved `PeopleFilter` can be plotted in the Django admin as well as listed. Three admin
pages link to each other: the filter's change form, its evaluation page (the list of
matching people) and its map page at
`/django-admin/underground_crm/peoplefilter/people-filter-map/<uuid>/`.

`underground_crm/maps.py` turns a queryset of people into markers and is where the
behavior worth knowing about lives:

- Coordinates come from `Person.location`, which falls back through the home, registered,
  billing and mailing addresses. Anybody whose chosen address has never been geocoded is
  counted and reported on the page rather than silently dropped.
- People who geocoded to the same point share one marker, so a household is one pin.
- A marker is drawn as an approximate region unless every geocode on it is graded 1 to 3
  by G-NAF, because grades 4 and above name a locality or postcode centroid and would
  otherwise pass for somebody's front door.
- `DEFAULT_LOCATION_LIMIT` caps how many markers reach the browser, keeping the busiest
  points; the page says how many locations it left off.

Leaflet and the map tiles are loaded from public URLs rather than vendored into the
library, and both are overridable — see the `LEAFLET_*` and `MAP_TILE_LAYERS` settings in
`underground_crm/settings.py` and the matching entries in `.env.example`. The viewer picks
a base map from `MAP_TILE_LAYERS` with Leaflet's layers control, and their browser
remembers the choice. A layer whose tile URL needs an `{apikey}` (Thunderforest, via
`THUNDERFOREST_API_KEY`) is left out of the choices while its key is blank.

## Permissions over people

Staff can be given reading or writing over just some people: those who are the result of
a saved `PeopleFilter`. A Django `Group` or Person can hold a permission which is managed
by django-guardian:

```python
assign_perm("underground_crm.full_writing", brunswick_volunteers, lives_in_brunswick)
```

The filter is evaluated whenever the question is asked, so the grant follows people into
and out of the filter with nothing to re-synchronize. `underground_crm/people_permissions.py`
holds the logic and its module docstring explains it; briefly:

- The possibilities are the members of the `ScopedPersonPermission` StrEnum
  (`scoped_person_permission.py`), declared as permissions on `PeopleFilter`:
  `minimal_reading` (the fields in `MINIMAL_PERSON_READING_FIELDS`, which include the
  computed `partial_email`, `age` and `neighborhood`), `full_reading`,
  `writing_notes` and `full_writing`. Any writing implies minimal reading, and
  `full_writing` implies `full_reading` too. No kind of reading implies any writing. Any reading
  shows the person's tags, memberships and notes (`PersonNote`), and either kind of writing
  allows adding notes.
- `PeopleFilterPermissionBackend` answers `user.has_perm("underground_crm.full_reading",
  person)`, and `get_people_covered_by_permission`/`get_people_readable_by_user` give the
  people as a queryset.
- Grants are stored in `PeopleFilterUserPermission`/`PeopleFilterGroupPermission`, guardian's
  "direct foreign key" tables for `PeopleFilter`, which guardian finds by itself.
- A `ScopedPersonPermission` is never honored as a global permission
  (`accept_global_perms=False`), and the Group and Person admin forms leave every
  one out of the ordinary permission boxes.
- Administrators (`is_admin`) hold `minimal_reading` and `writing_notes` over everybody
  without any grant. Only superusers can change `SUPERUSER_ONLY_FIELDS` (`is_admin` and
  `is_superuser`) in the Django admin, which `PersonAdmin.save_model` enforces.
- These grants add to Django's ordinary permissions: anyone holding `view_person` or
  `change_person` still reads or writes everybody. Superusers alone may open guardian's
  "Object permissions" page on a filter, and only they may change or delete a filter that
  is granted on, or embedded (however deeply) in one that is (`get_locked_filter_ids`).
- `PersonAdmin` scopes its changelist, fields, inlines, page title, messages and log entries
  to the grants. A scoped writer can never change `SCOPED_PROTECTED_FIELDS` (the email address,
  password and system fields among them). The history pages, the password page, the person
  autocomplete and the filter evaluation and map pages remain for global readers.
- Logging in to the Django admin still requires `is_staff`, which a grant does not set.

## robots.txt and the sitemap

`/robots.txt` comes from django-robots, whose `Rule`/`Url` models are edited in the Django
admin and attached to the django.contrib.sites `Site` named by `SITE_ID`. `/sitemap.xml` is
Wagtail's sitemap, named `"sitemap"` in `site_urls.py` so that `ROBOTS_SITEMAP_VIEW_NAME`
can reverse it. `underground_crm/views/robots_txt.py` subclasses django-robots' view only
to take the sitemap's host from the request rather than from the django.contrib.sites
domain, which is maintained by hand and is often still "example.com". The obsolete `Host:`
directive is switched off (`ROBOTS_USE_HOST = False`). The models of django-robots are
third-party, so their primary keys and migrations are not ours to change.

## Process separation

The same codebase runs as three kinds of process, sharing one database and one Redis:

1. **Web** (gunicorn, or `manage.py runserver`): pages, the Wagtail and Django admins, the
   API and webhooks. SMTP2Go's spam and unsubscription reports are acknowledged at once
   and queued for the email cluster.
2. **Default cluster** (`manage.py qcluster`): the CRM's own queued tasks, such as
   geocoding, profile pictures and confirmation emails.
3. **Email cluster** (`Q_CLUSTER_NAME=email manage.py qcluster`): campaign sends and their
   batches, collecting campaign results, and webhook reports.

A campaign of many batches therefore cannot take every worker away from the CRM's tasks.
A task goes to the email cluster when it is queued with `async_task(..., cluster="email")`
or scheduled with `schedule(..., cluster="email")`; a task that runs on the email cluster
and queues another without naming a cluster keeps it there. Only the cluster that a
`Schedule` names will run it. The email cluster is configured under `ALT_CLUSTERS` in
`Q_CLUSTER` and inherits the default cluster's timeout and retry.

`DB_CONN_MAX_AGE` (default 600 seconds) sets how long a database connection is reused;
set it to 0 behind PgBouncer in transaction pooling mode.

## Addressr (Australian address search)

`docker-compose.yml` runs Addressr backed by OpenSearch. The G-NAF dataset
(~1.7 GB) must be loaded into OpenSearch before address search will work.
Run `update-gnaf.sh` for the initial load and for each quarterly update —
it fetches the latest release URL from data.gov.au, updates
`docker/gnaf-package.json`, and starts the loader in the background with
`LOADER_ES_CLEAR_INDEX=true`, which drops the OpenSearch index before
re-indexing so addresses removed from the new release (demolished or
renumbered properties) don't linger. Indexing ~15 million addresses takes
1–2 hours in total, during which address search returns no results.

**Background:** Addressr's loader normally fetches the G-NAF download URL from
data.gov.au's CKAN API (`/api/3/action/package_show`), but that API has been
removed. The `gnaf-api` nginx service in `docker-compose.yml` serves a static
mock of that API response from `docker/gnaf-package.json`, and the loader is
pointed at it via `GNAF_PACKAGE_URL=http://gnaf-api/gnaf-package.json`.

**Loader vs. query server:** the loader (`addressr-loader`) and the query
server (`addressr`) are separate compose services. Only the loader sets
`NODE_OPTIONS=--max-old-space-size=8192` — it parses and bulk-indexes ~15
million addresses in memory, and Node's default ~1.4GB heap OOMs on large
states (NSW has 5M addresses). The query server just serves searches against
the already-built OpenSearch index and never needs that much memory, so the
permanently-deployed `addressr` service can be sized much smaller.
`addressr-loader` is profile-gated (`profiles: ["loader"]`) so plain
`docker compose up` never starts it; `update-gnaf.sh` starts it explicitly on
demand and it exits on its own once indexing finishes.

Because the loader only talks to OpenSearch over the network
(`ELASTIC_HOST`/`ELASTIC_PORT`), it doesn't need to run on the same host as
OpenSearch or the query server. To index into a remote/production OpenSearch
instance from a separate, temporarily provisioned machine with spare memory —
rather than permanently sizing the deployed host for this 8GB spike —
override `LOADER_ELASTIC_HOST`/`LOADER_ELASTIC_PORT` (via `.env` or the shell
environment) before running `docker compose --profile loader up -d
addressr-loader`. Note that `opensearch` runs with
`plugins.security.disabled=true`; exposing it to a remote loader requires its
own network restriction (VPN, SSH tunnel, security group), since it has no
authentication built in here.

## Running locally

The theme project is `../fusion-underground`. From that directory:

```bash
source .venv/bin/activate
python manage.py migrate
python manage.py runserver
```

Database is PostgreSQL. Settings are read from environment variables; copy
`.env.example` to `.env` and fill in values.

## Testing
Run the tests with the environment in `.env.test` loaded, as described in README.md ("Running the tests").

Do not use "magic numbers" or equivalently, "magic variables" of any sort in tests. If you are expecting
some result to be `2` for instance, that should be a constant that gets fed in as an input to the
function you're testing. Especially when this cannot be done, there should be a message for the assertion,
explaining why this is a valid assertion.

If anyone sees that the test fails, they are going to question the legitimacy of the test. You need to
ensure that like any code, the tests are *justifiable*. It can be seen that they're providing a useful
function and that they can be trusted. Being transparent about what they're doing is a good way of 
building trust.

In ensuring that the tests are useful, you should obviously keep the use of mocks to a minimum. Perhaps you'll
need to add extra arguments to the functions you're testing, to eg override a timestamp being used. This is
much better than mocking anything, as mocks break the intended encapsulation, inherently making assertions
that are beyond their remit.

If you need to use an external service and it's not available, perhaps create one test with a mock of it,
and another one that calls `skip()` when it finds that the service is not available. Some people will
complain that we are creating "unit tests" and that by definition, "unit tests" shouldn't call external
services. I don't care what you call the tests you're creating; they need to be able to verify an actual
system, not a thought experiment.

For the tests, please always use plausible data. Not anything like foo="bar". Humans need to read the tests
and make sense of them. They'll be comparing the examples to real-world scenarios, not algebraic puzzles.

Names of people in examples and tests should be ordinary Western names, such as Bob Smith or Margaret
Thompson.

### Testing comments
Comments need to be trusted as authoritative. If a comment mentions some particular behavior in a function,
you shall try to implement some sort of introspective test that verifies that the comment is still accurate.

In the test itself, you might like to open a specific file and read a few lines where the verifiable comment
exists. This way, we know why this test is running. If the verifiable comment is deleted, then the test can
similarly be deleted.

For MINIMAL_PERSON_READING_FIELDS for instance, there is a comment that these fields are what's shown
to staff who can read them minimally − we then verify this in 
`underground_crm.test.test_people_permissions_admin.GlobalPermissionsTest.test_the_minimal_fieldsets_hold_exactly_the_minimal_fields`.

Once a comment has a test for its authoritativeness, I want a `✅` added to it, indicating that the claim
is verified. Maybe you need to add this in parentheses rather than at the end of the sentence.

In code, comments and documentation, the ✅ is called a "checkmark" (as in `VERIFIED_CHECKMARK` and
`assert_claim_has_checkmark`), never a "check", a "mark" or a "tick". "Checkmark" is the US English word,
which the code keeps to, although an Australian would say "tick".

Each checkmark is verified to have an associated test by mutation testing: when the checkmark is deleted,
the associated test is meant to fail, and if the tests still pass, that checkmark has no associated test.
The workflow `.github/workflows/verified_comments.yml` does this whenever the git diff of a pull request
or push adds or alters a line with a checkmark, and it fails if the tests still pass once that checkmark is
deleted. When the git diff touches no line with a checkmark, the workflow skips the rest of its job. To verify a branch yourself before pushing it, run
`python -m underground_crm.test.checkmark_mutation --base origin/master` with `.env.test` loaded.

The introspective part of the test should look for the ✅ and the stems of a few key words (usually one
to three). Choose only the words without which the sentence would no longer be about the same thing, such
as the name of a constant. The comment can then be reworded freely without needing to update the test. The
stems only need to identify the claim; the test's other assertions are what verify it.

#### Testing samples
If we need some shared variable for testing, lean towards introducing a bit of randomness where possible
during the generation of this variable, so it's clear to readers that this variable wasn't taken from
some canonical, external source − that it can be interpreted purely as an arbitrary value.

## Auth

- `AUTH_USER_MODEL = "underground_crm.Person"`
- Login field: email (no username)
- Django admin: `/django-admin/`
- Wagtail CMS: `/cms/`
- Public auth views: `/account/login/`, `/account/signup/`, `/account/logout/`
- Social login (django-allauth): the providers in `POSSIBLE_SOCIAL_PROVIDERS`. Each one is
  configured either by its client ID and secret in the environment (see `.env.example`),
  which `_build_social_providers` in `settings.py` collects into `CONFIGURED_SOCIAL_PROVIDERS`
  (logging a warning for each one left out), or as a social application in the Django admin.
  Templates check `enabled_social_providers`, defined in `context_processors.py`, before
  offering a provider's button.

## Python style
Please use type hints for Python as much as possible, even though it's not strictly required. 

When calling a function, pass every argument from the third onwards by name, so that nobody
has to remember what each position means. Where even the first two could be confused (two
strings or two IDs that could be swapped, say), name every argument. A function of our own
whose arguments are easily confused can enforce this with a bare `*` in its signature, as
`assert_claim_has_checkmark` does.

## CLI argument style

Always use named arguments (e.g. `--slug foo`) rather than positional arguments in
management commands and migration scripts. This applies to new code and to any
arguments added to existing commands.

## Writing style
All writing (comments, documentation, commit messages and pull request descriptions) should sound like
Owen, who wrote this project. Samples of Owen's writing can be found at https://owen.vote and
https://owen.engineer. Where a phrase
would leave Owen asking "what is this supposed to mean?", say the concrete thing instead: "if a commit
alters a line with a checkmark", or "the git diff", rather than "a line that a change gives a checkmark".

For consistency with global coding conventions (not because I prefer it), all
code should be in US English for spelling. Please stick to UK English for grammar though − 
do not shorten words into the wrong conjugation, like "invite" as a noun instead of "invitation", or
"unsubscribe" as a modifier instead of "unsubscription" (e.g. `unsubscription_url`, `unsubscription_view`,
`make_unsubscription_url` — not `unsubscribe_url`, `unsubscribe_view`, `make_unsubscribe_url`). The
verb form is only correct when the identifier literally names the action of unsubscribing (e.g.
`unsubscribe_via_email_campaign`). Apply this principle to all similar verb/noun pairs.

Please use US English spelling for the documentation too, but maintain clearer grammar than
mainstream US parlance. Comments (and your own speech) should always be clear prose, never
"keyword soup". A "grammar Nazi" should not be able to criticize you for omitting words.
That includes the relative pronouns "that" and "which": write "the placeholder that the row
would be given", not "the placeholder the row would be given". Be concise by choosing fewer
ideas and plainer words, never by dropping the words that hold a sentence together. "A tag
that's only visible to staff, not the tagged person" is better than a longer sentence about
who has no business learning what.

Minimize ambiguous labels such as "it", "this" and "they", and name the actual thing instead.
Write "this form saves the password field alone, by naming that field in update_fields", not
"it saves the password alone, naming it in update_fields": a reader shouldn't have to work out
which of several things a pronoun stands for. A pronoun is fine only where nothing else in the
sentence could be meant.

Functions should be verbs or _action statements_ − avoid function names like `models_declaring_an_author()`,
as that sounds more like a variable. It should instead be `get_models_having_authors`. I avoided 
`get_models_with_authors` as that could ambiguously mean that we're returning the models with an extra `author`
field also being returned. We might indeed be doing this, but if the key thing to know is that we only want
models that have authors, then `…_having_authors` makes the most sense.

For variables and functions, keyword soup is similarly frowned upon.

## Reinvention

Please use client libraries where possible − if we're calling SMTP2Go for instance, and they provide a
library to call their service from our application, then we need a great reason to reinvent such a client,
rather than using the ready-made one.

Avoid redefining any constants. If you need to create a new file imported to two places (to resolve 
circular imports), that's fine. We don't want definitions of the same concept drifting apart, and by
explicitly linking usages of the same concept, we ensure that any refactoring is comprehensive.

This applies to migrations too. Do not "freeze" a copy of a value in a migration on the grounds that a
migration must keep doing what it once did. Import it from the module that defines it: a filter's name from
the migration that seeded it, a criteria keyword such as `LOGIC_ALL` or `EMBEDDED_FILTER_FIELD` from
`underground_crm.models.filter`, and so on. A migration's module name begins with a digit, so import it with
`importlib.import_module("underground_email.migrations.0013_seed_emailable_people_filters")`. Before writing
any literal, search the whole repository (every app, migrations included) for where it is already defined.