# Phase 2 implementation plan: master data (reference data, parties, catalogue)

Base: commit 0a3b403 (Phase 1 up to wave 5). Paths are relative to the repo root.
"Doc 01/02/03/04/05/08/10" = `docs/design/NN-*.md`. "SQL 10" = `docs/design/sql/10_core.sql`, "SQL 25" = `25_masterdata.sql`. "Phase 1 plan" = `docs/implementation/phase-1-plan.md`.
Nothing in the repo was changed while writing this plan. **[verified]** = checked against the SQL, the code or a scratch database (PostgreSQL 18, roles and RLS as in production).
**[measured]** = timed there with 200,000 items and 200,000 parties in one tenant, on a shared machine: read it as an indication. Everything else comes from the documents.
Authority when sources disagree: `docs/00-decisions.md`, then `change-requests.md`, then doc 04, and the SQL for what the database really does.

## 0. How to use this plan

- 10 slices, S14 to S23. One engineer per slice, at most two slices at the same time. S14 to S22 have about the size of S08, S09, S10 and S13A. S23 is smaller on purpose: it is the gate, and a gate needs the whole tree for itself.
- The wave numbers go on from Phase 1:

| Wave | Slices | May run in parallel? |
|---|---|---|
| 8 | S14 Foundations of master data (identifiers, spreadsheet, `ref`, SQL batch, shorter CI) | alone (creates every seam the others use) |
| 9 | S15 Parties records, S16 Catalogue items | yes |
| 10 | S17 Duplicates, merge and the ledger link, S18 Prices, recipes, codes at the till | yes |
| 11 | S19 Excel, bulk, industry packs, S20 Web: shared tools and parties | yes |
| 12 | S21 Web: items, S22 Web: prices, recipes, setup, import and export | yes |
| 13 | S23 Phase gate | alone |

- No other pair is allowed. S20 needs S15, S16 and S17. S21 needs S16, S18 and S20. S22 needs S18, S19 and S20.
- Two slices of a wave never write the same file, except the generated files of Phase 1 §1.14 (on a conflict: generate again, never merge by hand).
- **SQL owner of a wave**: S14, then S16, S17 and S19; S23 in the last wave. The other slice of the wave asks the owner. The SQL changes known today are in the batch of S14, with two exceptions: the function `find_duplicate_matches` (S17) and the template rows of two roles (S19). Beyond that the later owners only fix what they find.
- **Wave gate**: the coordinator runs the complete `tools/ci/run-local.sh`, generates the shared files once and writes the measured minutes of every CI job into the wave note. The next wave starts only when all groups are green and no job is over its budget (section 2).
- **What must be finished in Phase 1 first**: S11, S12, S13 part B and its phase gate. S14 moves files of S10 and S12 and splits the test matrix that S13 part B extends, so it cannot start beside any of them. The three exact points that depend on S11, S12 and S13 part B are in 1.13.
- ADR numbers: S11 has 0021, S12 has 0022, S13 part B may take 0023. Before each wave the coordinator writes the next free numbers into the two slices, so two slices never take the same one. Titles are in the slices.

**What a shop owner has after this phase**: add a customer or an item in a few seconds, on the phone or at a desk; find it by a part of the name, code, mobile or by scanning; bring thousands of them from Excel; keep price lists with history; print barcode labels from the browser; choose the trade (café, shoes and clothes, electrical, general) and get ready-made units, groups and categories.

## 1. Conventions (only what is new or different from section 1 of the Phase 1 plan)

Everything in Phase 1 §1 stays: `uow` first, `hk_route`, `If-Match` only in the header, list envelope, codes `<module>.<part>.<reason>`, events without personal data, audit in the same transaction, tests on fresh databases, lock of shared files. New or different:

### 1.1 Shared records: `company_id IS NULL`

A party, an item or a price list with `company_id NULL` belongs to all companies of the business. `core/infra/authz.py::in_scope` refuses NULL (fail-closed) **[verified]**, so a clerk whose role is limited to one company would see an **empty** customer list.
The ledger had the same problem with dimension values and solved it by hand in `ledger/http/dimensions.py`. S14 makes it one rule:

- **Read**: `ScopeColumns(company_id=_P.company_id, shared=frozenset({"company_id"}))`. For a dimension named in `shared`, NULL counts as inside. Every other table stays fail-closed.
- **Write** with `permit_record(uow, permission, company_id, *, wide=False)` (S14, `core/api/authz.py`), and the same rule for protected fields:

| Case | Rule |
|---|---|
| Record of one company | the permission for that company |
| Shared record, daily work (create; name, contacts, addresses, accounts, images, barcodes, the role row of the own company) | the permission in **any** company |
| Shared record, wide effect (`wide=True`): change `company_id`, inactive, credit fields or group of the default role row, a hold, delete an item, a shared price list | the permission **without** a company limit |
| Protected field of a shared record (`core.field_guard`: national id, account numbers, buying price), to read or to write | the field permission in **any** company |
| Setup and merge | permissions without a company scope in the catalogue **[verified]**, so nothing to do |

- `AuthzService.mask` and `require_fields` test the scope of the record, and a grant that is limited to a company does not cover `company_id None` **[verified]**: the accountant of company A would see stars on every shared customer and could not save his national id. So both take the scope from
  `record_scope(company_id, *, wide=False)` (S14). It answers the company of the record, or "any company" for a shared one. No service builds a `ScopeRef(company_id=...)` for these records by hand.

- A person limited to one company who sets a credit limit writes the role row of his company. The answer 403 of a wide change says which company row he may write instead.
- A record of another company answers 404 on read, as in Phase 1, also when it is found by code, barcode, national id or as a duplicate (S17).

### 1.2 References in requests: ids, not codes

Doc 04 §5-3 names other records by code (`group_code`, `base_uom_code`). The API of Phase 1 uses ids. Decision: services and HTTP take ids (`group_id`, `base_uom_id`, ...); codes are used only by files and bulk (`*ImportRow`).
`POST` accepts an `id` made by the client (UUID version 7, checked), as doc 04 §6 wants for offline creation. The same `id` again with the same body answers the same record; with another body 409 `core.record.immutable`.

### 1.3 Money and quantities

- API amounts are decimal strings in the currency of the list or of the credit limit (Phase 1 §1.4). `AmountIn {value, unit}` of doc 04 is used only where a file or a scale label brings its own unit: `amount_unit` is always given by the user (`IRR` or `IRT`), never guessed.
- Quantities are decimal strings with at most 6 decimals (`core.qty`). The factor of a unit has at most 12 (`core.rate`) and is greater than 0. More decimals are refused, never cut.

### 1.4 Text, codes, search

- Names are stored with `fa_normalize_text` and are unique only where the SQL says so. Codes are normalised (`Persian and Arabic digits → ASCII`, trimmed) before the pattern check, so `۱۰۲۳` typed on a Persian keyboard is the code `1023`.
- **RLS switches the trigram index off [verified]**. `textlike`, `similarity_op` and `ts_match_vq` are not leakproof, so under a policy the planner may not run them before the tenant filter. A "contains" search reads all rows of the tenant:
  86 ms worst case at 200,000 items, 0.4 ms for a frequent word, 0.9 ms for a tenant with 2,000 items **[measured]**. The way out (a `SECURITY DEFINER` function, or marking `textlike` leakproof) needs the two-person review, so it is not in the plan.
- Therefore **two kinds of search**, both from S14 (`kernel/http/listing.py`, `kernel/db/pick.py`):
  - **List** (`GET /parties?q=`, `/catalog/items?q=`): every word of `q` must be in the name or at the start of the code; cursor paging as in Phase 1. Target p95 below 150 ms at 200,000 rows.
  - **Pick** (`GET /parties/pick?q=`, `/catalog/skus/pick?q=`): at most 20 rows, no cursor, for pickers and scanners. Lanes run one after the other and stop when there are enough rows:
    exact code or identifier → code prefix as a **range** (`code >= p AND code < next(p)`; 0.07 ms, while `LIKE 'p%'` takes 51 ms **[measured]**) → words in the name.
- Sorting by name uses the new column `name_sort`. The databases have the collation `C`, which puts پ چ ژ ک گ after «و» and «ه» **[verified]**: «پیراهن» came after «هویج». Sort keys offered: `name_sort`, `code`, `-id` (newest first; ids are time-ordered). `created_at` is not offered (70 ms at 200,000 rows, no index **[measured]**).

### 1.5 Locks

Order inside one transaction, so two requests never wait for each other in a circle:
1. the code series, only when a **new** record gets a code (`code` is NOT NULL, so the code comes before the row),
2. the records; several of one kind in the order of their id, `FOR NO KEY UPDATE` (merge, code swap, batch). A price list or a recipe that is edited itself is such a record,
3. children in the order of their id,
4. the barcode counter,
5. advisory locks (`catalog.category`, `catalog.bom`, scale prefix) in the order of their key,
6. the header of a price list, when an item is saved together with its price,
7. attachments.

- A code series row stays locked until commit **[verified]**. So every check comes first (rights, form, duplicates), then the code, then the writes, and nothing slow after the code.
- A batch does each step for **all** its rows before the next step: all codes, then all existing records, then all internal barcodes, then the prefixes. One row after the other is a deadlock: a file adds a barcode and then needs a code, while a clerk has a code and adds a barcode with the same first digits **[verified]**.
- `barcode_guard` takes one lock per business and prefix for **every** 13-digit code **[verified]**, so two people who add Iranian barcodes (626…) wait for each other. S14 limits it to the prefixes that a scale pattern can have (02 and 20 to 29).
- Every transaction of a job runs in `run_with_retry`, so a deadlock that is still possible costs a repetition and not the job.

### 1.6 Events and subscribers that have no handler yet

- `core.outbox_fanout` writes one delivery for every enabled subscriber, also for modules that do not exist yet (`pos.sync_streams`, `tax.item_sync`, `sales.party_merge`, ...). No process takes them, they stay `pending` for ever, and an event with an open delivery is never deleted **[verified]**.
  An import of 50,000 items would leave 50,000 deliveries until Phase 4.
- S14 adds the step `sync_event_subscribers` to `hk migrate`. `core.event_subscriber.enabled` is true in two cases: an installed `ModuleSpec` or the core has a handler, or the subscriber is in the list `COLLECTS_BEFORE_ITS_HANDLER` (`kernel/jobs/subscribers.py`), each entry with its reason and phase:

| Subscriber | Why its deliveries must be kept | Handler in |
|---|---|---|
| `uplink` | what the owner platform must hear about (support access, SMS, provisioning, migration, consent) cannot be asked for later | Phase 8 |
| `platform_link.audit_anchor` | every nightly checkpoint of the audit chain has to be anchored outside, also the old ones (Phase 1 §2.1) | Phase 8 |
| `rules.retro_scan`, `rules.calendar_sync` | changes of rules and of the calendar that tax and payroll have to look at (Phase 1 §2.1) | Phase 5 |

- Every other subscriber without a handler belongs to a module that has no data yet, so it has nothing to correct, and the point of sale starts with a full snapshot. The phase that builds the module writes the handler, and the subscriber switches on by itself.
  A test reads all subscribers from the database and wants each one in exactly one of three groups: has a handler, collects, waits switched off. A new subscriber without a decision fails. Doc 01 gets one sentence about it (coordinator).
- One transaction writes events of at most **500 records**. The outbox takes one advisory lock per record, not per event: 1,000 events of one item are 1 lock **[measured]**, 20,000 events of 20,000 items are 19,999 **[measured]**, and a default server has room for a few thousand. The events of variants and barcodes carry the item as their record, so a matrix of 500 variants is one lock.
  Mass work on one list writes one event with `full = true`; mass work on many records works in batches (1.7).

### 1.7 Jobs that write a lot

All-or-nothing is right for a voucher file (S10) and wrong for 50,000 items (1.6, and the code series would stay locked for minutes). Pattern `CheckedBatchJob` (S14, `kernel/jobs/batches.py`):
1. **Check**: the whole file is read and every row is checked, in read transactions of the job. One wrong row: nothing is written, the result lists the rows.
2. **Write**: batches of at most 500 rows, each in its own transaction with its events and audit, in the lock order of 1.5 and inside `run_with_retry`. `job.report(done, total)` after each batch.
3. **Resume**: a record made by the job gets an id worked out from the file (`uuid7_from(created_at of the attachment, sha256 of the file, row number)`), so a job that starts again finds its own rows and goes on. A second run of the same job changes nothing.

**Whose rights a job has.** A job runs as the system: `RequestContext.system` has no user, `_grants` gives it nothing, and every `permit_record` inside a service would refuse **[verified]**. The voucher import of S10 checks once when it starts; that is not enough for a run of minutes that changes thousands of records. So:
- `JobSpec(runs_as="requester")` (S14). The runner opens every transaction of such a job with the principal of `core.job.created_by`, which the queue already fills **[verified]**, without a session. Rights are read fresh at the start of **each** batch, and the actor in the audit is that person with the job id beside him.
- The person left the business, was suspended or lost the right: the job stops with `forbidden`. The batches that are written stay, and the result says how many.
- Work that nobody asked for has no user and checks no rights: first setup of a business and of a company (`on_company_created`), subscribers, the nightly checks. These entry points call the services inside `as_system(uow, reason)`; a test keeps the list of the callers.
- A second factor cannot be asked in a job. An action that needs one asks for it in the request that starts the job (1.15).
- Used by the imports of S19 and by the large price change of S18. The kind of a job says who it runs as; the web cannot choose it.

### 1.8 Personal data

- Masked for people without the right (`core.field_guard` rows exist **[verified]**): national id, birth certificate and passport number; sheba, card and account number. `AuthzService.mask` in every output, also in `409 possible_duplicate`, exports, `validate` and the assistant.
- A masked value is never accepted back: a `PATCH` or an Excel cell that contains a mask character is refused (`core.validation.failed`), so a clerk cannot destroy a number he may not see.
- Shared records follow 1.1: the field permission in any company shows the number. Without that rule every limited accountant sees stars, and with a rule that ignores companies a clerk of B reads the numbers of A.
- Mobile and address are normal party data. They are not in events, logs, job payloads or the audit summary line; the audit keeps the changed field names and masked values.
- A request to erase a person covers the whole family of merged rows and everything that was copied from them: S14 opens the database for it, S15 and S17 do the work.

### 1.9 Reference data

`ref` has no tenant and is read-only for the application **[verified]**. Every signed-in member may read it (`permission=None`). Each list says its version, its source and one of `official`, `research`, `sample`. Pages show «نمونه» beside a sample list. **No list without an official source is ever added to the code or to a seed as if it were complete.**

### 1.10 Features that a plan can switch off

Keys `catalog.variants`, `catalog.scale_barcode`, `catalog.bom`, `catalog.price_lists.multi`, `parties.bank_inquiry` exist in SQL 70 **[verified]**. The gate has `limit(uow, key)`, which returns 0 for a switched-off key and `None` for a key without a row **[verified]**.
S14 adds `require_feature(uow, key)`: the same error as `require_module`. It is asked only when somebody **creates** (a second axis, a pattern, a recipe, a second list); what exists stays readable and usable. `/meta/client-config` already sends the features; the web hides the buttons.
The setup of a business and the industry packs never fail because of a feature: they leave the part out and report it («الگوی ترازو ساخته نشد، چون در طرح شما نیست»).

### 1.11 Tests (what Phase 1 taught)

- `backend/tests/support/route_matrix.py` becomes a registry (S14): each module has its own file `support/routes/<module>.py` with the bodies and the rows of its routes. Two slices no longer edit one file. A list route or filter that gives its owner no row fails `test_every_list_and_filter_shows_rows_to_its_owner`; this phase adds a second reader to that test: a member **limited to one company** must see the shared rows (1.1).
- No test depends on the speed of the machine. Benches and timing tests have the marker `serial` and live in `backend/tests/perf/`. Their files are called `bench_*.py`, which pytest does not collect from a folder: an acceptance line names the file. A race test holds a lock and lets the other side wait (`support/concurrency.py`); it never sleeps and hopes.
- Property tests compare with a simple model written in the test, not with the SQL function itself.
- Texts, in both languages and in the same commit as the thing they name:
  - permissions: the 22 texts for parties and catalogue are already in `perm.json` **[verified]**; a new permission adds its line there, whoever the slice is;
  - errors: `title` and `hint` in the `errors/*.yaml` of the module; `errors.json` is generated and never edited;
  - settings: `test_web_texts.py` knows only `setting.core.*` and refuses a key of another module as unused **[verified]**, so the text of `parties.duplicate.threshold` is a normal page text in `party-pages.json`;
  - `title_key` of an onboarding step, a readiness check or a tax category: in the file of the slice that declares it. `test_web_texts.py` compares both languages with the catalogue.
- Browser tests live under `frontend/e2e/specs/web/<area>/`, because the Playwright projects match only `static/`, `web/` and `pos/` **[verified]** and a file elsewhere never runs. They are started by path (`pnpm -C frontend e2e specs/web/parties`), and `ci-self` checks that every spec file belongs to a project.
  They make their own business and data, run on 360 px and 1366 px, and use the scanner helper of S20 instead of a real device.

### 1.12 Words for users

Persian texts of this phase use the words of a shop, not of the design: «مشتری»، «فروشنده» (supplier), «کالا»، «سایز و رنگ» (variant axes), «بارکد»، «قیمت فروش»، «فرمول ساخت» (recipe, as in the permission texts), «دسته»، «واحد شمارش». The words «variant»، «SKU»، «BOM»، «تفصیلی» and «توقیف» do not appear on a page; a hold is «جلوگیری از فروش» or «جلوگیری از پرداخت».

### 1.13 What S11, S12 and S13 part B may still change

| Point | How this phase copes |
|---|---|
| S12 writes the Excel **writer** inside `ledger`; its class name is not known yet | S14 reads it first, moves the part without ledger words to `kernel/spreadsheet/writer.py` and leaves the ledger with a call to it. The interface in S14 is the target, S12's names may win where they are as good |
| S12 decides where the file of a report export is kept, for how long and with which permission it is downloaded | S19 uses the same place, the same life time and the same service. If the route of S12 asks for a permission of the ledger, S19 adds one route `GET /data-files/{job_id}/download` for its own files, with the permission of the job that made the file |
| S12 builds the nightly integrity run | S17 adds one check to it (`party_dimension_drift`), through the published service, not by editing its SQL |
| S11 is the owner of SQL 20 in wave 6 | S14 and S17 read SQL 20 again at the start. This phase changes only two functions' callers, not SQL 20 |
| S13 part B builds the voucher editor with a picker for dimension values, and adds read routes | S20 replaces only the picker of the type `party` by `PartyPicker`. If the editor has no seam for it, S20 adds a prop there and nothing else |
| S13 part B may add menu sections and shared composables | S20 reads `ADR 0019` and its follower first and uses what exists. A component of this plan that already exists is not built again |

### 1.14 Shared files

As in Phase 1 §1.14. Added:

| File | Owner by wave |
|---|---|
| `kernel/ports.py`, `kernel/http/listing.py`, `kernel/context.py`, `kernel/jobs/**`, `core/{api,domain}/authz.py` | S14 only; after wave 8 through the coordinator |
| `contracts/events/parties.py` | S15, then S17 |
| `contracts/events/catalog.py` | S16, then S18, then S19 (one class, `PackApplied`) |
| `packages/i18n/.../shell.json` (menu), `packages/ui/src/index.ts` (exports), `frontend/e2e/lighthouse/main.ts` (measured pages) | S20 in wave 11: it writes **all** menu names of the phase at once. In wave 12 only S21 changes `index.ts` and `main.ts`; S22 gives it the lines |
| `frontend/apps/web/src/modules/catalog/{items,prices,boms,setup}/routes.ts`, `modules/data/routes.ts` | S20 makes them with an empty list and imports them in the router; S21 owns `items`, S22 the others |
| Dependency files | S14: `rapidfuzz` (licence MIT, wheels for the build platforms; `docs/research/02` already names it). Nothing else is new in the backend |

### 1.15 Lessons of Phase 1 that master data does not need, and their place

- `NumberingService.allocate` with `NumberedWrite` is for legal numbers without a gap. Codes of parties and items may have gaps, so they use the code series of SQL 25 and never the numbering service. The first numbered documents after the vouchers are in Phase 3.
- This phase has no personal route (`personal=True`) and no route that is open without a login.
- `critical=True` permissions of this phase: `parties.party.merge` and `catalog.price.backdate`. The merge asks `critical_actor` in the service, not only in the route.
- History with a past date is written by a job, and a job has no second factor (1.7). So `critical_actor` is asked in the request that starts the job. `authorize_backdate(uow) -> BackdateGrant` (S18, `catalog/api/backdate.py`) does it and returns who, when and for which job; the service writes history only with such a grant and tests again that the person still has the permission.
  Phase 7 is the first caller. No role template holds the permission **[verified]**, so a business gives it to a person by hand.

### 1.16 Addresses that setup tasks, errors and notifications link to

The server sends links long before the pages exist. These addresses are fixed now, and S23 opens every link of an onboarding step, a setup task, an error and a notification in the browser and wants a real page:

| Address | Page | Slice |
|---|---|---|
| `/parties`, `/parties/{id}`, `/settings/parties` | parties | S20 |
| `/items`, `/items/{id}` | items | S21 |
| `/prices`, `/recipes`, `/settings/items`, `/settings/trade`, `/data/import`, `/data/export` | prices, recipes, setup, files | S22 |

An onboarding step is declared in the slice that builds its page. That is why the step `catalog.starter` belongs to S22 and not to S19.

## 2. Slices

Common acceptance for every slice (after its own command), as in Phase 1:

```
uv run --project backend hk codegen all --check && uv run --project backend hk lint arch && uv run --project backend hk lint modules
uv run --project backend hk lint errors && uv run --project backend hk lint routes && uv run --project backend hk openapi export --check
tools/ci/run-local.sh --db-prefix <slice>_ backend                          # slice without changes in design SQL
tools/ci/run-local.sh --db-prefix <slice>_ --sql-in-place sql backend       # slice that changed design SQL
HK_MUTATION_SECTIONS="mutation:masterdata" tools/ci/run-local.sh --db-prefix <slice>_ --sql-in-place --mutation sql   # when SQL 25 changed
pnpm -C frontend lint && pnpm -C frontend typecheck && pnpm -C frontend test && pnpm -C frontend build && pnpm -C frontend size   # web slices
```

Without `--sql-in-place` the harness takes the design SQL of the last commit **[verified]**, so a change that is not committed yet would look tested and is not.
All commands run from the root of the repo. The web commands of the last line are "the web commands" in the slices below.

**Budget of CI.** After wave 5 the backend job needs 37 to 39 minutes on the development machine and about 46 on GitHub, with a limit of 90 (ADR 0008 **[verified]**). This phase adds more than a thousand database tests. S14 therefore splits the job (see there). From then on every job stays below 45 minutes on GitHub; a job that passes this at a wave gate is split or made faster before the next wave starts.

Common definition of done: every endpoint has a success, a 403, a cross-tenant 404, a reader limited to one company (1.1) and an idempotent-replay test where it applies; every PATCH, PUT and DELETE has a 428 and a 412 test; every named
invariant has an application test next to the SQL-suite test; every new route is in `support/routes/<module>.py`; no new file outside the owned paths; an ADR (one page, Persian) with the decisions the slice took.

### S14 Foundations of master data (alone)

**Scope**
- The Iranian identifiers as a Python library, next to the SQL functions and the TypeScript library that exist already **[verified]**; one more shared vector file for normalisation.
- The spreadsheet reader of S10 and the writer of S12 move from `ledger` to `kernel`, because `parties` and `catalog` may not import `ledger`.
- The module `ref`: queries, HTTP, source and version of every list, the loader.
- One SQL batch for what this phase needs in SQL 10 and SQL 25.
- The seams of section 1: shared records, two kinds of search, subscribers, checked batch jobs that run with the rights of a person, features, test registry.
- A shorter CI: the backend job in three parts.

**Owns**: `kernel/{validators,spreadsheet}/**`, `kernel/{ports,ids,context}.py`, `kernel/http/{listing,authorizer}.py`, `kernel/db/pick.py`, `kernel/jobs/{batches,subscribers,spec,runner}.py`, `kernel/errors.yaml`, `core/{api,domain,infra}/authz.py`, `core/api/tenancy_entitlements.py`, `core/_spec/notifications.py` (one template), `ref/**`,
`cli/{migrate.py,ref.py}`, `ledger/infra/{spreadsheet,sheet_parser}.py`, `ledger/domain/journal_import.py`, the file of S12 that writes Excel, `ledger/jobs/journal_import.py` and `ledger/http/dimensions.py` (only to use the moved parts), `docs/design/sql/{10_core,25_masterdata}.sql` and their tests, one `INSERT` into `ref.dataset` in SQL 40 and in SQL 50, `docs/design/sql/run_all.sh`,
`testdata/{ids,text}/**`, `backend/tests/support/{route_matrix.py,routes/**}`, `backend/tests/{unit,property,integration}/{kernel,ref}/**`, the new test files of the table below in `integration/{core,runtime,parties,catalog}/`, dependency files, `frontend/packages/text/**`, `perm.json` (two lines in each language), `tools/ci/run-local.sh`, `.forgejo/workflows/{ci,nightly}.yml`, `.github/workflows/ci.yml` and the `ci-self` test, ADR 0008.

**Publishes**

```python
# kernel/validators/iran.py  (doc 04 §5-2; pure functions, no I/O)
def is_valid_national_code(v: str | None) -> bool: ...          # 10 digits + check digit, not all equal
def is_valid_legal_national_id(v: str | None) -> bool: ...      # 11 digits
def is_valid_economic_code(v: str | None) -> bool: ...          # 11 or 14 digits, form only
def is_valid_postal_code(v: str | None) -> bool: ...            # 10 digits, form only
def is_valid_sheba(v: str | None) -> bool: ...                  # IR + 24, mod 97
def is_valid_card_number(v: str | None) -> bool: ...            # 16 digits, Luhn, not all equal
def is_valid_gtin(v: str | None) -> bool: ...                   # 8, 12, 13, 14
def gtin_check_digit(body: str) -> int: ...
@dataclass(frozen=True, slots=True)
class Normalized: value: str; warnings: tuple[str, ...]          # ("W_ID_PADDED",)
def normalize_digits_id(raw: str, *, width: int | None = None) -> Normalized: ...
def normalize_sheba(raw: str) -> Normalized: ...                 # "ir06 0120 ..." -> "IR060120..."; 24 digits without IR get it
def normalize_mobile(raw: str) -> Normalized: ...                # +98912.., 0098912.., 98912.., 912.. -> 0912...; a foreign number stays E.164

# kernel/spreadsheet/{reader,sheet_parser,cells,columns,writer}.py
async def read_sheet(content: bytes, *, name: str, limits: SheetLimits) -> Sheet: ...   # xlsx and csv, in the child process of ADR 0020 §6
class Column(NamedTuple): key: str; titles: tuple[str, ...]; required: bool = False; parse: CellParser = text_cell
class SheetReader:                                               # header by Persian or English title; every fault has row and column. The caller shows the first 200, S19 writes all of them to a workbook
    def __init__(self, columns: Sequence[Column]) -> None: ...
    def rows(self, sheet: Sheet, faults: Faults) -> Iterator[SheetRow]: ...
class SheetWriter:                                               # constant memory, right-to-left, header style, no formula ever (injection-safe text cells)
    def __init__(self, columns: Sequence[OutColumn], *, title: str) -> None: ...
    async def write(self, rows: AsyncIterator[Mapping[str, object]], to: BinaryIO) -> int: ...

# kernel/jobs/batches.py (1.7)
class CheckedBatchJob[P, R](TwoPhaseJob):                        # prepare (read) -> call (check all, then write in batches) -> finish (result)
    batch_size: ClassVar[int] = 500                              # rows, so also at most 500 records with events (1.6)
    async def check(self, open_read: OpenUow, payload: P, job: JobContext) -> CheckReport[R]: ...   # opens as many short read transactions as it needs
    async def write(self, uow: UnitOfWork, rows: Sequence[R], job: JobContext) -> BatchCounts: ...  # one batch, one transaction; the base class wraps it in run_with_retry
# kernel/jobs/{spec,runner}.py: JobSpec(..., runs_as: Literal["system", "requester"] = "system"); JobContext gets open_read and open_write (today `call` has no transaction at all)
# kernel/context.py: RequestContext.requester(tenant, user_id, *, request_id) -> Self       # kind "user", no session, no second factor
def uuid7_from(moment: datetime, *parts: str) -> UUID: ...       # kernel/ids.py; same input, same id

# kernel/db/pick.py (1.4)
class PickQuery[M]:
    def __init__(self, model: type[M], lanes: Sequence[Lane]) -> None: ...      # exact(col, normalise), prefix(col), words(col)
    async def run(self, uow: UnitOfWork, q: str, *, limit: int = 20) -> list[M]: ...
def prefix_range(col: ColumnElement[str], prefix: str) -> ColumnElement[bool]: ...

# core/api/authz.py (1.1, 1.7, 1.10)
class ScopeColumns: ...; shared: frozenset[str] = frozenset()    # new field
def record_scope(company_id: UUID | None, *, wide: bool = False) -> ScopeRef: ...          # shared and not wide: ScopeRef(any_company=True); also for mask() and require_fields()
async def permit_record(uow: UnitOfWork, permission: str, company_id: UUID | None, *, wide: bool = False) -> None: ...
def as_system(uow: UnitOfWork, reason: str) -> AbstractContextManager[None]: ...           # setup, subscribers, nightly checks; refused when the context has a user
async def require_feature(uow: UnitOfWork, key: str) -> None: ...

# kernel/jobs/subscribers.py (1.6)
COLLECTS_BEFORE_ITS_HANDLER: Mapping[str, str]                   # subscriber -> reason with the phase of its handler
async def sync_event_subscribers(conn: AsyncConnection) -> SyncReport: ...                 # called by `hk migrate`, twice in a row changes nothing

# kernel/ports.py: the label gets the company, the provider a batch (S17 implements both)
@dataclass(frozen=True, slots=True)
class DimensionLabel: code: str; name: str; company_id: UUID | None = None
class DimensionLabelProvider(Protocol):
    source_module: str
    async def labels(self, uow: UnitOfWork, entity_ids: Collection[UUID]) -> Mapping[UUID, DimensionLabel]: ...   # replaces label()

# kernel/ports.py: who still needs a party. `parties` may not import the modules above it, so it asks through a port with the key `module`; the ledger is the first provider (S17)
@dataclass(frozen=True, slots=True)
class PartyUsage: legal_records: int; open_items: int
class PartyUsageProbe(Protocol):
    module: str
    async def usage(self, uow: UnitOfWork, party_ids: Collection[UUID]) -> Mapping[UUID, PartyUsage]: ...          # for the erase request, the merge preview, deactivate_if_unused

# kernel/ports.py: PackApplier, PackContext, PlannedChange, ArtifactRef exactly as in doc 05 §5-3 (S19 implements them, Phase 3 installs)

# ref/api/reference.py
class ReferenceQuery:
    async def datasets(self, uow) -> list[DatasetOut]: ...        # {dataset, version, kind: official|research|sample, source_title, publisher, published_on, rows, loaded_at}
    async def countries(self, uow) -> list[CountryOut]: ...
    async def provinces(self, uow) -> list[ProvinceOut]: ...
    async def cities(self, uow, province_code: str) -> list[CityOut]: ...
    async def banks(self, uow, *, include_inactive: bool = False) -> list[BankOut]: ...
    async def bank_of(self, uow, *, sheba: str | None = None, card: str | None = None) -> BankGuess | None: ...   # {bank, is_active, merged_into, status_note, confidence}
    async def moadian_units(self, uow) -> list[MoadianUnitOut]: ...
    async def search_sstid(self, uow, q: str, *, limit: int = 20) -> list[SstidOut]: ...
# ref/api/loader.py  (migrator only, never the application role)
class DatasetFile(Dto): format: Literal["hkref/1"]; dataset: DatasetName; version: str; kind: Literal["official","research","sample"]; source: DatasetSource; rows_sha256: str; rows: list[dict[str, str | bool | None]]
async def load_dataset(conn: AsyncConnection, file: DatasetFile) -> LoadReport: ...
```

Error codes in `kernel/errors.yaml`: `core.import.{file_unreadable,file_too_large,no_rows,column_missing,column_invalid,formula_cell,amount_unit_required}`. They **replace** the same reasons under `ledger.import.*` (nothing was released yet), so the web needs one set of texts. `ledger.import.unit_not_available` stays in the ledger.

**Endpoints** (`permission=None`, `tx=READ`, `ETag` = version of the dataset): `GET /ref/datasets`, `/ref/countries`, `/ref/provinces`, `/ref/cities?province=`, `/ref/banks`, `/ref/bank-of?sheba_code=|bin=`, `/ref/moadian-units`, `/ref/sstids?q=`.
The contract test for `ScopedQuery` gets one general rule, not a list of routes: a module whose tables have no `tenant_id` needs no scope. `/ref/bank-of` takes only the part that names the bank: the 3 digits of the bank in the sheba, or the first 6 digits of the card. A longer value is refused (422), so a full account or card number never stands in an address that a proxy or a browser may log. The page cuts the number itself.

**The signed source of the reference data**
- Files `backend/src/hesabketab/ref/data/<dataset>/<version>.json` in the format `hkref/1`. The image is signed as a whole, so the files are covered by the release signature. `hk migrate` loads them as `hk_migrator` after the schema step, in one transaction per dataset; `hk ref load --file` does the same by hand.
- Rules of the loader: a row that is missing in the new version becomes inactive and is never deleted; the same version with another `rows_sha256` is refused; an older version is refused.
- A bank that merged keeps its row with `merged_into_code`, and **its sheba codes and BINs stay with it**: 052 is `ghavamin` for ever, and the page says «بانک سپه (قوامین سابق)». `bank_sheba_code` and `bank_card_bin` have no `is_active`; the loader adds codes and changes the bank of a code only when the file marks the old line as an error.
- `change-requests` R-REF wants the lists inside a signed rules package. ADR 0015 refuses packages with `reference_snapshots` until Phase 5, because nobody reads that part **[verified]**. Phase 5 calls the same `load_dataset` from the installer and writes the pointer `ref.<table>.snapshot` in the same transaction. Nothing here has to change for it.

**Database** (SQL 10 and SQL 25; no table of a tenant changes its meaning)

| Change | Why |
|---|---|
| `core.fa_sort_key(text)` (SQL 10): `IMMUTABLE STRICT PARALLEL SAFE`, plain function. `core.fa_search_key`, then every Persian letter to a private code point in the order of the alphabet, so digits < Latin < Persian and ا ب پ ت ث ج چ … | sorting by name (1.4). ICU collations would need a REINDEX after every ICU upgrade |
| Column `name_sort` generated on `parties.party`, `catalog.item`, `catalog.item_category`, `catalog.brand`; indexes `(tenant_id, name_sort, id)` on party and item | list by name 58 ms → 0.1 ms **[measured]** with an index of this shape |
| `parties.party_guard` compares the whole row except named generated columns **[verified, lines 824-825]**: add `name_sort` to both lists | otherwise the merge of every party fails |
| Drop `item_name_search_trgm` and `party_name_search_trgm` | never used under RLS (1.4); 14 MB and 11 MB, and 13 % of the insert time **[measured]**. `sstid_title_trgm` stays: `ref` has no RLS, so it works there |
| Table `ref.dataset` (`dataset` PK, `version`, `kind`, `source_title`, `publisher`, `source_url`, `published_on`, `rows_sha256`, `row_count`, `loaded_at`); `SELECT` for `hk_app` and `hk_readonly`; rows for the lists that are seeded today: banks, sheba codes, BINs `research`; countries (15 of all) and Moadian units (20 of all) `sample`. The tables of `ref` in SQL 40 (`psp`, `sayad_credit_status`) and SQL 50 (`sstid_vat_rate`, `ssi_job_code`) get their row in their own file | the version is written in nine tables under four different column names (`data_version`, `divisions_version`, `list_version`, `snapshot_version`), only three have a source, and the sheba codes, BINs and countries have no version at all **[verified]**. Those columns stay; `ref.dataset` is what the API reads |
| `catalog.category_guard`: advisory lock `catalog.category:<tenant>` before the cycle check | two people who move A under B and B under A at the same time get a cycle **[verified: both commits succeeded]**; `category_path` then stops at depth 10 and answers a wrong path and a wrong posting group |
| `catalog.bom_line_guard` and the activation in `bom_guard`: advisory lock `catalog.bom:<tenant>` | the same race for a kit inside a kit; no lock exists there **[verified]** |
| `catalog.barcode_guard`: the prefix lock only when the first two digits are 02 or 20 to 29, the values that the CHECK of `scale_barcode_pattern.prefix` allows | today every 13-digit barcode takes it **[verified]**: deadlocks and waiting for nothing (1.5) |
| `parties.bank_account_guard`: compare the bank with the sheba only when `sheba` or `bank_code` changes | today it compares at **every** update **[verified]**. After a new list an old account could not even be deactivated or moved by a merge |
| Way to erase a person: function `parties.erasure_approved(tenant, party)` (`STABLE`, `SECURITY INVOKER`: an approved `erase` request exists for a member of the merged family); `party_guard`, `legacy_code_guard` and two new guards instead of `forbid_mutation` on `party_merge` and `party_taxpayer_inquiry` let **only** the personal columns become empty, and only when it says yes; column grants `UPDATE (loser_snapshot, winner_before)` and `UPDATE (taxpayer_name, raw)` for `hk_app` | a merged row is read-only and the two tables are append-only without any `UPDATE` grant **[verified]**, so names and national ids in them could never be erased. The shape of the guard was tried as `hk_app` with RLS: without a request, with another column and with another content it refuses **[verified]** |
| Permissions `parties.party.export` (admin, accountant) and `catalog.item.export` (admin, accountant, purchaser) with their texts | the list of customers with mobiles is what a shop would least like to lose. Reading a page is not the right to take the whole list away; reports have `ledger.report.export` for the same reason |
| Notification template `core.import_finished` (fa and en, in-app, category `core.system`; variables: kind, new, changed, wrong) | templates exist for exports and dead jobs, none for a finished import **[verified]** |
| `mutation:masterdata` green, added to `MUT_SECTIONS` in `run_all.sh`; `gate: true` in the nightly job | SQL 25 is the only finished file without the mutation gate **[verified]**. A survivor needs a reason in `MUT_ALLOW`. Nobody knows the number of survivors yet: **run it on the first day** and write the number into the wave note, because it decides how much of the slice it takes |

`sync_event_subscribers` (1.6) needs no SQL change: the column `enabled` exists and `fanout` reads it **[verified]**.

**CI in three jobs.** `backend` today runs `test-py` (about 28 minutes) and `api-contract` (about 9) one after the other **[verified, ADR 0008]**. S14 makes `api-contract` a job of its own and cuts `test-py` in two parts by folder: `test-py-modules` runs `security` and `integration/{ledger,ref,parties,catalog}`, `test-py-core` everything else.
The same names in `run-local.sh` and in both `ci.yml`; `backend` stays as the short name for all of them. The `ci-self` test checks that every test folder is in exactly one part, so the folder of a later module cannot be forgotten. New minutes go into ADR 0008.

**Proves**: INV-REF-01, INV-REF-02, INV-MD-02, 03, 04 (the security lints of Phase 1 over the three schemas), INV-MD-08 (SQL suite plus mutation), INV-TXT-01 again with the sort vectors.

| Test | Shows |
|---|---|
| `unit/kernel/test_iran_validators.py::test_vectors`, `::test_normalize_vectors` | Python = `iran_id_vectors_v1.json` (57 vectors) and the new `testdata/ids/iran_id_normalize_v1.json` |
| `integration/kernel/test_validators_differential.py::test_sql_equals_python` | Hypothesis: random and nearly right numbers, SQL = Python |
| `frontend/packages/text/test/iran-id.spec.ts` | TypeScript = both files, `normalizeMobile` and the others added |
| `integration/kernel/test_fa_sort.py` | `testdata/text/fa_sort_v1.json`: names in the right order, Arabic and Persian letters equal, index is used (`EXPLAIN`) |
| `property/kernel/test_iran_validators.py::test_valid_constructions`, `::test_single_digit_substitution_detected` | numbers built with a right check digit are valid; one changed digit of a sheba, card or GTIN is always found. Not claimed for the national code, where two remainders share a digit |
| `integration/ref/test_{reference,loader}.py` | read-only for the application, version, source, sample mark; load twice, older version, removed row, wrong hash; an account of `ghavamin` can be edited, deactivated and merged after a new list |
| `integration/core/test_shared_scope.py` | the table of 1.1, cell by cell, with a member of one company, of two, and without a limit; also `mask` and `require_fields` |
| `integration/runtime/test_subscriber_sync.py` | no delivery for a missing module; after `hk migrate` still a pending delivery for `core.sms.sent`, `core.audit.checkpoint_created` and `rules.*`; an installed module switches on again; every subscriber is in one of the three groups |
| `integration/kernel/test_batches.py` | crash after batch 3 and a second run: no row twice, no row missing; a deadlock is repeated; the person who asked loses his role after batch 2: batch 3 refuses; a job without a person refuses |
| `integration/catalog/test_barcode_locks.py` | two people add 626… codes and nobody waits; a pattern on 21 and a code that starts with 21 at the same moment: one of them is refused |
| `integration/parties/test_erasure_guards.py` | each guard refuses without a request, for another person, for another column and for another content |

The vector file is one file in the end: `testdata/ids/iran_id_vectors_v1.json` must be byte for byte equal to `docs/design/sql/tests/iran_id_vectors_v1.json` (a unit test compares, as for `fa_norm`). `docs/design/sql` stays the master.

**Edge cases**: `NULL`, empty, only spaces; Arabic digits, zero-width characters and dashes inside a number; `1234567890` that Excel turned into `123456789` or `1.23457E+09` (the reader sees a number cell: 9 digits are padded with a warning, scientific text is refused); `1111111111` (never valid, never overridable);
`10861974687` (wrong check digit, seen in real data); 14-digit economic code; a sheba with spaces and small letters; a card that starts with an unknown BIN (valid, bank unknown); sheba of a merged bank (052: `ghavamin`, today part of `sepah`); sheba 062 (`ayandeh`: licence withdrawn, today `melli`; the page shows the note); a code that no list knows, for example 067 (valid, bank unknown, never refused);
a province list that is empty (the API returns an empty list with `kind = null`, and the address form takes the city as text); two processes run `hk migrate` at once (lock of ADR 0010); a `hkref` file with an unknown column; a sheet with 50 columns of which 3 are known; a cell that starts with `=`, `+`, `-`, `@` in the writer.

**Performance**: `fa_sort_key` below 10 µs per name; `hk ref load` of 1,000,000 generated sstid rows below 3 minutes with `COPY` into a temporary table (the size of the official list is not known yet).

**Acceptance**: `uv run --project backend pytest backend/tests -q -k "validators or fa_sort or spreadsheet or ref or shared_scope or subscriber_sync or batches or barcode_locks or erasure_guards"`; all ledger import tests of S10 and export tests of S12 pass unchanged except for the renamed codes; `run_all.sh` without `KEEP_DBS`: PASS for every section;
`HK_MUTATION_SECTIONS="mutation:core mutation:ledger mutation:masterdata" tools/ci/run-local.sh --db-prefix s14_ --sql-in-place --mutation sql` green.

**If time gets short**: `ref/**` with its loader, `cli/ref.py` and `integration/ref` touch no file of the rest, so a second engineer can take them in the same wave. The CI split and the mutation run are not optional.

**Seams**: `kernel/spreadsheet` for every later import (Phases 3, 5, 7); `ref.dataset` for the owner panel (Phase 8); `ScopeColumns.shared` for warehouses and price rules that belong to all companies.

### S15 Parties records (parallel with S16)

**Scope**: party with roles, contacts, addresses, bank accounts, relations, holds, credit settings; groups, payment terms, code series; lists, pick and lookup; custom fields; person data requests; events. Duplicates by exact identifier only; similar names, merge and the ledger come in S17.

**Owns**: `parties/{__init__.py,_spec/{records,setup}.py}`, `parties/{api,domain,infra,http}/{records,roles,contact_points,holds,setup,search}*.py`, `parties/api/{duplicates,erasure}.py`, `parties/api/errors/{records,setup}.yaml`, `contracts/events/parties.py`,
`backend/tests/*/parties/**`, `backend/tests/support/{parties.py,routes/parties.py}`. Error texts are in the two `errors/*.yaml`, permission texts exist (1.11). No SQL edits in this wave.

**Publishes** (`parties/api`; DTO fields as in doc 04 §5-3 with ids instead of codes, 1.2)

```python
class PartyService:
    async def create(self, uow, cmd: PartyCreate) -> PartyOut: ...
    async def update(self, uow, party_id: UUID, patch: PartyPatch, row_version: int) -> PartyOut: ...       # an absent field stays, null clears
    async def set_status(self, uow, party_id: UUID, status: Literal["active", "inactive"], row_version: int) -> PartyOut: ...
    async def upsert_role(self, uow, party_id: UUID, role: PartyRoleIn, row_version: int | None) -> PartyRoleOut: ...
    async def deactivate_role(self, uow, role_id: UUID, row_version: int) -> None: ...
    async def ensure_role(self, uow, party_id: UUID, role: PartyRole) -> None: ...                         # first sale or purchase (Phase 3); no change when it exists
    async def add_contact(self, uow, party_id: UUID, c: ContactIn) -> ContactOut: ...                      # update_contact, remove_contact; the same three for address
    async def add_bank_account(self, uow, party_id: UUID, a: BankAccountIn) -> BankAccountOut: ...         # update_bank_account (also is_active); never removed, payments may point to it
    async def add_relation(self, uow, party_id: UUID, r: RelationIn) -> RelationOut: ...                   # remove_relation
    async def place_hold(self, uow, party_id: UUID, h: HoldIn) -> HoldOut: ...                             # HoldIn{scope, source, reason}
    async def release_hold(self, uow, hold_id: UUID, note: str) -> HoldOut: ...
    async def add_legacy_code(self, uow, party_id: UUID, lc: LegacyCodeIn) -> LegacyCodeOut: ...
    async def validate(self, uow, cmd: PartyCreate) -> ValidationReport: ...                               # writes nothing; {normalized, problems[], warnings[], duplicates[]}
class PartySetupService:                                          # groups, payment terms, code series
    async def create_group(...); async def update_group(...)      # code and role never change
    async def create_payment_term(...); async def replace_payment_term(self, uow, term_id: UUID, cmd: PaymentTermIn, row_version: int) -> PaymentTermOut: ...
    async def create_code_series(...); async def update_code_series(...)
class PartyQuery:
    async def get(self, uow, party_id: UUID, *, follow_merge: bool = True) -> PartyOut: ...
    async def search(self, uow, req: ListRequest) -> Page[PartyListItem]: ...
    async def pick(self, uow, q: str, *, role: PartyRole | None = None, company_id: UUID | None = None, limit: int = 20) -> list[PartyPick]: ...
    async def find_by_identifier(self, uow, *, national_id=None, economic_code=None, mobile=None, sheba=None, legacy: LegacyRef | None = None) -> list[PartyListItem]: ...
    async def canonical(self, uow, party_id: UUID) -> UUID: ...
    async def require_usable(self, uow, party_id: UUID, *, role: PartyRole, company_id: UUID, purpose: Literal["sales", "purchase", "payment", "none"]) -> UsableParty: ...
    async def role_settings(self, uow, party_id, role, company_id) -> RoleSettings | None: ...             # parties.role_settings
    async def credit_settings(self, uow, party_id, company_id) -> CreditSettings: ...
    async def hold_state(self, uow, party_id) -> HoldState: ...
    async def primary_bank_account(self, uow, party_id) -> BankAccountOut | None: ...
```

- `PartyCreate` in its smallest form is `{"name": "..."}`: `person_type = natural`, code from the series, no role. The page sends the role of the page it is on.
- `UsableParty{party_id, code, name, substituted}`: a merged id answers its winner; inactive → `parties.party.inactive`; an active hold of the purpose → `parties.party.on_hold` with the hold ids and the kind, not the reason text (it may hold private words; who may read the party reads it there).
- Events (`contracts/events/parties.py`, payloads of doc 04 §5-8 with one change): `PartyCreated, PartyRenamed, PartyIdentityChanged, PartyStatusChanged, PartyRoleChanged, PartyHoldPlaced, PartyHoldReleased, PartyBankAccountChanged`. `PartyRenamed` also carries `company_id` and is sent when code, name **or company** changes, because the ledger value has the same company limit (S17).
- Setting `parties.duplicate.threshold` and custom-field entity `parties.party` are registered in SQL **[verified]**; the fragment declares them. Hooks: `PartyErasureHook` (subject type `party`) and `ControlTotals` (`parties.party_count` by status and role). No retention class: master data has no period of its own and goes with the business; a single person goes with an erase request.
- **Erasing a person** (`PartyErasureHook`, core calls it for a request that a second person has approved):
  - `locate` takes the id of a winner **or** of a merged row and works on the whole family: the party, contacts, addresses, accounts, `party_merge.loser_snapshot` and `winner_before`, `party_taxpayer_inquiry.taxpayer_name` and `raw`, `party_legacy_code.legacy_name`.
  - It asks every `PartyUsageProbe` (S14). A family with legal records is kept, with `KeepReason.LEGAL_RECORD`; `apply` asks again, because a voucher may have come since the approval.
  - `apply` empties what the plan names, writes the name «شخص حذف‌شده» and keeps the code, so old lists stay readable. It sends `PartyRenamed`, and the value in the ledger follows. A snapshot becomes `{"erased": true}`; the numbers and dates of the merge stay.

**Endpoints** (all under `/api/v1`; operation id `parties_<resource>_<action>`)

| Method and path | Permission | Idempotency | Lock |
|---|---|---|---|
| GET `/parties` (`q, role, group_id, company_id, status, has_hold, city_code, city_name, cf__<key>`; sort `name` default, `code`, `-id`), `/parties/pick`; POST `/parties/lookup` (READ; body with one of national id, economic code, mobile, sheba, old code) | `parties.party.read` | — | — |
| POST `/parties` | `parties.party.create`; plus `parties.party.override_id` and `parties.bank_account.manage` when the body needs them | recommended | — |
| POST `/parties/validate` | `parties.party.read` | — | — |
| GET, PATCH `/parties/{id}`; POST `/parties/{id}/status` | `.read`, `.update` | — | `If-Match` |
| GET, POST `/parties/{id}/roles`; PATCH, DELETE `/party-roles/{id}` | `.read`, `.update` | — | `If-Match` on PATCH, DELETE |
| GET, POST `/parties/{id}/contacts`, `/addresses`; PATCH, DELETE `/party-contacts/{id}`, `/party-addresses/{id}` | `.read`, `.update` | — | `If-Match` |
| GET, POST `/parties/{id}/bank-accounts`; PATCH `/party-bank-accounts/{id}` | `parties.bank_account.read` (masked with `parties.party.read` only), `.manage` | — | `If-Match` |
| GET, POST `/parties/{id}/relations`; DELETE `/party-relations/{id}` | `.read`, `.update` | — | `If-Match` |
| GET, POST `/parties/{id}/holds`; POST `/party-holds/{id}/release` | `.read`, `parties.hold.manage` | recommended | none: the row has no version **[verified]** and can be released once |
| GET, POST `/parties/{id}/legacy-codes` | `.read`, `.update` | — | — |
| GET, POST `/party-groups`; PATCH `/party-groups/{id}`; GET, POST `/payment-terms`; PUT `/payment-terms/{id}` | `parties.party.read`, `parties.setup.manage` | — | `If-Match` |
| GET, POST, PATCH `/party-code-series[/{id}]`; GET `/parties/next-code?role=&group_id=` | `parties.setup.manage`; `parties.party.create` | — | `If-Match` |

Static paths (`/parties/pick`, `/parties/lookup`, `/parties/next-code`) are registered before `/parties/{id}`. `next-code` only shows what the series would give; it consumes nothing and may differ at the save.

**Database**: tables `party, party_role, party_contact, party_address, party_bank_account, party_relation, party_hold, party_legacy_code, party_group, payment_term, payment_term_line, code_series`; functions `next_party_code, role_settings`; view `v_party_hold_state`.
Map `HK_PARTY_*` and the constraints of doc 04 §5-9 to error codes (`db_prefixes`, `db_constraints` in the yaml). `test_error_map.py` reads from the database every `HK_` code **and** every named CHECK, unique and EXCLUDE constraint of the schema `parties`: each one is mapped or stands in a list with the reason why no request can reach it. So a new rule cannot become a 500. S16 does the same for `catalog`.

**Proves**: INV-PTY-01 to 13, 18, 22, 23, 26; party half of INV-MD-01 to 08. INV-PTY-19 and 20 have only their tables here and are proven in S17.

**Edge cases**
- Identity: national code pasted from Excel without its first zero (warning, padded, shown to the user); wrong check digit → 422 with `overridable = true` and saved only with a reason of 5 characters **and** `override_id`; `1111111111` never; national id of a person sent as a legal one; person type changed from natural to legal while a national id and a birth date exist (422 names the fields to clear);
  12-digit economic code; foreign person without any id; two clerks save the same national id in the same moment (unique index → 409 with the first one, not 500).
- Name: Arabic ي and ك, double spaces, zero-width characters, a line break pasted from a chat, only an emoji, 300 characters; name with a title («آقای …») is kept as typed.
- Code: `۱۰۲۳` = `1023`; a code by hand that the series would give next (the series skips it); code changed while a voucher is posted; a series whose number passes its width (`999` → `1000`, not cut).
- Shared records: a clerk of company A sees shared customers and those of A, not of B; asks for a customer of B by id → 404; saves a credit limit → role row of A; tries `company_id = null` on a customer of A → 403 with a clear text; a user with two companies.
- Company change: narrowing a party to A while a role row of B exists (`HK_PARTY_ROLE_COMPANY_SCOPE`); party of a trial company never leaves it (`rehearsal_scope`).
- Contacts: two primary mobiles in one request; the same mobile twice; foreign number; phone with an extension; e-mail with capitals; removing the primary (the next one does not become primary by itself; the page asks).
- Addresses: city outside its province; address without province while `ref.province` is empty (`city_name` as text); foreign address with an Iranian postal code; 9-digit postal code; more than one registered address.
- Bank: sheba whose bank differs from the chosen bank (`bank_mismatch`); sheba of a merged bank and of `ayandeh` (saved, the note is shown); card only; changed sheba clears `verified`; a user without `bank_account.read` sees `…1234` and cannot save it back (1.8).
- Holds: two people place the same hold (one active per scope and source); release twice (409); hold on a shared party by a manager of one company (403, 1.1); an inactive party with a hold.
- Payment term with 99.99 %; with 1,000 lines; replaced while another request creates a party with it.
- Anonymous customer («مشتری عمومی»): cannot get an id, a credit limit or a consignment role, is not merged, is never a duplicate.
- Request limits: 20 of each child per request; tenant `read_only` → 423; assistant principal → 403 on every write, allowed on `validate`.
- Person data request `erase`: a party without documents; one with a voucher (kept, `legal_record`); one that gets a voucher between approval and execution; the request names a merged row; a winner with two merged rows; a party with an inquiry; the shared phone number of two people is erased only for one. The ledger is the only probe today, so until S17 the tests use a probe of their own.

**Performance** at 200,000 parties: list page p95 below 100 ms, with `q` below 150 ms; `pick` by mobile or code below 10 ms, by a word that does not exist below 150 ms; create below 60 ms (server side). `role` as a filter uses `EXISTS` on `party_role_lookup`; check the plan for a role that every party has.

**Acceptance**: `uv run --project backend pytest backend/tests -q -k parties`; the route matrix with the limited member; ADR «اشخاص: رکورد مشترک، نقش و توقیف».

**Seams**: `require_usable`, `ensure_role`, `credit_settings`, `hold_state` for sales and purchase (Phase 3), `primary_bank_account` for payments (Phase 4). `verify_bank_account` (v2) has no route: the permission exists and stays unused. `PartyService.create` calls `DuplicateCheck.find(uow, cmd)` from `parties/api/duplicates.py`; S17 replaces its body, not the call.

### S16 Catalogue items (parallel with S15)

**Scope**: units, categories, brands, posting groups, attributes and sets, items with up to three axes, variants, units of an item, barcodes (own and internal), images, suppliers, old codes, code series, serial/batch/expiry/warranty flags, tax and Moadian fields, the usage lock, lists and pick, custom fields, events.

**Owns**: `catalog/{__init__.py,_spec/{items,setup}.py}`, `catalog/{api,domain,infra,http}/{items,variants,barcodes,setup,search}*.py`, `catalog/jobs/party_merge.py`, `catalog/api/errors/{items,setup}.yaml`, `contracts/events/catalog.py`, `backend/tests/*/catalog/**`, `backend/tests/support/{catalog.py,routes/catalog.py}`,
`rules/{api,http}/tax_categories.py` with its line in the spec of `rules`, `packages/i18n/src/locales/{fa,en}/catalog.json` (names of the tax categories only, 1.11); SQL 25 and its tests in this wave.

**Publishes** (`catalog/api`)

```python
class CatalogService:
    async def create_item(self, uow, cmd: ItemCreate) -> ItemOut: ...
    async def update_item(self, uow, item_id: UUID, patch: ItemPatch, row_version: int) -> ItemOut: ...
    async def set_status(self, uow, item_id: UUID, status: Literal["active", "inactive"], row_version: int) -> ItemOut: ...
    async def delete_item(self, uow, item_id: UUID, row_version: int) -> None: ...                          # only before the first use
    async def add_variants(self, uow, item_id: UUID, cmd: VariantMatrixIn) -> VariantMatrixOut: ...         # VariantMatrixIn{axes, only, pattern, internal_barcodes}; Out{created[], existing[]}
    async def convert_to_variants(self, uow, item_id: UUID, cmd: ConvertIn, row_version: int) -> ItemOut: ... # the first variant keeps its id
    async def update_variant(self, uow, variant_id: UUID, patch: VariantPatch, row_version: int) -> VariantOut: ...
    async def replace_uoms(self, uow, item_id: UUID, uoms: list[ItemUomIn], row_version: int) -> list[ItemUomOut]: ...
    async def add_barcode(self, uow, item_id: UUID, b: BarcodeIn) -> BarcodeOut: ...; async def remove_barcode(self, uow, barcode_id: UUID) -> None: ...
    async def allocate_internal_barcodes(self, uow, item_id: UUID, cmd: AllocateIn) -> list[BarcodeOut]: ...
    async def set_images(self, uow, item_id: UUID, images: list[ItemImageIn], row_version: int) -> list[ItemImageOut]: ...
    async def upsert_supplier(self, uow, item_id: UUID, s: ItemSupplierIn, row_version: int | None) -> ItemSupplierOut: ...
    async def add_legacy_code(self, uow, item_id: UUID, lc: ItemLegacyCodeIn) -> ItemLegacyCodeOut: ...
    async def validate(self, uow, cmd: ItemCreate) -> ValidationReport: ...
class CatalogSetupService: ...                                    # create_/update_ for uom, category (also move, delete), brand, posting_group, attribute, attribute_value, attribute_set, code_series
class CatalogQuery:
    async def get_item(self, uow, item_id) -> ItemOut: ...;  async def get_sku(self, uow, variant_id) -> SkuOut: ...
    async def search_items(self, uow, req) -> Page[ItemListItem]: ...;  async def search_skus(self, uow, req) -> Page[SkuListItem]: ...
    async def pick_skus(self, uow, q: str, *, company_id: UUID | None, sellable: bool | None = None, purchasable: bool | None = None, limit: int = 20) -> list[SkuPick]: ...
    async def convert_qty(self, uow, item_id, qty, from_uom, to_uom) -> Decimal: ...;  async def uoms(self, uow, item_id) -> list[ItemUomOut]: ...
    async def tax_profile(self, uow, variant_id) -> SkuTaxProfile: ...;  async def posting_attributes(self, uow, variant_id) -> dict[str, str]: ...
    async def require_sellable(self, uow, variant_id, *, purpose: Literal["sales", "purchase"], company_id) -> SkuOut: ...
class ItemImageOwner(AttachmentOwner): ...                        # register_attachment_owner("catalog.item", ...)
```

- Smallest `ItemCreate`: `{"name": "...", "base_uom_id": "..."}`: a simple stock item, code from the series, posting group and tax category from the category. The code of a simple item and of its only variant change together (deferred check of the database **[verified]**).
- Events: `ItemCreated, ItemUpdated, ItemStatusChanged, VariantCreated, VariantChanged, BarcodeAdded, BarcodeRemoved` in `contracts/events/catalog.py`. `catalog.item.locked` is written by a trigger **[verified]**: declare the payload class and compare it with the row of the trigger in a test. A matrix of 500 variants with internal barcodes writes 1,000 events of one record: one lock (1.6), below the time limit of a request, and the largest single request of the phase.
- `ControlTotals`: `catalog.item_count` by type and status, `catalog.variant_count`, `catalog.barcode_count` by source; S18 adds `catalog.price_totals` (active rows and the sum of the prices for each list). They go into the `.hkx` file; `integration/catalog/test_restore.py` exports and imports a business and compares. No retention class, as for parties (S15).
- Subscriber `catalog.party_merge` → `catalog.rewire_merged_party(merge_id)`: price lists and suppliers follow the winner. It runs from S17 on; the test of S16 writes the merge with SQL.

**Endpoints**

| Method and path | Permission | Idempotency | Lock |
|---|---|---|---|
| GET `/catalog/items` (`q, category_id` with children, `has_category, brand_id, item_type, status, locked, company_id, has_barcode, cf__<key>`; sort `name`, `code`, `-id`), `/catalog/skus`, `/catalog/skus/pick` | `catalog.item.read` | — | — |
| POST `/catalog/items`; POST `/catalog/items/validate` | `catalog.item.manage`; `.read` | recommended | — |
| GET, PATCH, DELETE `/catalog/items/{id}`; POST `/{id}/status` | `.read`, `.manage`, `catalog.item.delete` | — | `If-Match` |
| POST `/catalog/items/{id}/variants`; POST `/{id}/convert-to-variants`; PATCH `/catalog/variants/{id}` | `.manage` | recommended | `If-Match` on the last two |
| GET, PUT `/catalog/items/{id}/uoms` | `.read`, `.manage` | — | `If-Match` of the item |
| POST `/catalog/items/{id}/barcodes`, `/{id}/barcodes/allocate-internal`; DELETE `/catalog/barcodes/{id}` | `.manage` | recommended | none: a barcode has no version and never changes |
| PUT `/catalog/items/{id}/images` | `.manage` | — | `If-Match` of the item |
| GET, POST `/catalog/items/{id}/suppliers`; PATCH `/catalog/item-suppliers/{id}`; GET, POST `/catalog/items/{id}/legacy-codes` | `.read`, `.manage` | — | `If-Match` on PATCH |
| GET `/catalog/variants/{id}/posting-attributes` | `.read` and `ledger.account.read` | — | — |
| GET `/rules/tax-categories` (`{code, kind, title_key}`; seven rows, names in `catalog.json`) | any member (`permission=None`) | — | — |
| `/catalog/uoms`, `/categories` (+ `/tree`), `/brands`, `/posting-groups`, `/attributes` (+ `/{id}/values`), `/attribute-sets`, `/code-series`; `/items/next-code` | read `.read`; write `catalog.setup.manage` | — | `If-Match` |

**Database**: all `catalog.*` tables except prices, recipes and scale patterns; functions `next_item_code, allocate_internal_barcode, convert_qty, category_path, category_posting_group, posting_attributes, check_item_integrity, rewire_merged_party`; views `v_sku, v_category_effective, v_item_uom_effective, v_barcode_lookup`. SQL changes in this wave: only what the tests find.

**Search of SKUs**: `v_sku` has no search column, and `LIKE` on its `display_name` takes 312 ms at 200,000 rows **[measured]**. The query starts at `catalog.item.name_search` (items with at least one of the words), then joins the variants, and the remaining words must be in the name suffix or its search key («کفش طبی ۴۲ مشکی» finds one SKU). Never filter on `display_name`.

**Proves**: INV-CAT-01 to 09, 18 to 25, 27, 28, 29; catalogue half of INV-MD-01 to 08; INV-MD-09 for items.

**Edge cases**
- Lock (INV-CAT-06, 27): the first use comes from Phase 3 services, but the tables and triggers of SQL 30 exist **[verified]**. The test inserts one stock move and one invoice line with SQL, then proves base unit, type, tracking flags, axes and factors are refused (`catalog.item.locked`), names, barcodes and new units still work, and exactly one `catalog.item.locked` event exists, also when two moves race.
- Matrix: 3 axes with 10 × 10 × 6 = 600 → 422 before any write; the same request twice (existing ones skipped); a value added later; code collision (`-2`); pattern without `{a2}`; code longer than 60; a value that is inactive; converting a simple item that is already used (id kept, so stock and prices stay); converting back is not possible (text says why).
- Units: carton with factor 0; factor `0.333333333333` (12 decimals; 13 are refused); base unit changed before and after use; a unit used by a barcode is removed; two sales defaults; a Moadian unit code that is not in the list: refused (`catalog.uom.moadian_unit_unknown`, 422) with the advice to leave it empty. Items, invoices and tax lines all have a foreign key to this list **[verified]**, so a code of its own would only fail later. An empty code hinders nothing before Phase 5.
- Barcodes: the same code on two items (409 names the other item only to who may read it); EAN-13 with a wrong check digit; 12-digit UPC-A and its 13-digit form (one item); a manufacturer code that starts with an active scale prefix; internal code for 500 variants in one request; the code space used up; barcode with letters and Persian digits; the same code for piece and carton.
- Category: move into its own child; depth 11; delete with items or children (409 with the number); two moves at once (lock of S14); a category without posting group under one with a group; inactive category stays on its items.
- Flags: serial on a service; expiry without batch; shelf life without expiry; warranty provider that was merged or belongs to a trial company; warranty `activation`.
- Tax fields: 12-digit sstid; sstid without kind; sstid not in the snapshot (`W_SSTID_NOT_IN_SNAPSHOT`; a warning is the normal case while the list is empty); trade tracking code with Persian digits.
- Images: a file still `scan_failed` (the item keeps it, the reader gets the state, not a broken picture); 11 images (limit 10); PDF as an image; the same file on two items; delete the primary; an attachment of another member (`require_linkable`).
- Company: item of company A in a recipe of a shared item; item of a trial company; delete an item that somebody else has open (412).
- Concurrency: two clerks create an item in the same category (two different codes); 20 workers allocate internal barcodes (`test_parallel_internal_barcodes_unique`); the first stock move and a change of the base unit at the same moment (`test_first_use_vs_base_uom_change`: exactly one of them succeeds).
- `posting_attributes` of an item without group and category gives `attr:item_type` only, never `null` (INV-MD-09).

**Performance** at 200,000 items (300,000 SKUs): list p95 below 100 ms, `q` below 150 ms, `pick_skus` by code or barcode below 10 ms, by words below 200 ms; matrix of 500 variants below 3 s; tree of 2,000 categories below 100 ms.

**Acceptance**: `uv run --project backend pytest backend/tests -q -k "(catalog and not (price or bom or scale)) or tax_categories"`; mutation of `masterdata` if SQL changed; ADR «کالا، سایز و رنگ، بارکد و قفل پس از استفاده».

**If time gets short**: suppliers and old codes of an item (their tables, service methods and three routes) move to S18. S19 needs both in wave 11. The lock, the barcodes and the matrix never move.

**Seams**: `require_sellable`, `posting_attributes`, `tax_profile`, `convert_qty` for Phase 3 and 5. `consignment_policy` is stored and shown read-only; the consignment pages come with Phase 3. `VariantMatrixIn.only` is what the matrix entry in documents sends.

### S17 Duplicates, merge and the ledger link (parallel with S18)

**Scope**: similar-name check at creation, duplicate list and dismissal, tuning kit for the threshold, merge with preview and approval, the party dimension of the ledger (created, renamed, merged, batch labels, four gaps), who still needs a party (erase, merge preview), posting attributes, buyer profile for Moadian, taxpayer inquiry store, rehearsal boundary.

**Owns**: `parties/_spec/identity.py`, `parties/{api,domain,infra,http}/{duplicates,merge,ledger_link,tax_identity}*.py`, `parties/api/{records,search,erasure}.py` (only the added methods), `parties/api/errors/identity.yaml`, `ledger/api/{dimensions,posting_lines,party_usage}.py`, `ledger/_spec/master.py` (the lines of the new hooks), `ledger/jobs/party_dimension.py`, `ledger/infra` queries those files need, `contracts/events/parties.py`,
`testdata/parties/{duplicates-sample.json,README.md}`, `backend/tests/*/parties/test_{duplicate,merge,ledger_link,tax_identity,rehearsal,erasure,posting_attributes}*.py`, `backend/tests/*/ledger/test_party_dimension*.py`, `tools/dev/duplicate_tuning.py`; SQL 25 and its tests in this wave.

**Publishes**

```python
class DuplicateCheck:                                             # called by PartyService.create, update, validate
    async def find(self, uow, cmd: PartyCreate | PartyPatchView, *, exclude: UUID | None = None) -> DuplicateReport: ...
        # DuplicateReport{certain: list[DuplicateCandidate], possible: list[DuplicateCandidate], more: int, hidden: int}
    async def find_many(self, uow, rows: Sequence[PartyCreate]) -> list[DuplicateReport]: ...               # up to 500 rows of a file (S19), one query per sign, see below
class PartyMergeService:
    async def preview(self, uow, winner_id: UUID, loser_id: UUID) -> MergePreview: ...      # + the row_versions, the approval that is needed, rule_keys of the ledger as a warning
    async def merge(self, uow, req: MergeRequest) -> MergeOut: ...                          # MergeRequest{winner_id, loser_id, winner_version, loser_version, reason, approval_request_id}
class PartyMergeApprovalHandler(ApprovalHandler): subject_type = "parties.party.merge"      # provides={"approval_handler": (...)}
class PartyQuery:  # added
    async def duplicate_candidates(self, uow, party_id, *, threshold: int | None = None) -> list[DuplicateCandidate]: ...
    async def posting_attributes(self, uow, party_id, role, company_id) -> dict[str, str]: ...
    async def ledger_identities(self, uow, *, after: UUID | None, limit: int = 500) -> list[PartyLedgerIdentity]: ...   # active parties in id order, for the nightly check
    async def ledger_identity(self, uow, party_id) -> PartyLedgerIdentity: ...;  async def moadian_profile(self, uow, party_id) -> MoadianBuyerProfile: ...
class PartyDimensionLabels(DimensionLabelProvider): source_module = "parties"               # provides={"dimension_label_provider": (...,)}; labels() in one query, chunks of 1,000
class PartyService:  # added; the caller is the tax module (Phase 5)
    async def record_taxpayer_inquiry(...) -> UUID: ...;  async def mark_tax_identity_confirmed(...) -> None: ...;  async def dismiss_duplicate(self, uow, a, b, reason) -> None: ...
```

**Duplicates.** `parties.find_duplicate_candidates` works only for a row that exists **[verified]**. New SQL function `parties.find_duplicate_matches(p_name, p_national_id, p_economic_code, p_shebas text[], p_mobiles text[], p_exclude uuid, p_min_similarity, p_limit)` (`SECURITY INVOKER`, same KNN on `name_key`); the old one becomes a call to it, so there is one rule.

| Sign | Score |
|---|---|
| same national id / economic code / sheba | 100 / 97 / 95 |
| same mobile | `min(99, 60 + 0.4 · token_set_ratio)` of the name keys |
| only the name, and there is no kind of sign (mobile, national id, economic code) that both persons have | `token_sort_ratio` of the name keys |
| only the name, and both have a sign of one kind and it differs | no candidate |

- **This differs from doc 04 §5-6-2**, which takes `token_set_ratio` for a name alone. That measure gives 100 as soon as the words of one name are part of the other: «علی محمدی» and «علی محمدی نژاد», «نوین» and «نوین برق خزر». Measured with invented names, new persons who raise an alarm at the threshold 92, although nobody is there twice **[measured]**:

| People in the business | rule of doc 04 | `token_sort_ratio` alone | the rule above; 85 % of the old and 95 % of the new persons have a mobile |
|---|---|---|---|
| 2,000 | 14 % | 8 % | 2 % |
| 10,000 | 38 % | 20 % | 5 % |
| 50,000 | 77 % | 47 % | 16 % |

  An alarm at every third customer teaches people to click it away. The coordinator writes the rule as a change request for doc 04 **before** wave 10; without it S17 does not start this part.
- `possible` counts from the threshold up (setting, 92). At creation the answer shows at most five candidates, the highest score first, and `more` says how many are left. `duplicate_ack` must contain the ids that were shown; a new candidate asks again; the ids become `duplicate_dismissal` rows.
- The softer comparison (`token_set_ratio`, also with different mobiles) stays where nobody is stopped by it: the list «افراد مشابه» on the page of a person (`duplicate_candidates`). That list also shows everybody with the same mobile or sheba, whatever the score.
- The check runs before the code is taken (1.5). A candidate of a company the user may not see is counted in `hidden` and never named: «یک مورد شبیه در شرکت دیگری هست که شما به آن دسترسی ندارید.»
- `find_duplicate_matches` looks at the 100 nearest names, like the old function **[verified]**. It drops the pairs of the last row of the table **before** that limit; otherwise a hundred people called «علی محمدی» with other mobiles would hide the one without a mobile. A test makes 150 of them.
- In a file (`find_many`) a name alone counts only when the name keys are **equal**. The search for near names takes about 50 ms for each name **[measured]**, that is 40 minutes for 50,000 rows; equal keys, identifiers, mobiles and shebas are one query each for 500 rows. Two similar persons from a file are found later on the page «افراد مشابه».

**Merge** (doc 04 §5-6-3): permission without company scope and a recent second factor (`critical_actor`); both rows locked in id order; versions compared; approval when a policy for `parties.party.merge` is active (fingerprint = both ids, both versions, reason; the fragment declares `approval_subject_types=("parties.party.merge",)`, no SQL is needed **[verified]**);
`participants` = enabled subscribers of `parties.party.merged` (so missing modules are not waited for, 1.6); `parties.merge_parties`; event; audit with the moved numbers. There is no undo, and the page says so.

**Ledger link, four gaps in finished code [verified]**

| Gap | Fix |
|---|---|
| `DimensionResolver` asks one label per party, so a payroll voucher with 500 people makes 500 queries | `labels()` for all missing ids at once |
| A value made late, at the first posting, has no company, although the event path sets it; the value of a customer of A is then usable in B | `DimensionLabel.company_id` goes into `ensure_value` |
| Values are unique by code. Party X gets a new code and party Y takes the old one; a voucher for Y before the event of X arrives fails with a unique error | `ensure_value` first refreshes the value that holds the code from its own label, then inserts |
| `rename()` ignores a changed company | takes `company_id`; `follow_party` reads it from `PartyRenamed` |

The nightly integrity run of S12 gets the check `party_dimension_drift` (D-M04), in pages of 500 over `PartyQuery.ledger_identities`: an active party without a value gets one (`ensure_value`: the event was lost, or the party came before the subscriber), a value with another code, name or company is repaired by `rename`, and both numbers are reported. More than zero on a normal night is a fault to look at.

**Who still needs a party.** `ledger/api/party_usage.py` implements `PartyUsageProbe` (S14): posted lines on the party's value, those of its merged rows included. Used by the erase request (S15), by the preview of a merge («۱۲ سند دارد») and by `deactivate_if_unused` (S19).
The same file has an `ErasureHook` of the ledger for the subject `party`. It only reports: the value and the lines stay with `legal_record`, or the value follows the new name of the erased party through `PartyRenamed`.
`labels()` answers nothing for a merged party: documents ask `require_usable` first, so the user sees «این شخص با … یکی شده است» and not a new value for the loser.

**Endpoints**: GET `/parties/{id}/duplicates`, `/{id}/merges`, `/{id}/taxpayer-inquiries`, `/{id}/moadian-profile` (`.read`); GET `/parties/{id}/posting-attributes?role=&company_id=` (`.read` and `ledger.account.read`); POST `/parties/duplicates/dismiss` (`.update`); GET `/parties/merge-preview` (`parties.party.merge`);
POST `/parties/merge` (`parties.party.merge`, **Idempotency-Key required**, versions in the body because there are two records; the one exception to "never in the body", noted in the ADR); GET, PUT `/parties/settings/duplicates` (the threshold; `parties.setup.manage`; the first value with `If-None-Match: *`, later ones with `If-Match`, as every setting since Phase 1), because the settings page of Phase 1 shows only `core.*`. Static paths are registered before `/parties/{id}`, here and in S19.

**Events**: `PartyMerged {merge_id, winner_id, loser_id, loser_code, compressed_ids[]}`; subscribers `ledger.party_dimension` and `catalog.party_merge`.

**Threshold tuning.** The exit criterion wants a real sample (Q-G2) that is not here yet. S17 builds: a labelled set of 400 **invented** name pairs (`testdata/parties/duplicates-sample.json`, marked sample: titles, company forms, family names, typing errors, Arabic letters, two different people with the same name, branches of one company) and `tools/dev/duplicate_tuning.py`,
which prints precision and recall for 80 to 100 **and the share of new persons who raise an alarm** in a generated business of 2,000, 10,000 and 50,000 people, and never writes a name of a real file into its output. The limit for the default is 5 % at 10,000 people. The number and its evidence go into the ADR; with the owner's file the tool runs once more (S23 or later) and only the default changes.

**Proves**: INV-PTY-14 to 17, 19, 20, 21, 24, 25; party half of INV-MD-09.

| Test | Shows |
|---|---|
| `property/parties/test_merge_machine.py` | random merges against a model: no chain, `holds_never_lost`, no child left on a loser, one record per merge |
| `integration/parties/test_merge_race.py` | A into B while B into A; merge while a clerk edits the loser; merge while a voucher for the loser is posted |
| `integration/parties/test_ledger_link.py` | created, renamed, merged over the real relay; the four gaps; `test_receivable_account_by_customer_group`, `test_item_posting_group_selects_inventory_account`, `test_line_attributes_override_request_attributes` (one invoice with goods and a service, each line by its own rule); party without any group posts; the nightly check makes a missing value |
| `integration/parties/test_erasure.py` | winner, former loser and a party with an inquiry are erased everywhere, the name in the ledger too; with a voucher all of it stays |
| `integration/parties/test_duplicate_settings.py` | first value, second value, two first values at the same moment (one 412) |
| `integration/ledger/test_party_dimension_batch.py` | 500 new parties in one voucher: at most 3 queries for labels |
| `unit/parties/test_duplicate_score.py` (`test_dedup_key_matches_sql_vectors`, `test_score_weights`, `test_threshold_bounds`), `unit/parties/test_duplicate_sample.py` | the score table; precision ≥ 0.95 and recall ≥ 0.85 on the invented set at the default |

**Edge cases**: twins with the same address and family name; "شرکت الف (سهامی خاص)" and "الف"; same mobile for a shop and its owner (below the threshold: saved without a question, shown in «افراد مشابه»); two parties with different national ids can never be merged (blocker in the preview, and why); loser with an id the winner lacks (adopted and shown); both have a primary address; the agent of the winner is the loser;
holds on both; loser already the winner of an older merge (path compressed); merge of a party with an open approval request; approval expired; a second request with the same key; merge from two companies (`company_scope`); trial company with a live one (`rehearsal_scope`); an event that arrives twice; `merged` before `created` was handled (order of the subscriber keeps it from happening; the retry covers it);
a name of 300 characters in the voucher list (the ledger value has no limit **[verified]**, the page cuts it).

**Performance**: duplicate check at creation below 80 ms at 200,000 parties (53 to 64 ms **[measured]**); merge with 100 children below 300 ms.

**Acceptance**: `uv run --project backend pytest backend/tests -q -k "duplicate or merge or party_dimension or ledger_link or erasure or posting_attributes or tax_identity or rehearsal"`; all `ledger` tests; mutation `masterdata`; ADR «شخص تکراری، ادغام و پیوند با دفتر کل».

**Seams**: other modules add their own subscriber to `parties.party.merged` (Phases 3 to 5) and must be idempotent by `merge_id`. The weekly scan for duplicates and its queue are v2.

### S18 Prices, recipes and codes at the till (parallel with S17)

**Scope**: price lists with history, quantity breaks, derived lists, assignments, resolving, group price change; recipes and kits with versions; scale patterns; the complete code lookup; data for labels; quick creation of an item with its price.

**Owns**: `catalog/_spec/{prices,boms,till}.py`, `catalog/{api,domain,infra,http,jobs}/{prices,price_adjust,boms,scale,lookup,labels,quick}*.py`, `catalog/api/backdate.py`, `catalog/api/search.py` (only the added methods), `catalog/api/errors/{prices,boms,till}.yaml`, `contracts/events/catalog.py`, `backend/tests/*/catalog/test_{price,bom,scale,lookup,label,quick}*.py`, `backend/tests/perf/catalog/bench_prices.py`. No SQL edits (a finding goes to S17).

**Publishes**

```python
class PriceListService:
    async def create_list(self, uow, cmd: PriceListIn) -> PriceListOut: ...;  async def update_list(self, uow, list_id, patch, row_version) -> PriceListOut: ...
    async def set_prices(self, uow, list_id: UUID, entries: list[PriceEntryIn]) -> SetPricesOut: ...       # ≤ 1,000; PriceEntryIn{item_id, variant_id, uom_id, min_qty, price, valid_from, close_previous}
    async def close_entry(self, uow, entry_id, valid_to: date, row_version) -> PriceEntryOut: ...;  async def delete_entry(self, uow, entry_id, row_version) -> None: ...   # future rows only
    async def preview_adjust(self, uow, list_id, rule: BulkAdjustRule, effective_from: date) -> AdjustPreview: ...   # {rows, unchanged, samples ≤ 50, warnings, token}
    async def adjust(self, uow, list_id, rule, effective_from, token: str) -> AdjustOut: ...                # ≤ 5,000 rows here; more goes to the job
    async def assign(self, uow, a: AssignmentIn) -> AssignmentOut: ...;  async def unassign(self, uow, assignment_id, row_version) -> None: ...
class PriceQuery:
    async def resolve(self, uow, list_id, variant_id, uom_id, qty, on: date) -> ResolvedPrice | None: ...
    async def resolve_many(self, uow, list_id, keys: Sequence[PriceKey], on: date) -> dict[PriceKey, ResolvedPrice]: ...   # new; lists and documents need it (LATERAL over the keys)
    async def applicable_lists(self, uow, *, kind, company_id, branch_id, party_id, channel, on) -> list[UUID]: ...
class BomService: ...                                             # create_draft, replace_lines, activate(bom_id, row_version, *, backdate: BackdateGrant | None = None), archive, copy_to_new_version, delete_draft (doc 04 §5-5)
async def authorize_backdate(uow: UnitOfWork) -> BackdateGrant: ...    # catalog/api/backdate.py (1.15): critical_actor + catalog.price.backdate -> {actor_id, granted_at, request_id}
class CatalogQuery:  # added
    async def lookup_code(self, uow, code: str, *, supplier_id: UUID | None = None) -> list[BarcodeHit]: ...
    async def bom_for(self, uow, variant_id, kind, on: date) -> BomOut | None: ...
class LabelQuery:
    async def lines(self, uow, req: LabelRequest) -> list[LabelOut]: ...   # name, suffix, code, symbology, price and unit when a list is given; Σ copies ≤ 5,000
class QuickItemService:
    async def create(self, uow, cmd: QuickItemIn) -> ItemOut: ...          # QuickItemIn{id, code, name, base_uom_id, uoms[], sale_price, purchase_price, barcode, category_id, brand_id, item_type, company_id}: one transaction
```

**Rules that the services add to the SQL**
- "Today" is the day of the business time zone (`catalog.tenant_today`), also at 23:59 Tehran on a server in UTC. A price from today while yesterday's row is open closes that row at yesterday. A price for the past is refused. History is written only with a `BackdateGrant` (1.15): prices through `ItemImportService.upsert_prices` (S19), a recipe through `BomService.activate(backdate=...)`. Both set `hk.catalog_allow_backdate` for that one transaction, neither has a route in this phase, and without the grant the service refuses before the database does.
- The price of a purchase list needs `catalog.price.purchase.read`; without it the list is not visible at all and `resolve` answers 403.
- `set_prices` locks the header of the list first, then writes in the order of the item id: two people who change the same list wait, they do not deadlock.
- `adjust`: kinds `percent`, `from_list` (with an explicit `fx_rate` and its source when the currencies differ), `set`; filters category (with children), brand, item type, list of items. `token` is the hash of the rule, the date and the ordered pairs (id, `row_version`) of all open and future rows of the list, and of the source list for `from_list`. The largest `row_version` alone would miss most changes, because every row counts for itself. A price that was changed, added or deleted after the preview → 409 `core.concurrency.stale`, not a silent second change.
  The audit row and `PriceListChanged` carry `rule_kind`, `source_list_id`, `fx_rate` and `fx_source`, so the rate of a conversion can be found later (doc 04 §5-6-12).
  Above 5,000 rows the job `catalog.price.adjust` (queue `heavy`, `runs_as="requester"`, 1.7) does the same in **one** transaction with one event `{full: true}`. 200,000 rows were written in 6 s without guards **[measured]**, so the limit of the statement is 5 minutes. A price below zero, or that rounds to zero, stops the preview with the rows.
- Default lists: at most one active default per kind and company, or per kind for all companies **[verified]**. `QuickItemService` writes into the default sale and purchase list. Without one: 409 `catalog.price_list.default_missing` with the link to create it (S19 creates both at provisioning).
- Recipes: a new version from tomorrow leaves today's sale with the old one. Activation asks `catalog.bom.activate`. The lock of S14 makes the cycle check safe.

**Lookup** (`lookup_code`, doc 04 §5-6-6), first step with a result wins: 1 exact barcode; 2 UPC-A with and without the leading zero; 3 scale pattern (weight, price, quantity); 4 SKU code; 5 PLU; 6 code of the given supplier; 7 old code. More than one result only in 6 and 7. A scanned 13-digit code whose check digit is wrong is not found, and the answer says so (`reason = "bad_check_digit"`), because the shop should scan again and not search.

**Endpoints**

| Method and path | Permission | Idempotency | Lock |
|---|---|---|---|
| GET, POST `/catalog/price-lists`; GET, PATCH `/price-lists/{id}` | `catalog.price.read` (+ `.purchase.read`), `.manage` | — | `If-Match` |
| GET `/catalog/price-lists/{id}/entries?on=&q=&category_id=&item_id=`; POST the same path | read as above; `.manage` | POST **required** | — |
| POST `/catalog/price-list-entries/{id}/close`; DELETE `/price-list-entries/{id}` | `.manage` | — | `If-Match` |
| POST `/catalog/price-lists/{id}/bulk-adjust/preview`; POST `/{id}/bulk-adjust` (200, or 202 with a job) | `.manage` | the second **required** | token |
| GET `/catalog/prices/resolve`; POST `/catalog/prices/resolve-many` (READ, ≤ 500 keys) | `.read` | — | — |
| GET, POST `/catalog/price-list-assignments`; PATCH, DELETE `/{id}` | `.manage` | — | `If-Match` |
| GET, POST `/catalog/boms`; GET, PATCH, DELETE `/boms/{id}`; PUT `/boms/{id}/lines`; POST `/{id}/archive`, `/{id}/copy`; POST `/{id}/activate` | `catalog.bom.read`, `.manage`, `.activate` | recommended | `If-Match` |
| GET, POST `/catalog/scale-patterns`; PATCH `/{id}`; POST `/scale-patterns/parse` | `catalog.item.read`, `catalog.setup.manage` | — | `If-Match` |
| GET `/catalog/lookup?code=&supplier_id=`; POST `/catalog/labels/lines` (READ) | `catalog.item.read`; a price on the label needs `catalog.price.read` | — | — |
| POST `/catalog/items/quick` | `catalog.item.manage`; with a price also `catalog.price.manage` | recommended | — |

**Events**: `PriceListChanged {price_list_id, effective_from, item_ids ≤ 500 | full, rule_kind?, source_list_id?, fx_rate?, fx_source?}`, `BomActivated`, `BomArchived`, `ScalePatternChanged`.

**Database**: tables `price_list, price_list_item, price_list_assignment, bom, bom_line, scale_barcode_pattern`; functions `resolve_price, parse_scale_barcode, convert_qty, tenant_today, price_list_family_has_history, bom_reaches`.

**Proves**: INV-CAT-10 to 17, 26; `property/catalog/test_price_reference.py::{test_resolve_price_matches_reference_model, test_set_prices_never_overlaps}`, `property/catalog/test_bom_cycle.py::test_bom_cycle_detection_matches_reference`, `integration/catalog/test_{prices,price_adjust,boms,scale,lookup_order,labels,quick_item}.py`.

**Edge cases**
- Prices: carton and piece prices with breaks in both; break at exactly the quantity; variant price beside an item price; derived list of a derived list (depth 3) and a fourth (refused); rounding up to 1,000 rial on kilograms and then grams; decimals in a rial list; base list inactive; two rows from the same day; a future row that is changed or deleted; yesterday's row that is closed at yesterday;
  no price at all (`None`, and the page says «قیمت ندارد», never 0); list valid only for Nowruz; list in dollars with an explicit rate; assignment for a customer and for his group (order for Phase 3 is priority, then the narrower one); a merged customer.
- Adjust: +12 % on a category while somebody edits a row with a low version, adds a row or deletes a future row (409 each time); from a dollar list with a rate (rate and source in audit and event); the person loses the right while the job waits (`forbidden`, nothing changed); 100 % discount; the same adjustment sent twice (same key: one change); −50 % and rounding to zero.
- Removing zeros from the currency: lists stay in their currency; the change is a new list `from_list` with an explicit rate. The plan writes nothing about a legal date.
- Recipes: activation in the past without a grant (refused) and with one (accepted, history of the sale stays); coffee with 18 g and 5 % waste; kit in a kit to depth 5 and 6; an item in its own recipe over two steps; two activations at once; a future version exists (409 `overlap`); a line with a unit that the item does not have; component of a trial company; recipe of a stock item (`production` only); archive the only version.
- Scale: 13 digits with price in toman (`IRT` in the pattern) into a rial list; weight 0; PLU unknown (hit without an item: the page offers to connect it); a manufacturer barcode that starts with 21 while the pattern is active; a pattern on a prefix that existing codes use (409 with the number of codes); two patterns with one prefix.
- Labels: item without barcode (422 with the lines, and the page offers an internal code); 5,001 copies; price of a purchase list on a label (refused).
- Quick: name only; price in toman typed by the user is converted by the page, the API gets rial; the barcode exists already (409 with the item, the page opens it); no category; the same key twice.

**Performance** at 200,000 price rows. In the database: `resolve` below 5 ms (0.7 to 3.7 ms **[measured]**), `resolve_many` for 50 rows below 20 ms (5 ms **[measured]**). Over HTTP: `lookup_code` below 10 ms (doc 04 asks for less at 100,000 rows, 4.1 no. 28), set 1,000 prices below 2 s, adjust 5,000 rows below 5 s and 200,000 in the job below 2 minutes.

**Acceptance**: `uv run --project backend pytest backend/tests -q -k "price or bom or scale or lookup or label or quick or rehearsal"`; `uv run --project backend pytest backend/tests/perf/catalog/bench_prices.py -q`; ADR «فهرست قیمت، تغییر گروهی و فرمول ساخت».

**Seams**: discounts, price per customer in a document and the source of a price belong to `sales` (Phase 3). `LabelQuery.lines` is the data of the print model `catalog.label`, which exists in SQL with two templates **[verified]**; `POST /catalog/labels/print` comes with the print engine (Phase 3). `value_check_position` is stored and ignored in v1.

### S19 Excel, bulk, industry packs, assistant surface (parallel with S20)

**Scope**: Excel and CSV import and export for parties, items and prices; the bulk API; the import services that the migration module will call (Phase 7); the four industry packs as data and their appliers; first setup of a new business; control totals; what the assistant may read; cleaning of a trial company.

**Owns**: `parties/{_spec/data.py,api/{importing,exporting,packs,rehearsal}.py,domain/importing.py,infra/importing.py,http/data.py,jobs/data.py,data/**}`, the same paths in `catalog/`, `parties|catalog/api/errors/data.yaml`, `backend/tests/*/{parties,catalog}/test_{import,export,bulk,packs,provision,assistant,rehearsal_purge}*.py`,
`contracts/events/catalog.py` (`PackApplied`), `testdata/packs/**`, `testdata/import/**`, `backend/tests/perf/{parties,catalog}/bench_import_50k.py`; SQL 25 in this wave (two role rows, otherwise only findings).

**Publishes**

```python
# doc 04 has one MasterdataImportService in catalog. parties cannot be filled from there without breaking the module that owns the rules, so it is two services with one shape:
class PartyImportService:
    async def upsert(self, uow, source: ImportSource, rows: list[PartyImportRow]) -> ImportBatchResult: ...
    # ImportSource{job_id, system, scope, policy}; ImportPolicy{on_existing: "update"|"skip", on_similar: "stop"|"create"|"suggest", invalid_ids: "reject"|"override"}
    async def deactivate_if_unused(self, uow, ids: list[UUID]) -> DeactivationReport: ...
class ItemImportService:
    async def upsert_items(self, uow, source, rows: list[ItemImportRow]) -> ImportBatchResult: ...
    async def upsert_prices(self, uow, source, rows: list[PriceImportRow], *, backdate: BackdateGrant | None) -> ImportBatchResult: ...   # the grant comes from the request that started the job (1.15)
    async def deactivate_if_unused(self, uow, ids: list[UUID]) -> DeactivationReport: ...
    # ImportBatchResult{inserted, updated, unchanged, linked, errors[], suggestions[], ids: legacy_code -> id}; at most 500 rows (1.7), one savepoint per row
class PartiesPackApplier: module = section = "parties"           # the Protocol PackApplier of doc 05 §5-3 without a change, so Phase 3's installer calls the same objects
class CatalogPackApplier: module = section = "catalog"
    async def plan(self, uow, ctx: PackContext, section: dict, existing: list[ArtifactRef]) -> list[PlannedChange]: ...
    async def apply(self, uow, ctx: PackContext, changes: list[PlannedChange]) -> list[ArtifactRef]: ...   # only `create` is done in this phase; `update` answers "not supported yet"
    async def is_used(...) -> bool: ...;  def content_hash(self, entity_row) -> bytes: ...                 # `remove` raises until Phase 3
    # the Protocol and its DTOs are in kernel/ports.py since S14, because the module `packs` does not exist yet
class IndustryPackService:                                        # catalog/api/packs.py; parties section through parties.api
    async def available(self, uow) -> list[PackInfo]: ...;  async def apply(self, uow, code: str, *, company_id: UUID | None) -> PackReport: ...   # PackInfo{code, title, kind, version, contents, applied}
class RehearsalPurge: ...                                         # per module: delete the rows of a trial company in dependency order, unlink suppliers, relations, assignments, agents (D-M27)
```

**Matching of a row (idempotent)**, the first step that fits wins:
1. old code `(system, scope, code)` → update; 2. our own code (file without `system`) → update; 3. national id, or a barcode for items → update;
4. a sign that is strong but not certain: for parties `DuplicateCheck.find_many` (economic code, sheba, mobile with a similar name, equal name; the rule and the threshold of S17), for items the same name → never an update. `on_similar="stop"` makes it a problem of the row, with the name of the candidate; `"suggest"` puts it into `suggestions` and inserts (migration); `"create"` inserts;
5. insert, with the deterministic id of 1.7. A second run of the same file gives `unchanged` for every row.

- Rows of one file are also compared with each other: the same national id, code or barcode twice is a problem of both rows.
- The bulk API stores `source_system = 'api'` and the id of its key in `source_scope`, because the system name may only have small letters, digits and `_` **[verified]**. A file stores no old code, so nothing foreign appears on the page of a customer.
- `invalid_ids="override"` is only for the migration (`source.job_id` of a migration job): a national id with a wrong check digit is saved with the reason «ورود اطلاعات <job id>», which the person who started it has allowed with `parties.party.override_id`. A file and the bulk API always use `reject`.

**Excel import**
- Upload with `POST /core/attachments` as in Phase 1, then one of the three routes below with `ImportRequest{attachment_id, mode: "check"|"apply", on_existing: "update"|"skip", on_similar: "stop"|"create", amount_unit, company_id, default_role, create_missing}` → 202 with the job. Jobs `parties.party.import`, `catalog.item.import`, `catalog.price.import` (`CheckedBatchJob`, `runs_as="requester"`, queue `heavy`, `dedupe_key = attachment id + mode`).
- `check` writes nothing and says: new, changed (with up to 50 examples «قیمت: ۱۲۰٬۰۰۰ ← ۱۳۵٬۰۰۰»), unchanged, similar, how many natural and legal persons, and the first 200 problems with row, column and a text that says what to do. `apply` runs the same check again and stops when the answer is different in kind (a new error), because the data may have changed since.
- **All** wrong rows are written to a workbook: the columns of the file and one more, «مشکل». It is kept like a report export of S12 (place, life time, download route), and only the person who started the job may download it.
- When the job ends, in whatever way, that person gets the notification `core.import_finished` (S14) with the link to `/data/import?job=<id>`.
- Titles are Persian (English accepted):
  - parties «نام، نوع شخص، کد، نقش، موبایل، تلفن، کد ملی، شماره اقتصادی، گروه، استان، شهر، نشانی، کد پستی، شبا، سقف اعتبار». «نوع شخص» is «حقیقی» or «حقوقی». Empty: an id of 11 digits means legal, everything else natural, and the check shows both numbers. Without the column every company with an 11-digit id would be refused as a wrong national code **[verified]**;
  - items «نام، کد، دسته، واحد، بارکد، قیمت فروش، قیمت خرید، واحد دوم، تعداد در واحد دوم، بارکد واحد دوم، قیمت فروش واحد دوم، برند، نوع، سایز، رنگ، سریال‌دار، تاریخ انقضا دارد، شناسه کالا»: the carton of the electrical shop and its barcode come with the first file;
  - prices «کد یا بارکد، واحد، از تعداد، قیمت، از تاریخ» for one list, in the currency of that list.
  Dates may be Jalali. Unknown column = error, as in S10. The amount unit is always asked.
- An unknown category, brand, group, size or colour is not made silently: the check lists them and `create_missing: true` makes them, which needs `catalog.setup.manage` or `parties.setup.manage`. A purchaser has neither **[verified]**: his check lists the missing names and says that the manager has to make them. A unit is never made from a file.
- Items with sizes and colours: rows with the same code or name and a size or colour become one item with axes; the text names the row that does not fit.
- Template: xlsx with the titles, one example row that the reader ignores by its mark, and a second sheet with the units and groups of this business.

**Excel export**: the filters of the list → job → the download of S12. The columns are the columns of the import, so export, edit, import is a round trip. A column the user may not read is left out completely, never masked with stars (1.8). Audit row for every export with the filter and the count, without data.

**Bulk API**: at most 500 rows, the limit of `kernel/http/bulk.py` and of doc 01 **[verified]** (doc 04 says 1,000), `RateClass.BULK`, one answer per row.

**Industry packs as data**
- Files `catalog/data/packs/{general,cafe,retail_apparel,retail_electrical}.json` and the parties part in `parties/data/packs/`, format `hkpack/1` of doc 05 with only the sections `parties` and `catalog`; content as doc 04 §5-6-11 lists it, without the 18 months of warranty for «لوازم خانگی»: a category has no field for it **[verified]** (4.1 no. 31). Every file says `kind: "sample"`: a person who knows the trade has not approved the lists yet.
- `apply` is **create-only and idempotent**: an existing code is left alone and reported as «از قبل هست»; new rows get `source_pack`, and one event `catalog.pack.applied {pack, version, counts}` is written for each pack that changed something (none for a second run). No upgrade, no removal, no `rules.tenant_pack` or `pack_artifact` rows: the installer of Phase 3 owns those tables **[verified: they exist in SQL 50, empty]** and adopts the rows by `source_pack` and code. Mapping rules and accounts come from the ledger extensions, never from here (D-M26).
- `on_company_created` of `catalog` (runs as the system, 1.7), in this order: `general`, the packs in `industry_packs`, `ensure_default_lists` (one sale and one purchase list in the base currency; shared for the first company, own lists for a company with another currency), and last the lists that a pack derives from them («همکار» of the electrical shop needs the sale list).
  `IndustryPackService.apply` keeps the same order, so a business made before this slice gets the same with the button on the page.
- A feature that is off (1.10) leaves out its part: the scale pattern of the café without `catalog.scale_barcode`, the derived list without `catalog.price_lists.multi`. The report names it; setting up the business goes on.
- The chart of accounts is not touched here: `provision_company` of the ledger applies the account extensions only when a company is **created** **[verified]**. For a trade that is chosen later the page of S22 also calls `POST /ledger/companies/{id}/coa/apply-extension`.
- Fixed order inside a pack and one transaction; codes that the ledger extensions name (`MENU`, `SHOES`, `APPAREL`, `CONTRACTOR`) are checked against the seeds of SQL 20 in `test_pack_codes_match_ledger_conditions`.

**Assistant surface** (no assistant code in this phase, no permission for it): `CatalogQuery.pick_skus|search_skus`, `PartyQuery.pick|search|get`, `PriceQuery.resolve`, `validate` of both. `contract/test_assistant_surface.py` calls every route of both modules as an assistant principal: reads and `validate` answer with masks, every write is 403, and the shapes that doc 10 needs for `catalog.item_search`, `parties.party_search` and `parties.propose_party` are frozen.

**Endpoints**

| Method and path | Permission | Idempotency |
|---|---|---|
| GET `/parties/import-template`; GET `/catalog/items/import-template`; GET `/catalog/price-lists/{id}/import-template` | as the import of that kind | — |
| POST `/parties/import` | `parties.party.create` and `.update`; the column «شبا» also `parties.bank_account.manage` | **required** |
| POST `/catalog/items/import` | `catalog.item.manage`; a column with a price also `catalog.price.manage`; the buying price also `catalog.price.purchase.read` | **required** |
| POST `/catalog/price-lists/{id}/import` | `catalog.price.manage`; a purchase list also `catalog.price.purchase.read` | **required** |
| POST `/parties/export` | `parties.party.read` and `parties.party.export` | **required** |
| POST `/catalog/items/export`; POST `/catalog/price-lists/{id}/export` | `catalog.item.export` with `catalog.item.read` or `catalog.price.read`; a purchase list and the column of the buying price as above | **required** |
| POST `/parties/bulk`; POST `/catalog/items/bulk` | `parties.party.create` and `.update`; `catalog.item.manage` | **required** |
| GET `/catalog/packs`; POST `/catalog/packs/{code}/apply` | `catalog.item.read`; `catalog.setup.manage` **and** `parties.setup.manage` | —; **required** |

No route here has a lock: a file never carries versions, the batch locks the rows it changes, and the check in `apply` shows what became different. `deactivate_if_unused`, `invalid_ids="override"` and `backdate` have no route.

**Who can import what** **[verified: role templates]**

| Role | Parties | Items and prices |
|---|---|---|
| owner, admin | yes | yes |
| purchaser | yes, without «شبا» | yes |
| accountant | yes | no (question 11) |
| sales clerk | yes, without «شبا» | no |
| payroll officer, cashier and all others | no | no |

Importing also needs `core.attachment.upload` and `core.job.read`. Accountant, admin and owner have them, and doc 02 gives them to a role with its first page that needs them: S19 adds them to the `purchaser` and `sales_clerk` template rows in SQL 25 (a data row of a role, not an allowlist row).

**Proves**: INV-PTY-18 (`test_reimport_is_update`), INV-CAT-13 (back-dated insert only for the migration), INV-CAT-23 under import, INV-MD-07; purge half of INV-PTY-25 and INV-CAT-26; `INV-RUL-16` only for the content (the service is Phase 3, as Phase 1 says).

**Edge cases**
- File: 50,000 rows; 50,001; macro file; password; two header rows; merged cells; hidden sheet; numbers as text with Persian digits and `٬`; mobile without the first zero (Excel removed it); a formula; an empty last 1,000 rows; CSV with `;` and BOM; the same barcode in two rows; the same code twice with different names; a category path «نوشیدنی / گرم».
- Run: the worker dies after batch 7 and starts again; the same file uploaded twice (`already_queued`, or `unchanged`); two people import at once; somebody edits a customer between check and apply; tenant becomes `read_only` in the middle (the job waits and goes on); the user loses his role in the middle (the next batch stops with `forbidden`, the written ones stay and the result says how many).
- Kind of person: 11 digits without the column (legal), «حقیقی» with 11 digits (problem), a company without any id (natural, and the numbers of the check show it), «شرکت …» typed as natural.
- Similar rows: same mobile and nearly the same name (stop), same sheba, same name only, two similar rows inside the file.
- Second unit: the unit is the base unit, a number of 0 or 1, the barcode of the carton equals that of the piece.
- Rights: a clerk of company A imports (new parties are shared, credit goes to the role row of A); no `override_id` and a wrong national code (that row is a problem); no purchase price right and a file with purchase prices (column refused before anything is read).
- Migration: Persian code «الف ۱۲» → new code from the series, old code kept; two-level groups; price history of three years with `backdate`; `deactivate_if_unused` on a party with a voucher.
- Packs: applied twice; two packs with the same code `RETAIL`; a unit «عدد» made by hand with the code `EA`; a pack while another one runs; a business with 5,000 own items.
- Export: a name that starts with `=`; 200,000 items (constant memory); a member limited to one company.

**Performance**: import of 50,000 items with barcode and price below 2 minutes (doc 04), no transaction longer than 5 s, another clerk creates an item meanwhile in below 6 s (code series, 1.5); check of 50,000 rows below 40 s; export of 200,000 items below 60 s and below 300 MB of memory.

**Acceptance**: `uv run --project backend pytest backend/tests -q -k "import or export or bulk or pack or provision or assistant or rehearsal"`; `uv run --project backend pytest backend/tests/perf/parties/bench_import_50k.py backend/tests/perf/catalog/bench_import_50k.py -q`; ADR «ورود و خروج اکسل، بسته‌های صنفی و شروع کسب‌وکار»; runbook `docs/runbooks/masterdata-import.md` in Persian.

**If time gets short**, in this order: the bulk API, `deactivate_if_unused`, price history with a grant and `RehearsalPurge` have no user before Phase 3 or 7. They may move to wave 12 as a small backend task or, with a row in 2.1, to Phase 7. Files, packs and the first setup may not.

**Seams**: Phase 7 calls the import services with `ImportSource.system = 'holoo'` and so on, and translates the flags of the old program (customer, supplier, employee) to roles itself; Phase 3's installer calls the two appliers and adds update and remove; the device data set of the point of sale is Phase 4 (2.1).

### S20 Web: shared tools and the pages of parties (parallel with S19)

**Scope**: the web tools that this phase and Phase 3 need (remote picker, bottom sheet, scanner, file and image upload), all pages of parties, the pickers for a party and for an item, the menu.

**Owns**: `frontend/apps/web/src/modules/parties/**`, `frontend/apps/web/src/modules/catalog/{items,prices,boms,setup}/routes.ts` and `modules/data/routes.ts` (empty lists that the router already imports, so that wave 12 never touches the router), `frontend/apps/web/src/{router/index.ts,layouts/ShellLayout.vue,env.d.ts}`, `frontend/apps/web/src/components/{PartyPicker,ItemPicker,ImageUpload,ScanButton,ListFileActions}.vue`,
`frontend/apps/web/src/composables/{scanner,quick-add}.ts`, `frontend/packages/ui/src/components/{HkRemotePicker,HkSheet,HkFileDrop,HkBarcode,HkMatrixGrid}.vue` with tests, `frontend/packages/ui/src/index.ts`, `packages/i18n/src/locales/{fa,en}/{shell,party-pages}.json`, `frontend/e2e/specs/web/parties/**`, `frontend/e2e/fixtures/{parties,scanner}.ts`, `frontend/e2e/lighthouse/main.ts`; the one line in the voucher editor (1.13).

**Shared tools**

| Tool | Contract |
|---|---|
| `HkRemotePicker<T>` | `load(q, signal) => Promise<T[]>`, `create?(text)`, `v-model` = id with a label; 250 ms pause; an older answer never replaces a newer one; keeps the last 20 answers; ARIA combobox; arrow keys, Enter, Esc; states: loading, nothing found («چیزی پیدا نشد» with «ساختن "…"» when allowed), error with retry, no permission. `HkCombobox` knows only a fixed list **[verified]** |
| `HkSheet` | on a phone from the bottom, on a desktop at the side; focus trap; Esc and back button close it after a question when something was typed |
| `useScanner({onScan})` | a keyboard-wedge scanner: at least 4 characters with less than 50 ms between them, ended by Enter or Tab. Works when no field has the focus, and in a field marked `data-scan`; never swallows normal typing; Persian keyboard layout is turned back to digits and Latin letters. With a camera: `BarcodeDetector` when the browser has it, otherwise the button is not there (no library, budget) |
| `HkFileDrop`, `ImageUpload` | raw body with name header (Phase 1 §S07), progress, picture made smaller in the browser to 1,600 px and turned upright, states «در حال ارسال»، «در انتظار بررسی فایل»، «پذیرفته نشد» |
| `HkBarcode` | EAN-13, EAN-8, UPC-A, Code 128 as SVG from our own code (tables of the public standard; tests compare with known patterns); QR comes from the encoder of S13A |
| `HkMatrixGrid` | rows × columns with one value per cell, arrow keys, paste from Excel, totals, at most 500 cells; used for sizes and colours here and for documents in Phase 3 |
| `ItemPicker` | name, code or scan over `/catalog/skus/pick`; shows unit and code, a price when the page gives a list. Here and not in S21, because recipes and prices (S22) and items (S21) need it in the same wave |
| `ListFileActions` | the two buttons «ورود از اکسل» and «خروجی اکسل» in the head of a list. They lead to `/data/import?kind=` and `/data/export?kind=` and appear only when that address exists and the person has the right, so nothing is broken before wave 12 |

**Pages** (menu section «اطلاعات پایه», new, between daily work and accounting: «مشتریان و فروشندگان»، «کالاها»، «قیمت‌ها»، «فرمول ساخت»، «ورود و خروج اکسل»). S20 writes all these names; an entry is shown when its route is registered, so the last four appear with wave 12.

| Page | Content |
|---|---|
| `/parties` list | search field with focus, filters role, group, city, «جلوگیری از فروش», inactive; name, code, mobile, role badges, status; phone: cards with a call button; «افزودن» and scan of a card code; empty state says what to do and offers Excel |
| Quick add (sheet) | **two fields: نام، موبایل**. «ذخیره» and «ذخیره و بعدی». «اطلاعات بیشتر» opens type of person, national id, group, city, address, credit. Target: from the button to a saved customer below 10 seconds of typing |
| Similar person | the answer 409 shows the candidates with mobile and city: «همین است، بازش کن» or «شخص دیگری است، بساز» |
| `/parties/{id}` | header with name, code, status, hold; sections: **«مشخصات و شناسه‌ها»**, contact, addresses, bank accounts, roles and credit, relations, own fields, «افراد مشابه», history (merges with name and code of the other one, old codes; former names for people who may read the audit log, as a link to it). Each section is edited alone and saves alone; `ETag` per part; masked numbers with the word «پوشیده». The address of a merged person opens the page of the winner with the sentence «… با این شخص یکی شده است» |
| «مشخصات و شناسه‌ها» | type of person decides the fields. Natural: first name, last name, father's name, date of birth, birth certificate (number, place, date), national id, passport, nationality, gender. Legal: name, trade name, national id, registration number. Both: economic code, note. Changing the type says which fields must be emptied first |
| Bank account | sheba or card; the name of the bank appears while typing. A bank that no longer exists shows the note of the list («بانک آینده، اکنون بانک ملی») and can still be saved. An account is switched off, never deleted |
| Accounting | for people with `ledger.account.read`: «این شخص در دفتر با چه مشخصه‌ای ثبت می‌شود» (role, group and so on) and the link to the mapping page |
| Wrong national code | warning under the field; who may override gets «با این حال ثبت کن» with a reason |
| Hold | «جلوگیری از فروش» / «جلوگیری از پرداخت» with a reason; release with a note |
| `/parties/{id}/merge` | choose the other person, preview side by side with what moves and what blocks, a sentence that it cannot be undone, the reason, the second factor, or «برای تأیید فرستاده شد» |
| `/settings/parties` | groups, payment terms (lines with percent and days, live sum), code series with the next code, threshold for similar names with an explanation and examples |
| `PartyPicker` | picker with inline quick add; in the voucher editor for the type `party` |

**States of every page**: loading (skeleton after 200 ms), empty, error with retry, no permission, tenant read-only (banner, no buttons), stale (412: «کس دیگری این را عوض کرده»; shows both values for the field, keeps what was typed), offline.

**Proves**: E2E `web/parties/{party-form-persian-digits,party-override-invalid-national-code,duplicate-warning-on-create,merge-two-parties-with-preview,merged-party-opens-winner,party-identity-section,party-list-search,party-hold,party-company-scope,party-quick-add-phone}.spec.ts`, axe on every page, RTL snapshots of behaviour (no picture comparison, ADR 0019); vitest for every tool.

**Edge cases**: typing «علي» with Arabic letters finds «علی»; `۰۹۱۲…`, `+98 912…` and `912…` give the same mobile; double click on save (one customer, `useSubmit`); connection lost at save and the second try (same key, one customer); session ends while a form is open (`useDraft`; **the national id and account numbers are not written to the browser store**);
a scanner fires into the name field (the field keeps it, no jump); 200 % zoom and 360 px; a name of 300 characters; a person without mobile in the list; back button from detail returns to the same row and filter; two tabs with different companies; a user who may read but not add sees no button and gets 403 on the address.

**Performance**: list usable below 1.5 s on the Lighthouse profile of Phase 1; typing in the picker never blocks (no list longer than 50 in the DOM); after 500 loaded rows the table uses `content-visibility` instead of a virtual list (screen readers and page search keep working); lazy chunk of the module ≤ 120 KB, entry JS stays ≤ 200 KB gzip.

**Acceptance**: the web commands; `pnpm -C frontend e2e specs/web/parties` on 360 px and 1366 px; `test_web_texts.py`; Lighthouse for `/parties`.

**Seams**: `PartyPicker`, `ItemPicker`, `HkMatrixGrid`, `useScanner` for Phase 3 and 4. Party balance and documents appear on the detail page as two more sections in Phase 3; until then the page does not show empty boxes.

### S21 Web: items (parallel with S22)

**Scope**: list and pages of items, quick add, sizes and colours, barcodes, units, images, suppliers, labels in the browser.

**Owns**: `frontend/apps/web/src/modules/catalog/items/**`, `frontend/apps/web/src/components/LabelSheet.vue`, `frontend/packages/i18n/src/locales/{fa,en}/item-pages.json`, `frontend/packages/ui/src/index.ts` and `frontend/e2e/lighthouse/main.ts` (1.14), `frontend/e2e/specs/web/catalog-items/**`, `frontend/e2e/fixtures/items.ts`. It fills `modules/catalog/items/routes.ts`, which the router of S20 already imports; `ui` components only as a new file, never a change of one that S22 uses.

**Pages**

| Page | Content |
|---|---|
| `/items` list | search and scan in one field: a scan of a known code opens the item, an unknown one opens quick add with the code filled in; filters category (tree), brand, type, inactive, «بدون بارکد»، «بدون دسته»; picture, name, code, price of the default list (`resolve-many`), unit; phone: cards |
| Quick add (sheet) | **نام، قیمت فروش** and one line «بارکد را بزنید یا اسکن کنید»; unit «عدد», type «کالا» already chosen; «ذخیره و بعدی» puts the focus back in the name. «اطلاعات بیشتر»: buying price, category, brand, unit, second unit («کارتن ۱۲تایی»), code. The page calls `/catalog/items/quick`. When the café pack is applied (`GET /catalog/packs`) it also asks one question, «این را خودتان درست می‌کنید؟» (tea, coffee, sandwich): yes makes an item without stock, the only kind that can have a recipe **[verified]**. A category of the group `MENU` answers it beforehand |
| `/items/{id}` | header with picture, name, code, status, price; sections: main data, sizes and colours, other properties (material, season, voltage: the attributes that are no axis), barcodes, units, suppliers, picture, tax and Moadian («شناسه کالا»، tax category from `/rules/tax-categories`), tracking (serial, expiry, warranty), old codes, own fields, and for people with `ledger.account.read` «این کالا در دفتر با چه مشخصه‌ای ثبت می‌شود». A section that the trade does not use is closed, not hidden (for a café: sizes; for shoes: expiry) |
| Sizes and colours | step 1: which attributes («سایز»، «رنگ») and values, with ready sets of the pack; step 2: the grid (`HkMatrixGrid`), click a cell away when it does not exist, barcode per cell or «بارکد داخلی برای همه»; a clear number «۲۴ کالا ساخته می‌شود»; a simple item that is used: explains that the existing one becomes one of the cells and asks which |
| Barcodes | add by scanning again and again; internal code; same code elsewhere shows where; print |
| Labels | `/items/labels`: choose items and copies, price list, paper (roll 50×30 mm, A4 3×8 and own size); preview; the print dialog of the browser with `@page` sizes; right-to-left text, bars never scaled by CSS (whole pixels per module, quiet zone) |
| After the first use | locked fields are read-only with the reason: «چون با این کالا سند ثبت شده، واحد اصلی عوض نمی‌شود. می‌توانید کالای تازه بسازید.» |

**Proves**: E2E `web/catalog-items/{shoe-item-size-color-matrix,electrical-item-carton-unit,item-quick-add-scan,item-labels-print,item-locked-fields,item-search-persian-arabic,item-images,item-tax-and-properties}.spec.ts`; vitest variant matrix grid, code pattern preview; axe on every page.

**Edge cases**: price typed as `۱۲۰۰۰۰` in toman display is saved as 1,200,000 rial (1.3, S13A rule: never mix); name and code with Persian and Latin digits; scan of a label of the scale (opens the item, shows weight); the scanner sends the code twice; two scans before the first answer; 40 sizes × 12 colours on a phone (grid scrolls, first column stays);
500 cells and one conflict of code (all kept, the conflict marked); picture of 8 MB from a phone, HEIC (refused with a hint); category deleted by somebody else; item inactive while it is open; printing with 0 items; a browser without `BarcodeDetector`; quick add without the right to prices (price field not there); list `RETAIL` missing (link to create it).

**Performance**: with 200,000 items: search result on the screen below 700 ms on the test machine, scan to item below 300 ms, quick add saved below 500 ms; module chunks ≤ 120 KB each (label sheet and matrix are separate chunks).

**Acceptance**: the web commands; `pnpm -C frontend e2e specs/web/catalog-items`; a printed A4 page of labels is read by a scanner application in the review (note in the ADR); Lighthouse for `/items`.

**Seams**: `HkMatrixGrid` and `VariantMatrixIn.only` are the matrix entry for purchase and sales documents (Phase 3). Stock, cost and sales history appear on the detail page in Phase 3.

### S22 Web: prices, recipes, setup, import and export (parallel with S21)

**Scope**: price lists and the price grid, group change, assignments; recipes; units, categories, brands, attributes, posting groups, scale patterns, code series; choice of the trade; Excel import and export for parties and items.

**Owns**: `frontend/apps/web/src/modules/catalog/{prices,boms,setup}/**`, `frontend/apps/web/src/modules/data/**`, `packages/i18n/src/locales/{fa,en}/{price-pages,data-pages}.json`, `frontend/e2e/specs/web/{catalog-prices,catalog-setup,data}/**`, `frontend/e2e/fixtures/{prices,import-files}.ts`; the onboarding step `catalog.starter` in `catalog/_spec/data.py` with its text (1.16; done when `IndustryPackService.available` shows an applied pack). The Excel buttons on the lists of parties and items are `ListFileActions` of S20.

**Pages**

| Page | Content |
|---|---|
| `/prices` | lists as tabs («فروش»، «خرید», others only with the feature); table of items with today's price, edit in the row, Enter goes down, changed rows marked, one save with a date («از امروز» default); quantity breaks in a small panel; «قیمت از فردا» shown beside the present one; history of one item as a time line |
| Group change | steps: which items (category, brand, list) → rule (percent, from another list, fixed) and rounding («به بالا، تا ۱٬۰۰۰ ریال») → date → preview with old and new and the number of rows → save; a long run shows progress and can be left |
| Lists and customers | derived list («همکار: ۷٪ کمتر از خرده»), validity, assignment to group, person, branch, channel, in words of a sentence |
| `/recipes` | «فرمول ساخت»: item, amount made, lines with unit and waste; versions with «از چه روزی»; copy; the lines may name only items that exist; activate tomorrow. An item with stock cannot have a recipe for selling: when it was never used the page offers «موجودی این کالا را نگه ندار» and goes on, when it was used it explains to make a new item |
| `/settings/items` | units, code series, sets of sizes and colours («قالب کفش»), category tree (move with a menu too, not only by drag), brands, sizes and colours with order, posting groups with the note that the code is fixed, scale pattern with a test field («یک برچسب ترازو را اسکن کنید») |
| `/settings/trade` | the four trades as cards with what each brings; «نمونه» label; what exists already stays; result report. Second step: «حساب‌های این صنف هم به کدینگ اضافه شود؟» calls `coa/apply-extension` for the current company. Without the right of the ledger the page says that the accountant has to do it, and gives the link. Both results in one report, what a plan does not include too |
| `/data/import` | kinds: parties, items, prices of one list (from `/prices` the list is chosen already); only the kinds the person may import. Steps: kind → template → file → amount unit («مبلغ‌ها ریال است یا تومان؟», no default) → check with the number of new, changed, equal and wrong rows; wrong rows in a table with the row number and as an Excel file; → write → report. The page can be closed; the notification brings the user back |
| `/data/export` | what, filter, note about personal data, download |

**Proves**: E2E `web/catalog-prices/{price-change-effective-today,price-grid-keyboard,bulk-adjust-preview}`, `web/catalog-setup/{cafe-latte-recipe-activate-tomorrow,scale-pattern-test,industry-pack-apply-cafe}`, `web/data/{import-items-with-errors,import-parties-twice,import-price-list,export-roundtrip}.spec.ts`. The latte is made with the quick add of S21 and gets its recipe without a detour.
The café test starts from a business with the trade «عمومی», adds the café, and posts a voucher on an account of the café extension; axe on every page.

**Edge cases**: unsaved prices and the user leaves (question, draft kept); two people save the same item (409 or closed row, shown per row); price with a decimal in rial; date in Jalali for Esfand 30; a list in dollars asks for the rate and its source; preview older than a change of somebody else; a file of 10 MB on a slow line; the job waits in the queue («در صف»); a result with 200 of 3,000 errors;
category tree with 2,000 nodes; keyboard only; a user without the right to buying prices does not even see the tab; the feature `multi` is off.

**Performance**: price grid for 200 rows typed without delay; tree of 2,000 nodes opens below 300 ms; chunks ≤ 120 KB.

**Acceptance**: the web commands; `pnpm -C frontend e2e specs/web/catalog-prices specs/web/catalog-setup specs/web/data`; the owner's walk-through texts are read once by a person who is not an accountant.

**Seams**: `/data/import` is the shell for later kinds (opening stock, Phase 3) and is not the migration wizard (Phase 7). Pages for custom-field definitions stay in Phase 6; until then only we can add an extra field for a business, through the API.

### S23 Phase gate (alone)

**Scope**: prove the exit criteria on the whole tree, at size, and close what is open. No new feature.

**Owns**: `docs/phase2-exit.md` (evidence table), `backend/tests/perf/{parties,catalog}/bench_*_200k.py`, `tools/dev/seed_masterdata.py`, `frontend/e2e/specs/web/journeys/**`, `backend/tests/integration/test_trade_journeys.py`; any file for a fix, SQL 25 included.

**Work**
1. `seed_masterdata.py`: one business with 200,000 items (300,000 SKUs), 200,000 parties, 400,000 prices, and ten small ones beside it; invented names only.
2. Benches of every performance line of this plan, over HTTP with the real roles and RLS; three runs; numbers into the ADRs. A target that is missed is fixed or changed with a reason; it is never deleted.
3. Four journeys, API and browser: **café** (pack, latte with cups, recipe from tomorrow, scale label), **shoes** (model with 8 sizes × 3 colours, internal codes, labels), **electrical** (cable in rolls and metres, carton, contractor list derived, price break), **general** (import of 2,000 customers and items from Excel, group change, export). Each ends with a voucher on the party of the journey, so the ledger link is proven too.
4. `hk lint invariants --strict`: the owner column of 3.2, not a list of exceptions. Full `run-local.sh`, mutation of `core`, `ledger`, `masterdata`; isolation matrix over all routes; schemathesis; secrets and licence scan.
5. The threshold tool again, with the owner's sample if it is here; otherwise the exit document says «با نمونهٔ ساختگی» and the row stays open until the file arrives (question 1 in 4.3).
6. Texts: one person reads every page of the phase in Persian and one in English; hints of new error codes included.
7. Every link of 1.16 opens a real page (`web/journeys/links.spec.ts` reads them from the server: onboarding, setup tasks, errors, notifications).
8. The coordinator writes into the design documents what this phase decided:
   - doc 01: subscribers without a handler (1.6);
   - doc 04: search and its times, `fa_sort_key`, ids instead of codes, two import services, labels, the limit of 500 rows, `source_system = 'api'`, the sign for similar names (already before wave 10), the times of 4.1 no. 28, warranty of a category;
   - doc 11: every moved row of 2.1 under the phase that receives it, so that no later plan has to find it here;
   - README counts.

**Acceptance**: every row of 3.1 has evidence; `tools/ci/run-local.sh` all groups green; no open finding of a wave review.

### 2.1 Version-1 rows of doc 04 §10 that this phase does not deliver (fully)

| Row | Move to | Reason |
|---|---|---|
| Label printing through `POST /catalog/labels/print` and PDF | Phase 3 | needs the print engine (Phase 1 §2.1). Labels are printed from the browser now; the print model and its data exist |
| Matrix entry in purchase, sales and transfer documents | Phase 3 | the documents do not exist. The grid component and the service with a subset are built and tested here |
| Signed packs, upgrade, uninstall, sections for ledger, stock, sales, POS and reports | Phase 3, module `packs` | roadmap puts the installer there **[verified]**. The four packs already give units, groups, categories and attributes now |
| Sync of `ref.sstid` from the owner panel | Phase 5 (installer reads `reference_snapshots`), Phase 8 (panel) | there is no source yet. The search works on any loaded list and says that the list is empty |
| Data set for devices and the offline customer (`pos_snapshot`) | Phase 4 | its only reader is the POS protocol of doc 06. Ready here: ids from the client, `require_usable` with the winner, `409` with the existing customer, events for `pos.sync_streams` |
| Taxpayer inquiry (running it) | Phase 5 | the store, the history route and `record_taxpayer_inquiry` are here |
| Assistant tools and form prefill | Phase 9 | roadmap; the read surface and `validate` are frozen by a contract test |
| Consignment (roles exist here) | Phase 3 | agreements and settlement are documents of doc 05 §5-18 |
| Deleting a trial company (caller of `RehearsalPurge`) | Phase 7 | the migration module owns trial companies; the hooks and their tests are here |
| Pages for custom-field definitions | Phase 6 | as Phase 1 decided; values can be entered on both forms now. Until then we add a definition for a business through the API when it asks |
| English names of our own catalogues: 144 accounts of the chart templates, 95 posting keys, periods | Phase 6, with the English texts of the notifications | Phase 1 moved them here "with the names of items", but the two have nothing in common: an item is named by the shop, an account by us. All `name_en` of the templates are empty and posting keys have no such column **[verified]**. They are first read in an English report, and an accountant has to check them. Nothing of this phase needs them |
| Nightly report of items whose sstid is not in the list (doc 04 §9) | Phase 5 | the list is empty, so today it would name every item. The warning at the save is here |
| Price history and recipes with a past date (caller) | Phase 7 | the services and the grant are here (S18, S19) and tested; the migration calls them |
| Flags of the old program → roles | Phase 7 | belongs to the mapping of each source program |

The coordinator copies the rows into `docs/design/11-roadmap.md` under the phase in the second column (S23).

By design not in version 1: name inquiry for sheba and card (`verify`), weekly duplicate scan, `value_check_position`, formula prices (all v2); merging used items, multi-level production recipes, other packs, rule for the trade tracking code (later).

## 3. Traceability

### 3.1 Phase 2 exit criteria and shared definition of done

| Criterion (roadmap) | Slice | Evidence |
|---|---|---|
| INV-PTY-* proven | S15, S17 (18 in S19) | rows of 3.2, `hk lint invariants --strict` (S23) |
| INV-CAT-* proven | S16, S18 | rows of 3.2 |
| INV-MD-*, INV-REF-* proven | S14, S15, S16, S19 | rows of 3.2 |
| Three implementations equal on `iran_id_vectors_v1.json` | S14 | SQL T01, `unit/kernel/test_iran_validators.py`, `iran-id.spec.ts`, differential test |
| Three implementations equal on `fa_text_norm_v1.json` | Phase 1 S01, checked again in S14 | SQL T02, `property/kernel/test_text_vectors`, vitest |
| Threshold for duplicates tuned and recorded on a real sample (Q-G2); at most 5 % false alarms for new persons at 10,000 people | S17 tool and invented sample, S23 real one | ADR of S17, `docs/phase2-exit.md`; open until the owner's file is here |
| run_all.sh green and guard mutation for the SQL of the phase | S14, then each SQL owner | `sql`, `sql-mutation` with `masterdata` |
| Every INV has a DB test and an application test | all | marker lint |
| No cross-tenant leak, security lint 0 | all, S23 | `security/*`, `test_isolation_api` with the new routes |
| R-ERR, R-IDEM on every route | all | lint errors, lint routes, contract tests |
| Performance and frontend budgets | S14 to S22, S23 | `perf/*`, size, Lighthouse |
| WCAG 2.2 AA, RTL, Jalali, Persian E2E | S20 to S22 | e2e specs, axe |
| No legal number in code | all | INV-CMP-03 scan; lists only from `ref` |
| CI fast enough to be used | S14, every wave gate | minutes of each job in ADR 0008, below 45 on GitHub |

### 3.2 Invariants of doc 04 §7

The SQL suite of `25_masterdata_test.sql` (labels T01 to T25) covers every row in the database already **[verified: green]**. The table names the slice and the application test. Paths are below `backend/tests/`.

| Id | Subject | Slice | Test |
|---|---|---|---|
| INV-REF-01 | validators equal in three languages, NULL is false | S14 | unit/kernel/test_iran_validators; integration/kernel/test_validators_differential; vitest |
| INV-REF-02 | `ref` read-only and consistent | S14 | integration/ref/test_reference |
| INV-MD-01 | tenant isolation, functions included | S15, S16 | security/test_isolation_api; integration/{parties,catalog}/test_isolation |
| INV-MD-02 | composite foreign keys | S14 | security/test_fk_lint |
| INV-MD-03 | views are `security_invoker` | S14 | security/test_views |
| INV-MD-04 | `hk_readonly` reads only | S14 | security/test_roles |
| INV-MD-05 | normal names, unique ASCII codes, generated search columns | S15, S16 | integration/{parties,catalog}/test_text |
| INV-MD-06 | `row_version` and 412 | S15, S16 | integration/{parties,catalog}/test_if_match |
| INV-MD-07 | registrations in core | S19 | security/test_export_registry; integration/test_permission_catalog; integration/catalog/test_registrations |
| INV-MD-08 | every CHECK is exercised by name | S14 | SQL T23, mutation; integration/{parties,catalog}/test_error_map |
| INV-MD-09 | no posting without a mapping | S16, S17 | integration/catalog/test_posting_attributes; integration/parties/test_ledger_link |
| INV-PTY-01, 02 | id form per type; valid and override | S15 | integration/parties/test_identity (`test_override_requires_permission`) |
| INV-PTY-03 | national id unique | S15 | integration/parties/test_identity (race) |
| INV-PTY-04, 05 | economic code; fields per type | S15 | unit/parties/test_party_normalize; integration/parties/test_identity |
| INV-PTY-06, 07 | group of the same role; one role row per company, effective settings | S15 | integration/parties/test_roles |
| INV-PTY-08 | credit rules | S15 | integration/parties/test_credit |
| INV-PTY-09 | payment term is 100 % | S15 | property/parties/test_payment_term (`split_sums_to_total`) |
| INV-PTY-10, 11 | contacts; addresses | S15 | integration/parties/test_contact_points |
| INV-PTY-12 | bank accounts | S15 | integration/parties/test_bank_accounts |
| INV-PTY-13 | holds | S15 | integration/parties/test_holds |
| INV-PTY-14, 15 | merged only by a merge; no chains | S17 | property/parties/test_merge_machine |
| INV-PTY-16, 17 | conditions and moves; one record | S17 | integration/parties/test_merge |
| INV-PTY-18 | old code unique and fixed | S19 | integration/parties/test_import (`test_reimport_is_update`) |
| INV-PTY-19 | inquiry only added | S17 | integration/parties/test_tax_identity |
| INV-PTY-20 | order of a dismissal | S17 | integration/parties/test_duplicates |
| INV-PTY-21 | candidates without a full scan | S17 | integration/parties/test_duplicates (`EXPLAIN`); perf/parties/bench_duplicates_200k |
| INV-PTY-22 | group code and role fixed | S15 | integration/parties/test_setup |
| INV-PTY-23 | next code | S15 | integration/parties/test_code_series (`test_parallel_code_allocation_unique`) |
| INV-PTY-24 | posting attributes | S17 | integration/parties/test_posting_attributes |
| INV-PTY-25 | border of a trial company | S17 (purge S19) | integration/parties/test_rehearsal |
| INV-PTY-26 | consignment roles | S15 | integration/parties/test_roles |
| INV-CAT-01 | base unit and conversion | S16 | property/catalog/test_convert (`roundtrip`) |
| INV-CAT-02, 03, 04 | default variant; axes of variants; axes without a gap | S16 | integration/catalog/test_variants; unit/catalog/test_variant_codes |
| INV-CAT-05 | serial, batch, expiry | S16 | integration/catalog/test_items |
| INV-CAT-06, 27 | usage lock; one `locked` event | S16 | integration/catalog/test_usage_lock (race) |
| INV-CAT-07 | category tree | S16 (lock S14) | property/catalog/test_category_tree; integration/catalog/test_category_race |
| INV-CAT-08, 09 | barcodes; internal codes | S16 | integration/catalog/test_barcodes (`test_parallel_internal_barcodes_unique`) |
| INV-CAT-10 | scale pattern | S18 | integration/catalog/test_scale; property/catalog/test_scale_parse |
| INV-CAT-11, 12, 13 | no overlap; precision; history fixed | S18 (back-date S19) | property/catalog/test_price_reference; integration/catalog/test_prices |
| INV-CAT-14, 15 | derived lists; resolve | S18 | property/catalog/test_price_reference |
| INV-CAT-16 | assignments | S18 | integration/catalog/test_price_assignments |
| INV-CAT-17 | life of a recipe | S18 | integration/catalog/test_boms; property/catalog/test_bom_cycle |
| INV-CAT-18 | types of attribute values | S16 | integration/catalog/test_attributes |
| INV-CAT-19 | sstid and Moadian unit | S16 | integration/catalog/test_tax_profile |
| INV-CAT-20, 23 | SKU code unique; next code | S16 | integration/catalog/test_code_series |
| INV-CAT-21, 22 | posting group fixed; effective group | S16 | integration/catalog/test_posting_attributes |
| INV-CAT-24 | supplier code | S16 | integration/catalog/test_suppliers |
| INV-CAT-25 | basis of the warranty | S16 | integration/catalog/test_items |
| INV-CAT-26 | border of a trial company | S18 (purge S19) | integration/catalog/test_rehearsal |
| INV-CAT-28, 29 | trade tracking code; consignment policy | S16 | integration/catalog/test_items |

### 3.3 Version-1 rows of doc 04 §10

| Row | Slice |
|---|---|
| Party, roles, groups, payment terms, credit | S15; web S20 |
| Ids with check digit, override, three validators | S14, S15 |
| Contacts, addresses with divisions, Moadian branch code | S15; lists S14 (empty until the official list) |
| Bank accounts, bank from sheba | S15; web S20 |
| Taxpayer inquiry (store) | S17; run in Phase 5 |
| Relations, holds, old code, code series | S15 |
| Similar persons, dismissal, merge with preview | S17; web S20 |
| Link to the ledger | S17 |
| Units, category, brand, posting group, attribute, set | S16; web S22 |
| Item, SKU, 3 axes, matrix, simple → variants | S16; web S21 |
| Matrix entry in documents | component S20, S21; documents Phase 3 |
| Barcodes, internal 04, label printing | S16, S18; browser print S21; engine Phase 3 |
| Scale pattern and PLU | S18; web S22 |
| Serial, batch, expiry, warranty flags | S16; web S21 |
| sstid, Moadian unit, tax category; trade tracking code | S16; web S21 |
| Sync of `ref.sstid` | loader S14; source Phases 5 and 8 |
| Picture, supplier code, old code | S16; web S21 |
| Recipe, kit, production; past date for the migration | S18; web S22 |
| Price list, breaks, derived, assignment, resolve; group change | S18; web S22 |
| Four industry packs | S19 (parties and catalogue sections); installer Phase 3 |
| Custom fields on party and item | S15, S16; web S20, S21 |
| Border of a trial company and its cleaning | S17, S18, S19 |
| Data set for devices, offline customer | Phase 4 (2.1) |
| Assistant surface | S19 (contract); tools Phase 9 |

### 3.4 What Phase 1 left for Phase 2

| Seam or deferral | Slice |
|---|---|
| `ledger.party_dimension` waits for the events of parties | S15 sends, S17 proves |
| `DimensionLabelProvider` in a batch; real names instead of 422 | S14 (port), S17 |
| English names of the catalogues | names of the shop: one name per record (4.1 no. 21). Names of accounts and posting keys: Phase 6 (2.1). The API texts of this phase are in both languages |
| `ref` skeleton, `ref.currency` from Phase 1 stays with the core | S14 |
| INV-RUL-16 industry packs | content S19; service Phase 3 |
| Roles get `core.attachment.upload` and `core.job.read` with their first page | S19 (`purchaser`, `sales_clerk`) |
| The settings page shows only `core.*` | own page for the threshold, S17, S20 |
| Page pattern, `useSubmit`, `QueryState`, route matrix | used by S20 to S22; matrix split in S14 |
| `ledger.import.*` reader inside the ledger, Excel writer of S12 | S14 moves both to the kernel |
| Deliveries of `rules.retro_scan`, `rules.calendar_sync` wait for Phase 5; those of `uplink` and `platform_link.audit_anchor` for Phase 8 | kept: they stay switched on without a handler (1.6) |
| Erasing a person in more than one module (S08 has the hooks, only `user` has one) | S14 (database), S15 (parties), S17 (ledger) |

## 4. Contradictions and gaps

### 4.1 Resolved here (engineering decisions)

| # | Finding | Resolution | Slice |
|---|---|---|---|
| 1 | `in_scope` refuses rows with `company_id NULL` **[verified]**, but doc 04 makes shared parties and items the normal case: a clerk of one company would see nothing | `ScopeColumns.shared`, `permit_record` and the table in 1.1; the hand-made condition of the ledger dimensions uses it too | S14 |
| 2 | Doc 04 §5-11 promises name search below 50 ms with a trigram index. Under RLS that index is never used **[verified]** | two kinds of search, honest targets, the two dead indexes dropped (1.4). If a real tenant is too slow: a table of words with a btree index, by a new ADR | S14 |
| 3 | Sorting by name is wrong for پ چ ژ ک گ in a database with collation `C` **[verified]** | `core.fa_sort_key` and the column `name_sort` | S14 |
| 4 | `party_guard` lists the generated columns by name; a new one breaks every merge **[verified]** | changed together with the column, with a test that compares the list with the catalogue | S14 |
| 5 | Two moves in the category tree at once make a cycle **[verified by experiment]**; recipes have the same hole | advisory locks per business in the triggers | S14 |
| 6 | Deliveries for modules that are not built wait for ever and block the cleaning of events **[verified]** | `enabled` follows the installed handlers; four subscribers collect before their handler exists, each with a reason (1.6) | S14 |
| 7 | One lock per event record: an all-or-nothing import of 50,000 rows does not fit a default server **[measured]** | check all, then write in batches that can be repeated (1.7) | S14, S19 |
| 8 | `label()` one by one and without the company; code taken over before the event; `rename` without the company **[verified]** | the four fixes in S17 | S14, S17 |
| 9 | Doc 04 §5-3 puts `row_version` into request bodies; Phase 1 allows it only in `If-Match` | `If-Match`; the merge is the one exception, because it has two records | S15 to S18 |
| 10 | Doc 04 uses `AmountIn` for every amount; Phase 1 §1.4 uses the currency of the record | 1.3; an explicit unit only in files and scale labels | S15 to S19 |
| 11 | Doc 04 names references by code, the API of Phase 1 by id | ids in the API, codes in files and bulk (1.2) | S15 to S19 |
| 12 | Doc 04 has one `MasterdataImportService` for both modules and puts it in `catalog`; the table of module rules lets `catalog` use `parties`, but not write its tables | `PartyImportService` and `ItemImportService` | S19 |
| 13 | Doc 04 expects packs from `rules.PackQuery`, a signed `.hkpack` and `pack_artifact`; `rules` has no `PackQuery` **[verified]**; doc 05 and the roadmap put the installer in Phase 3 | appliers and data files now, create-only; installer in Phase 3 | S19 |
| 14 | Doc 04 lists label printing in v1; the print engine comes in Phase 3 (Phase 1 §2.1) | print view of the browser now, the same data later in the engine | S18, S21 |
| 15 | R-REF loads `ref` from a signed rules package, ADR 0015 refuses such packages until Phase 5 | files inside the signed release, the same loader later (S14) | S14 |
| 16 | The version of a `ref` list stands in nine tables under four names, sheba codes, BINs and countries have none, and three tables have a source **[verified]** | table `ref.dataset`; the old columns stay | S14 |
| 17 | The validators of TypeScript are in `@hk/text` **[verified]**, doc 04 says `packages/validators` | stay in `@hk/text`; the vector file is shared | S14 |
| 18 | `find_duplicate_candidates` needs a saved row, but the check must run before saving | `find_duplicate_matches`, the old function calls it | S17 |
| 19 | The payload of `parties.party.renamed` has no company, and the ledger value has one | `company_id` in the payload; the event is also sent when the company changes | S15, S17 |
| 20 | `ledger.import.*` codes and the reader belong to the ledger, `parties` may not import it | kernel, codes `core.import.*` | S14 |
| 21 | Phase 1 §2.1 moves "names of the catalogues in English, with the names of items" to this phase; SQL 25 has one name per record | one name. A shop writes its own names; a second language for each item doubles every form and every search for a need nobody has asked for. An extra field «نام انگلیسی» covers labels for abroad; until Phase 6 we define it for the business that asks. Titles of errors, permissions and lists of `ref` are in both languages. Our own accounts and posting keys are another matter: 2.1 | S15, S16 |
| 22 | Quick creation writes into the default price list, and doc 04 §5-9 has no code for a business without one **[verified]** | `catalog.price_list.default_missing` (409, with a link); lists come with the provisioning | S18, S19 |
| 23 | `mutation:masterdata` is not a gate in `run_all.sh` and runs with `gate: false` at night **[verified]** | green and a gate | S14 |
| 24 | Doc 04 writes DB tests under `tests/db/masterdata/...`; the repo has `tests/{unit,property,integration}/<module>` | the layout of the repo; names of 3.2 | all |
| 25 | `v_sku.display_name` invites a search that takes 312 ms **[measured]** | search starts at the item (S16); a comment in the view | S16 |
| 26 | Doc 04 lists `core.CustomFieldService.ensure` for fields of a pack; the service has `define` **[verified]** | the applier calls `define` when the key is missing | S19 |
| 27 | `EntitlementGate.is_enabled` in documents, `limit` and `require_module` in code **[verified]** | `require_feature` on top of `limit` | S14 |
| 28 | Doc 04 §9 wants `lookup_code` below 5 ms and `resolve_price` below 3 ms at 100,000 rows; the plan measures at 200,000 and over HTTP | the longer times of S18, with the numbers of the bench in the ADR. In the database alone the values of doc 04 are still measured and written down | S18, S23 |
| 29 | A similar name alone is a possible duplicate in doc 04 (`token_set_ratio`), which alarms at 38 % of new persons with 10,000 people **[measured]** | a name alone counts only when the two have no sign in common that could tell them apart, with `token_sort_ratio`, and in a file only when it is equal (S17); change request before wave 10 | S17 |
| 30 | Doc 04 allows 1,000 rows in the bulk API, doc 01 and `kernel/http/bulk.py` 500 **[verified]** | 500 everywhere, also in the import services | S19 |
| 31 | The electrical pack of doc 04 gives «لوازم خانگی» 18 months of warranty; no column of a category can hold it **[verified]** | left out. The shop types the warranty on the item. If people of the trade ask for it (question 4), it is one column later | S19 |
| 32 | Doc 04 wants `source_system` with the key of the caller; the CHECK of both tables refuses `:` and more than 31 characters **[verified]** | `'api'`, the key in `source_scope` | S19 |
| 33 | A job runs without a user and gets no right **[verified]**; the imports must obey the rights of the person | `runs_as="requester"`, rights read at every batch (1.7) | S14, S18, S19 |
| 34 | Field masks and `require_fields` refuse a grant limited to a company on a shared record **[verified]** | `record_scope` (1.1) | S14 |
| 35 | Merged rows, snapshots of a merge and tax inquiries can never be changed **[verified]**, but a person can ask to be erased | guards that open only the personal columns and only with an approved request | S14, S15, S17 |
| 36 | A Moadian unit code outside the list cannot be saved: foreign keys from four tables **[verified]** | refused, the field stays empty until the official list is loaded | S14, S16 |
| 37 | Every barcode of 13 digits takes a lock of its first two digits **[verified]** | only for the prefixes of scales | S14 |
| 38 | Doc 04 §6 looks a party up with GET and puts the national id or sheba into the address, where proxies and browsers log it | POST with a body and a read transaction; the bank of a number is asked with its first digits only (S14) | S14, S15 |

### 4.2 Process gate

- Doc 01 asks for a security review by two people for every new or changed `SECURITY DEFINER` function. This plan adds and changes **none**: `parties`, `catalog` and `ref` have none **[verified]**, and all new functions are `SECURITY INVOKER`, the ones for erasing a person included. A slice that believes it needs one (faster search is the temptation) stops and asks.
- The two append-only tables that S14 opens for erasure lose `forbid_mutation` and get a guard of their own. The security lint looks only at tables with `forbid_mutation` **[verified]**, so it will not notice a mistake there: the tests of S14 and the mutation run are the protection, and the review of the wave reads the four guards of the erasure (S14, table of the database) line by line.
- No new row in `deploy/ci/*.toml` allowlists. In a `read_only` or `suspended` business the import jobs wait, exports write no audit row and answer 423, and the subscriber `catalog.party_merge` goes on when the business is active again. If the owner wants exports in a read-only business, it is one row for the review that Phase 1 already prepares (ADR 0018 §4).
- `core.role_template_permission` rows for the two export permissions (S14) and for `purchaser` and `sales_clerk` (S19) are normal seed rows with tests; `sync_system_roles` brings them to existing businesses.
- `rapidfuzz` is a new dependency: licence gate, lock files and the offline mirror as for every package.
- The content of the four packs and the labels «نمونه» are removed only after a person of the trade has approved them (question 4).
- The change request for the similar-name rule (4.1 no. 29) is written and accepted before wave 10 starts.

### 4.3 Questions only the product owner can decide

| # | پرسش | پیشنهاد (اگر جواب ندهید همین اجرا می‌شود) |
|---|---|---|
| ۱ | فایل واقعی مشتری‌ها و کالاهای چند فروشگاه را (با اجازهٔ خودشان و بی نام و شمارهٔ واقعی) می‌دهید؟ با آن تنظیم می‌کنیم که «این دو نفر یکی هستند؟» درست پرسیده شود. | با نام‌های ساختگی تنظیم می‌کنیم و عدد ۹۲ از ۱۰۰ می‌ماند. فایل که رسید دوباره می‌سنجیم. این شرطِ تمام شدن مرحله است و تا آن روز باز می‌ماند. |
| ۲ | فهرست رسمی استان‌ها و شهرها، بانک‌ها، و واحدهای سامانهٔ مؤدیان را از کجا بگیریم؟ | بی فهرست رسمی هم کار می‌کند: شهر را دستی می‌نویسند و کنار فهرست‌های ناقص کلمهٔ «نمونه» می‌آید. هیچ فهرستی از خودمان نمی‌سازیم. |
| ۳ | کسی که فقط در یک شرکت کار می‌کند، مشتری‌ها و کالاهای مشترک همهٔ شرکت‌ها را ببیند و مشتری تازه بسازد؟ | بله، می‌بیند و می‌سازد. ولی غیرفعال کردن، سقف اعتبار کلی و بستن فروش به آن مشتری برای همهٔ شرکت‌ها فقط با کسی است که به همهٔ شرکت‌ها دسترسی دارد. |
| ۴ | فهرست آمادهٔ هر صنف (کافه، کفش و پوشاک، کالای برق، عمومی) را چه کسی از همان صنف نگاه می‌کند و تأیید می‌کند؟ | می‌سازیم و رویش می‌نویسیم «نمونه». هر کسب‌وکار هر چیزش را خواست عوض می‌کند. |
| ۵ | کد ملی‌ای که رقم آخرش غلط است ثبت بشود؟ | نه، مگر کسی که اجازه‌اش را دارد دلیل بنویسد. این اجازه را مدیر، مالک و حسابدار دارند. |
| ۶ | یکی کردن دو مشتری تکراری برگشت ندارد. تأیید نفر دوم لازم باشد؟ | نه. فقط مدیر، مالک و حسابدار می‌توانند، با رمز دوم و پس از دیدن پیش‌نمایش. هر کسب‌وکار می‌تواند تأیید نفر دوم را روشن کند. |
| ۷ | صندوق‌دار و فروشنده قیمت خرید را ببینند؟ | نه. فقط مسئول خرید، حسابدار، حسابرس، مدیر و مالک. |
| ۸ | برچسب بارکد فعلاً با چاپ خود مرورگر باشد؟ | بله. روی چاپگر برچسب ۵۰ در ۳۰ میلی‌متر و کاغذ A4. چاپ مستقیم و طراحی برچسب مرحلهٔ بعد می‌آید. اگر اندازهٔ دیگری دارید بگویید. |
| ۹ | نام کالا به انگلیسی هم جا داشته باشد؟ | نه، یک نام. اگر کسب‌وکاری لازم داشت، ما یک خانهٔ «نام انگلیسی» به فرم کالایش اضافه می‌کنیم. از مرحلهٔ ۶ خودش هم می‌تواند. |
| ۱۰ | در فایل اکسل، ردیفی که شبیه مشتری موجود است ساخته شود یا جلوی کار را بگیرد؟ | جلویش را می‌گیرد و نشان می‌دهد. کاربر یک بار می‌گوید «بساز» یا فایل را درست می‌کند. |
| ۱۱ | حسابدار هم بتواند فهرست کالا و قیمت را از اکسل وارد کند؟ | نه. فقط مدیر، مالک و مسئول خرید. حسابدار مشتری‌ها را وارد می‌کند. اگر در کسب‌وکاری حسابدار این کار را می‌کند، مدیر نقش «مسئول خرید» را هم به او می‌دهد. |
| ۱۲ | چه کسی همهٔ فهرست مشتری‌ها را یک‌جا به اکسل ببرد؟ در آن شمارهٔ موبایل همه هست. | فقط مدیر، مالک و حسابدار. فروشنده و صندوق‌دار مشتری‌ها را در برنامه می‌بینند، ولی فهرست کامل را نمی‌برند. هر بار که کسی می‌برد، ثبت می‌شود. |

## 5. Needed from outside, and how the code works without it

| Need | Used for | Until then |
|---|---|---|
| Official list of provinces and cities, with version and date | address form, buyer profile, reports by province | `ref.province` and `ref.city` stay empty **[verified]**; the city is typed as text (`city_name`). Tests and demos load `testdata/ref/divisions-sample.json`, marked sample. When the list comes, `hk ref load` and a page that proposes the matching city for typed names (Phase 5, before Moadian needs it) |
| Official Moadian unit list (RC_UMGS) | unit code of an item | 20 of its units are seeded from research **[verified]**; the list is marked `sample`; a unit without its code stays empty and nothing in this phase needs it. The official list must be loaded before Phase 5 |
| Official list of banks, sheba codes and card BINs | name of the bank from a number | the research list (37 banks, 38 sheba codes, 45 BINs; confidence of the banks high for 32 and medium for 5 **[verified]**), marked `research`. It only shows a name: an unknown sheba or card with a right check digit is always accepted |
| List of sstid (goods and services ids) | search in the item form | the field takes 13 digits by hand, with the warning that the list is not loaded |
| Countries beyond 15 | foreign persons | ISO 3166-1 is a public standard: S14 may load it as `official` only from a named source with a date; until then `sample` |
| Real, anonymised files of parties and items (Holoo, Sepidar, Hesabfa, Excel) with written consent | threshold, import titles, old codes | invented files in `testdata/import/`; the row of 3.1 stays open |
| A person of each trade | content of the packs | label «نمونه» |
| A label printer and a hand scanner in the review | sizes on paper, speed of real scanners | PDF of the browser and a scanner application on a phone; the timing of `useScanner` is a constant in one place |
| ClamAV | pictures of items | a file stays `scan_failed` and is shown only when the business allows files without a scan (Phase 1 §2.1). Items work without a picture |
| Target server | real numbers for 200,000 rows | numbers of the development machine, taken again there |

## 6. Main risks during execution

1. **S14, S16 and S19 are the largest slices.** What may move: from S14 the `ref` part to a second engineer; from S16 suppliers and old codes to S18, never the lock, the barcodes or the matrix; from S19 what only Phase 7 calls. The texts are in the slices.
2. **Shared records and rights.** One forgotten list or mask shows an empty page to limited clerks, stars to an accountant, or a foreign company's customers. The second reader in the route matrix is the guard; it must exist before S15 starts.
3. **Search speed grows with the tenant**, not with the installation. 200,000 items are fine; one million would take about half a second per search. The way out is written in 4.1 no. 2 and needs no change of the API.
4. **The merge is final.** A wrong merge is corrected by hand. So: preview, second factor, reason, approval on demand, and a state-machine test with random merges.
5. **S14 touches finished ledger code** (reader, writer, labels). All Phase 1 tests must be green before S15 and S16 start; the wave gate runs the complete suite.
6. **Long transactions and deadlocks**: the code series and the price list header are locked until commit, and an import works beside clerks. The order of 1.5, batches of 500, the repetition in `run_with_retry` and the measurements of S19 keep other users working.
7. **Samples that look official.** The mark `sample` is part of the data and of the page, and `GET /ref/datasets` lists the kind of every list. The gate checks that no page shows a sample list without the word «نمونه».
8. **Two writers of one generated file** in every wave: generate again, never merge. The coordinator does it once at the end of the wave.
9. **The outbox** receives many more events than in Phase 1. The bench of S19 also measures the relay: 50,000 events delivered within 10 minutes, without slowing down a posting.
10. **Pages for people who are not accountants.** A page that needs an explanation is wrong. S23 has one reader who has never seen the application.
11. **Alarms that nobody reads.** Similar names are normal in Iran. If the alarm comes at every third customer, people confirm without looking and real duplicates pass. The share of alarms has a limit in the exit criteria (3.1).
12. **CI that takes too long** is started less often. The split in S14 and the minutes at every wave gate are the answer.
13. **Unknown survivors of the mutation run of SQL 25.** The number is not known before S14 runs it on the first day. A high number delays the wave, not the quality.
14. **Waiting for S13 part B.** This phase starts only after the gate of Phase 1. If that takes longer, nothing of this phase can be pulled forward except reading.
