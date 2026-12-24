# Logic map

How one request becomes a ranked answer.
The map describes the code as it is today, step by step.
Each step says what it decides, where the flow branches, and which module does it.

Read `CONTEXT.md` first for the terms.
Known gaps and open work are in `docs/PLAN.md`.

Rule: if you change a step or a branch, update this file in the same commit.
`tests/test_logic_map.py` checks that every `Module:` line points to a real module.
The Russian mirror is `docs/logic-map.ru.md`; this file is the source of truth.

## The flow at a glance

```
query text
  │
  ├─ 1  LLM route ............ is there an LLM at all?
  ├─ 2  parse ................ text → constraints (intent, search phrase, product type, budget...)
  ├─ 2a clarify .............. ambiguous request → a question instead of a ranking
  ├─ 3  city ................. override > query > stored preference > Алматы
  ├─ 4  clean constraints .... capabilities read the query (audience, size, fit, dims, exclude, original_only); implied features out
  ├─ 5  sources .............. Kaspi / Ozon (needs a browser) / OLX / WB (the user's Chrome; only when chosen or added by cross_market)
  ├─ 6  category profile ..... books, capabilities, who owns each; capabilities switched on;
  │                            a capability may ask (runs before step 5: no browser for a question)
  ├─ 7  extra searches ....... from capabilities (composition: substances)
  ├─ 8  collect .............. three marketplaces in parallel
  ├─ 9  normalize ............ raw card → Candidate
  ├─ 10 official stores ...... brand sites as extra candidates
  ├─ 11 history .............. price history, review velocity
  ├─ 12 relevance filter ..... drop accessories and off-category items
  ├─ 13 dedupe ............... same product → keep the cheaper
  ├─ 14 used filter .......... OLX ads: capability listing checks + strict relevance
  ├─ 15 benchmark ............ capability enrich: Kimovil for phones
  ├─ 16 ingredients .......... capability enrich: composition; may stop the run
  ├─ 17 rank ................. hard filters → axes → score → pros/cons
  ├─ 18 roles ................ best, best value, budget, premium
  ├─ 19 review pass .......... reviews may change the best pick
  ├─ 20 persist .............. snapshots for future price history
  └─ 21 used market .......... OLX section next to the ranking
  │
RecommendResult
```

Kaspi and Ozon feed the ranking.
OLX never enters the ranking; it only feeds the used-market section.

## Capabilities

The core flow is the same for every category. What differs are capabilities (CONTEXT.md):
optional hooks the core calls at fixed points, in registry order (audience, size, fit, dims, exclude, original_only, used_only, used_market, official_stores, cross_market, benchmark, composition, style).
A hook a capability does not implement is not called. Before anything is switched on, `prime` lets a capability read what its synchronous hooks need (style: the user's profile, `flow.prime`).
`ranking/` never imports capabilities: the flow hands `rank()` plain weights, predicates and functions (`RankHooks`).

| Capability | Level | Switched on by | Hooks it uses (steps) |
|---|---|---|---|
| audience | request | `constraints.gender`: the parser, or a regex over the query text (step 4) | `query` (4), `reject_listing` on the main pool, OLX ads and official-store offers (10, 14, 17) |
| size | request | `constraints.size`: the parser, or a regex over the query text for apparel (step 4) | `query` (4: the size leaves the search phrase and apparel features), `notes` (17: "size unverified") |
| fit | request | `constraints.fit_target`: the parser, or "для/на/под/к <device>" in the query text (step 4) | `query` (4: the device joins the search phrase and leaves the product type), `notes` (17: "подходит к <device>"); the model penalty (17) looks for the whole device model |
| dims | request | `constraints.dims` (tyre or mattress size: the parser, or a regex over the query for tyres and mattresses), or tyres or a mattress named without a size (step 4) | `query` (4: normalized size into the search phrase, out of the features), `clarify` (6: tyres or a mattress without a size; the answer joins the query, which is read again), `reject_listing` (10, 14, 17: another size of the same kind in the title), `reject_content` (17: the size specs say another size), `notes` (17: "размер не проверен") |
| exclude | request | `constraints.exclude_substances`: the parser, or "без X", "безX…", "бесX…", "X-free", "free of X" in the query for a known substance (сульфаты, парабены, сахар, лактоза) (step 4) | `query` (4: canonical names; the phrases leave the required features, the substances composition reads and the relevance phrase, but stay in the search), `reject_content` (17: the composition text names the substance outside a negation), `notes` (17: "состав не проверен на X" without a composition text; "без X по названию" when the title says so) |
| original_only | request | `constraints.original_only`: the parser, or "оригинал" / "только оригинал" in the query text, not "оригинальный" (step 4) | `query` (4: the word leaves the search phrase, the product type and the required features), `drops_barred` (19: after the review pass the core hides the candidates barred from roles, counts them as rejected and lists them in every report) |
| used_only | request | `constraints.condition == "used"`: the parser or a condition word in the required features ("б/у", "бу", "used") (step 4) | `sources` (5: adds OLX to the marketplaces, before they are opened, unless it is there); the report shows the used section first, in the CLI, the desktop app, markdown and MCP (21) |
| used_market | category | on unless the profile says off: no entry means on (`set_by: fallback`); learning or the user's switch turns it off | `sources` (5: takes OLX out of the marketplaces when off; a used query keeps it). Collecting, filtering and both used sections stay in the core |
| official_stores | category | on unless the profile says off (no entry means on, `set_by: fallback`) | `candidates` (10: `official_candidates` with the shared `reject_listing`, so every request rejection reaches the store offers) |
| cross_market | category | Jev (`jev_question`: clothing, footwear or a fashion accessory) or the user's switch; for any category the query's words "где дешевле", "сравни площадки", "из Китая" (step 4) | `query` (4: the words leave the search phrase and the product type); the core then builds `RecommendResult.markets` (step 19) |
| benchmark | category | the profile, only with a provider from `BENCHMARK_PROVIDERS` (its parameter, else the provider whose rule takes the product type); without a profile setting, the providers' rule (`set_by: fallback`) | `enrich` (15: Kimovil specs and `benchmark_index`) |
| style | category | the profile (Jev asks for clothing, footwear and accessories; the user's switch), and only with a style profile of strength above 0 (`style/profile`); without one: "включено, но нет данных" | `prime` (6: reads the profile), `searches` (7: up to 6 brands), `enrich` (16a: card photos against the samples), `prepare` + `axis` (17: «Стиль», weight = the user's strength, default 20, 0 with brands only) |
| composition | category | the profile: the composition capability with an ingredient book (old records: `category_type: composition_driven`) | `searches` (7), `relevance` (12), `hard_features`, `reject_content` (17), `enrich` (16, may stop the run), `prepare` + `axis` + `notes` (17), `section` (Output) |

Weights: base weights plus each capability's axis and shifts, clamped at zero, normalized to 100 (`capabilities/weights`).
Composition gives the old composition table exactly (ingredient +25, brand −15, specs −5, popularity −5).

Examples:
- "крем с адапаленом" → composition (if the profile has it): searches by substance, rejects products whose composition proves the substance absent.
- "мужские кроссовки 42 размер" → audience and size; gender is a listing check everywhere, size an unverified con.
- "смартфон iPhone 13" → benchmark by the providers' rule (Kimovil); "чехол на iPhone 15", "держатель телефона" → none.
- "чехол на iPhone 15" → fit: the device joins the search phrase; "шины 205/55 R16" → dims (asks the size when the query has none); "шампунь без сульфатов" → exclude; "пылесос Dyson только оригинал" → original_only (suspected fakes hidden); "б/у ноутбук" → used_only (OLX added, its section first).
- "мужские кроссовки" with style on and a style profile → Kaspi searches "кроссовки <brand>", the «Стиль» axis by the sample photos and phrases.
- A category with no profile at all → no category capability, every brand scores as unknown.

Module: `capabilities/base`, `capabilities/flow`, `capabilities/weights`, `capabilities/audience`, `capabilities/size`, `capabilities/fit`, `capabilities/dims`, `capabilities/exclude`, `capabilities/original_only`, `capabilities/used_only`, `capabilities/used_market`, `capabilities/official_stores`, `capabilities/cross_market`, `capabilities/benchmark`, `capabilities/composition`, `capabilities/style`

## Entry points

All entry points call the same `recommend()`.
They differ in defaults.
`use_llm=False` switches off every LLM step of the run, not only parsing.

| Entry | Sources by default | LLM by default | Notes |
|---|---|---|---|
| CLI `recommend` | `--sources`, else the saved marketplaces, else kaspi, ozon, olx | on | merges the saved excluded brands into the parse, as the app (`memory/prefs.search_defaults`, `services/recommend.with_excluded`); on a terminal shows the running stage as the app does (the core's stage records, `cli/progress`), then "Найдено предложений: N, б/у на OLX: M." above the report; the notes under the request (`cli/report.report_notes`, also the saved `.md`) include the app's "нет данных о брендах" banner text; asks a clarification first (number or own text, next round), then a missing budget (not when one is saved), then whether to learn a new category before the search (`[Y/n]`, the desktop app's choices: no searches now while it learns in the background, then waits and asks "Повторить поиск?"; `--learn` learns without asking, also off a terminal; a failed learn searches without books; a report without books offers to learn by hand, then the rerun; a used-up hourly limit is said after the report); off a terminal a question exits with code 3, nothing to search with 1; `--no-clarify` searches the first option; a capability question's answer (tyre size) always joins the query, even when an option is picked; exit codes: marketplace HTTP error 2, `NoNewPick` 0 with OLX ads else 1 |
| Desktop GUI | user picks | on (the form's "AI: разбор запроса") | calls `recommend()` in-process; the form's "Сводка отзывов" (off without the AI) and "Только известные бренды" go as `with_review_summary` and `trusted_only`, the CLI's `--no-review-summary` and `--trusted-only` (a summary turned off is not reported as missing); the city and budget fields stay empty with the saved values as hints, so the query's city and budget beat the saved ones (steps 3, 4); merges excluded brands from settings into the parse; a clarification shows as a card under the form (option buttons, own answer: an option goes back as `answer`, own text joins the query; next round; "Искать без уточнений" repeats the search with `no_clarify`, as Enter in the CLI, and the rerun after learning keeps it; the screen scrolls when a long question does not fit); `restricted_note` heads the report; "Изучить категорию" learns the product type, and the search it reruns keeps the answer and round; a new category is learned before its search (`recommend(learn_first=True)` raises `NeedsLearning`; the search screen shows "Изучаю категорию «…»" with a timer, "Искать без изучения" searches now while the learning goes on, "Отмена" stops both, a failed learn searches without books and says so next to the counts); a report with no brand data starts no learning: it shows the running one or the "Изучить категорию" button (off when the run skipped LLM steps) and says when the hourly limit is used up or learning is off (kept per category in `gui/learning`, shared by the search and report screens; closing the window asks while one runs; when the on-screen category is learned the button becomes "Повторить поиск"); every report carries the group "Как оцениваем эту категорию" (`gui/capability_toggles`): a checkbox per category capability with its source in the text and a reset to automatic, written to the request's own profile on the core loop (as `category set`: the related profile found is neither written to nor made its `parent`, so other queries of the type do not read its books); a change only offers "Повторить поиск" |
| MCP `recommend` | kaspi, ozon, olx | on (`parse_with_llm=True`; `False` opts out) | passes `city` as given (none: the query's city, then the saved one, then Алматы, as the CLI); a clarification comes back as markdown telling the host to ask the human and call again with `answer` and `clarify_round` + 1; a report is saved as the CLI saves it (`cli/report.save_report`), so the run shows in «Прошлые поиски»; a failed save logs a warning and the answer still returns |
| HTTP API + worker | `api_sources`, default kaspi + olx (no Ozon) | on (`use_llm=True`; `false` opts out) | job queue in Redis; the same request within 15 minutes returns the same job; 10 new jobs per 600 s per client, else 429 with `Retry-After`; `X-API-Key` required when `BUYSMARTER_API_KEYS` is set; job timeout 600 s; auto-learning needs `use_llm=true` in the request and `BUYSMARTER_AUTO_LEARN=true`; a clarification is `no_match` with `reason="needs_clarification"` and `clarification`, the client posts again with `answer` and `clarify_round` + 1; `constraints` is the public `ParsedRequest` (`category` kept, deprecated) |
| direct call | kaspi only | on | used by tests |

Every saved report starts with its query (`<!-- query: … -->`, hidden from the reader, `cli/report.report_parts`): the app's «Прошлые поиски» and «Повторить» and `buysmarter reports` (list, `show N`, `repeat N` — `recommend` with that query, `cli/reports`) read it; a report saved before it gives the query from its file name.

Other MCP tools (`search_products`, `compare`, `get_preferences`, `set_preference`) do not call `recommend()`. The saved search settings (city, budget, marketplaces, excluded brands) are edited on the app's «Настройки поиска» screen and with `buysmarter prefs` (show, `set`, `clear`; the same keys, checks and messages, `cli/prefs`), and read through `memory/prefs`. The learned categories are listed and shown, and their «Как оцениваем эту категорию» switches set and reset, with `buysmarter category` (`list`, `show`, `set`, `reset`; `cli/category`), without learning: `show` resolves the profile with no LLM, `set`/`reset` write `set_user_choice` to the category's own record. The app's «Категории» screen shows the same data (`category_rows`, `category_detail`) and learns by hand through the shared `CategoryLearning` (`learn_category` with or without web search, `learn_from_notes`), not counted in the hourly limit; notes cut off by the LLM say to split them, as `learn` (`NOTES_TOO_LONG`). The clothing-style profile (brands, phrases «нравится»/«нет», sample photos) is edited on the app's «Стиль» screen and with `buysmarter style` (show, `add` photos or folders with `--no` for dislikes, `remove`, `brands`, `like-text`, `never`, `download` the model; `cli/style`, `style/profile`): brands and phrases go to the `style` preference, a non-English phrase is rewritten into 2-3 English descriptions by one LLM call (no LLM: refused with advice), photos are copied without EXIF, at most 1024 px, into the data folder (`$BUYSMARTER_STYLE_DIR` overrides) 16 at a time with a «N из M» bar (a big JPEG decodes at a fraction; «Отмена» or Ctrl+C keeps the batches done; the model loads once per process) and their vectors kept in `style_vectors`; `style strength N` and the screen's «Сила стиля» set the axis weight (0 switches the module off). The search reads it through the style capability. A report where style works (style on for the category, the extra installed: `cli/style.votes_work`) offers 👍/👎: the app's buttons under the best pick and for the selected alternative (`gui/style_votes`), the console a hint line for `buysmarter style like|dislike <link>`, which finds the product in the saved searches by its link (its query tail ignored); both add the card's main photo as a sample named by the title (`style/profile.add_card`).

Module: `cli/main`, `cli/console`, `cli/progress`, `cli/prefs`, `cli/category`, `cli/style`, `cli/reports`, `cli/history`, `cli/clarify`, `cli/learning`, `cli/report`, `gui/screens/search`, `gui/screens/clarify`, `gui/screens/report`, `gui/screens/categories`, `gui/screens/style`, `style/profile`, `gui/learning`, `gui/capability_toggles`, `mcp_server/server`, `api/recommend`, `worker`, `jobs`, `services/auto_learn`

## Steps

### 1. LLM route

Decides: whether this run can use an LLM at all.
Branches:
- a route exists (API key in env or keyring, or the `claude` CLI) → LLM steps on;
- no route → run goes no-LLM and reports the skipped steps (`NO_LLM_STEPS`: query parsing, the relevance pass, related-category matching, OLX title canonicalization, review summaries, ingredient extraction);
- user opted out (`--no-llm`, `parse_with_llm=False`, `use_llm=false`) → no-LLM, nothing reported as skipped;
- an opt-out stops the same steps.
Module: `llm/adapter`, `llm/keys`

### 2. Parse the request

Decides: the request intent, the search phrase, the product type, budget, city, required features, excluded brands, condition.
In: query text. Out: `QueryConstraints`.
Branches:
- LLM: one call extracts all fields: intent (product, need, open, multi, service, unclear), `search_phrase` (what the marketplaces get), `product_type` (the profile key without audience, size or theme), `options` to choose from, `restricted`, `condition`, budget range and note, `fit_target` (the device the goods are for), `size` (a clothing or shoe size, out of the phrase), `dims` (a tyre or mattress size, never a required feature), `exclude_substances` ("без сульфатов" → сульфаты). The phrase is forced into Russian; a named model stays in it ("смартфон iPhone 13"), unless the goods are for it ("чехол на iPhone 15": phrase and type "чехол", fit target "iPhone 15"); a size limit only one form meets puts that form in the phrase ("посудомоечная машина высотой до 50 см" → "настольная посудомоечная машина"). An empty product type falls back to the naive one; no budget and no budget note from the LLM means the budget rules below decide ("до 50 штук" the LLM missed is still 50 000).
- No LLM or LLM error: intent is product (unclear when the phrase has fewer than two letters, an empty phrase included: «хочу до 20к» is never searched as «хочу»); regex takes budget, city and condition (б/у, новый); the rest of the text becomes the search phrase, and the product type is that phrase without audience and size words; no required features on purpose.
Budget rules (no LLM): another currency ($, ₽, €) gives no budget, only a note; tenge (and Kazakh "теңгеге"), thousands slang ("тыс", "косарь", "мың", "мыңға", "штук" after "до/за"), "млн" (×1 000 000) and "N k" from 10 up or after "до/за" are money; Kazakh "дейін" after the amount means "до"; a bare "до N" is money only without a unit after it (м, кг, лет, МЕ, Вт, шт...) and under 1000 means thousands; a fraction is never money ("до 18.5 кг"), "15.000" is 15 000; "30-40 тыс" and "от 30 до 40 тыс" are ranges, a bare "N до M" is not ("iPhone 15 до 500 тыс": 15 stays in the phrase). The money words leave the search phrase.
The search phrase drives searches, relevance and the substances read from the query; the product type keys the category profile (step 6). The old `category` field is gone from the parse; the HTTP API still shows it as a deprecated copy of the search phrase.
Module: `llm/prompts`, `llm/budget`, `services/recommend`

### 2a. Clarify before searching

Decides: whether the request is searched, or answered with a question (`NeedsClarification`) or a final "nothing to search" (`NothingToSearch`).
In: the parse, the caller's `answer`, `clarify_round` (0, 1, 2) and `no_clarify`.
- An `answer` equal to one of the parse's options narrows the request to it: intent product, search phrase and product type from the answer; budget, city and audience stay; no second parse. Any other answer is added to the query, which is parsed again.
- Restricted goods are flagged here (see step 4), so a question carries the warning too.
- Asks on (blank options dropped first): open with options, need with two or more options, multi with two or more products, service, unclear. Open without options is unclear even with a phrase. Need, and multi with fewer than two options, are searched when they have a phrase ("шампунь от перхоти"), else unclear.
- Last round (2) or `no_clarify`: with options, the first one is searched and reported as `assumed` ("Искал: крем для рук"); without options, `NothingToSearch` (a `ValueError`) with the reason.
- A capability's `clarify` hook asks after step 6 by the same rules; on the last round the search goes on without the parameter.
`NeedsClarification` is not a `ValueError`: each entry catches it first. No LLM: the naive parse is always product (unclear without letters), so only capabilities can ask.
Module: `services/understanding`, `services/recommend`, `capabilities/flow`

### 3. Resolve the city

Decides: which city the search and delivery dates are for.
Order: explicit override → city in the query → stored preference → "Алматы".
Each of them is normalized the same way (`normalize/city`, the 21 cities of `market_sources.cities`): Latin, «Нур-Султан» or a Russian case ("в Шымкенте", "из Караганды") → "Шымкент", "Караганда"; the naive parse finds and cuts the city with the same list.
Kaspi and OLX get the city as their own city id. A city they do not know stays as given and searches Almaty: `city_unsupported`, and the request notes say "Город «…» площадкам неизвестен: искали по Алматы." (`cli/report.request_notes`, every render). Ozon.kz serves one region and gets no city.
`city_defaulted` is set when neither the query nor the override named one.
Fails: a dead store means no preference, never an error.
Module: `services/recommend`, `normalize/city`, `db/repo`

### 4. Clean the constraints

Decides: final constraints before search.
- Restricted goods: when the parse did not set `restricted`, a static whole-word list over the query flags alcohol, tobacco and vapes, weapons (not prescription medicines; "бокал для вина", "кальянный уголь", "травматолог…" are not flagged). The search still runs; `restricted_note` leads the report.
- Every capability's `query` hook runs, before the profile is known (the profile key may fall back to the search phrase these hooks rewrite):
  - audience: "мужские", "детские" read from the query text by regex if the parser missed it, for any category; the parser's own word ("мужской") becomes male/female/kids, or nothing (`QueryConstraints`);
  - size: "42 размер", "XL" read out and removed from the search phrase; once the size is known, a bare "42" after an apparel word leaves it too ("мужские кроссовки 42" → "мужские кроссовки", so an old record of that name moves under "кроссовки"); size phrases leave the required features for apparel;
  - fit: "для/на/под/к <device>" read from the query when the parser missed it (the device is Latin with a digit or a known device word such as айфон, Xiaomi, PS5; never a number, a unit or a spec glued to its unit: "64GB", "65W", "2m"; a target like that from the parser is dropped too); the device joins the search phrase and leaves the product type ("чехол на iPhone 15" → search "чехол iPhone 15", type "чехол");
  - dims: a tyre size ("205/55R16", "205/55 Р16", "ZR16", "R16C" → "205/55 R16") or a mattress size ("160х200", "200 на 160" → "160x200", sides sorted), read for tyres and mattresses only (by word start: "шины", "автошины", "резина", "покрышки", "матрас"; not "машина", "резинка", "наматрасник"); every size form leaves the search phrase and the normalized one is appended; size phrases leave the required features;
  - exclude: "без сульфатов", "безлактозное", "бессульфатный", "sulfate-free" give the known substance it names (не "без проводов"); a list is read whole: "без сульфатов и парабенов", "без сульфатов, парабенов" (the parse drops the comma, so a bare space continues the list before a known substance) exclude both; an LLM value maps to the same names, an unknown one is kept as is. Needles are concrete (SLS, SLES, laureth/lauryl sulfate, лаурет/лаурилсульфат; parabens; сахар, сахароза, sucrose, not сахарозаменитель; лактоза, lactose), so "магния сульфат" is no sulfate; a needle after "без", "не содержит", "free of" or before "-free" is skipped.
- Features already implied by the search phrase are dropped ("TWS" in "TWS наушники").
- Condition words (б/у, новый) are dropped: used goods are OLX's job. They set `condition`; "used" switches the used_only capability on (step 5) and adds a report note that the OLX section comes first.
Then CLI/API overrides apply: budget, trusted brands only. Budget order: explicit override (`--budget`, the app's field) → budget in the query → stored preference (`stored_budget`) → no limit.
Module: `services/recommend`, `services/understanding`, `capabilities/flow`, `capabilities/audience`, `capabilities/size`, `capabilities/fit`, `capabilities/dims`, `capabilities/exclude`, `capabilities/original_only`, `ranking/audience`

### 5. Pick the sources

Decides: which marketplaces this run queries.
Branches:
- The caller's list (default Kaspi) goes through every capability's `sources` hook, after the profile is known: used_only adds OLX to a used query ("б/у ноутбук"), once; used_market takes OLX out when the category switched the used market off (the user's choice outranks learning), unless the query is a used one. A source a capability took out is not "unavailable".
- Ozon needs a real browser; none found → Ozon is left out and listed in `unavailable_sources`.
- A saved Ozon session Ozon rejects (403, `OzonSessionExpired`) is renamed to `*.expired` and the search runs again without it on the bundled Chromium; with only Chrome installed Ozon fails and `ozon-setup` is needed.
- Kaspi may go through a proxy (`kaspi_proxy`).
Module: `services/collect`, `services/ozon_browser`, `capabilities/used_only`, `capabilities/used_market`, `capabilities/flow`

### 6. Resolve the category profile

Decides: brand book, model book, the capabilities switched on, and which profile owns each of them.
In: the product type (the search phrase when the parse gave none) and the search phrase. Out: a resolved profile.
Lookup, once per run (`resolve_profile`):
- a stored record under this exact slug → its profile, when it has a book or a parent; a record without either (only capabilities from Jev or the user) is no profile: the lookup goes on and its capabilities lie on top of what is found, by precedence;
- else a profile that lists the slug among its synonyms;
- else an old record keyed by the whole search phrase ("мужские-кроссовки-42"): when it differs from the product type only by audience or size words, it moves under the product type in one transaction with its synonym and the children's `parent` retarget (over a record without books there, deleted in the same transaction, whose capabilities are combined in) (a lookup running at the same time just reads it back) ("knowledge renamed" in the log); a narrower record ("шампунь-от-перхоти") or one with composition ("детский-крем": composition profiles are narrow) is never moved;
- an exact narrower or composition record under the phrase wins even over a profile found by the first two steps ("крем-с-адапаленом" over "крем"); a record without books (only learning marks or Jev's capabilities) is no profile: its capabilities lie on top of the profile found (#31 ✅); such a profile only lists a plain audience or size variant record as a synonym (books are not merged);
- with LLM, a record found so far that has books and composition switched on gives way to a closer composition profile when the search phrase says more than the product type: Jev picks among the other composition profiles, seeing the phrase ("крем от акне": "средства-от-акне" over a learned "крем", #25); its books and owners are used, only the record's user switches stay on top, nothing is written; no pick keeps the record;
- else, with LLM, Jev picks the covering stored profile (options: records with books only) ("солнцезащитный крем" → "косметика"); one cached LLM call only when Jev fails, an unsure Jev answer means no related profile; Jev and the LLM see the search phrase next to the product type, so "крем" from "крем с адапаленом" still finds an acne profile;
- no substring matching: "чай" does not find "чайник".
The found profile's parent (one step) fills the books it does not set; each book keeps its owner (own slug, parent, or the related profile). Capabilities are inherited by name: for each one the stronger automatic value wins (learned > Jev > fallback; the child on a tie), and a user's choice (`user`) outranks any automatic value.
Books nothing stored provides fall back to the static seed (irrigators), owned by the query's slug.
Old records are read through an adapter: `category_type: composition_driven` becomes the composition capability. Saving merges into the record, and the old keys are still written. Capabilities merge by name in one place (`update_knowledge`): an automatic writer (learning, Jev, a move, healing) changes a capability only when its source is not weaker than the stored one and never touches the user's choice; only the user's own writer changes it, and a reset keeps the learned parameters.
An old record that is a copy left by the pre-profile alias save (no capabilities, no parent, its brand book equal to a related composition profile's) is healed once: it becomes that profile's child and its aliases move to the parent. Every check marks the record, so Jev is asked once.
A product type seen first (nothing stored under it, with LLM) is classified by Jev (`ensure_profile`): one noul question per category capability that has one (composition) and per benchmark provider (Kimovil), state `{product_type}`. The questions ride in the Jev call that picks a related profile; with nothing to pick from, they go in a call of their own. A related profile found drops the answers; otherwise every answer is saved, yes or no (`set_by: jev`, threshold `CLASSIFY_MIN_NOUL`), in a record without books; a failed call saves nothing. The next request asks nothing. A stored profile found (with LLM) is asked, once, only about the capabilities it has no setting for (added after it was classified or learned, as style), state `{product_type: <its slug>}`; the answers are saved to it. Composition from Jev without an ingredient book stays inactive.
Then capabilities are switched on (see Capabilities), and a capability's `clarify` hook may ask (step 2a). This step runs before step 5, so a question never starts a browser.
No LLM: exact slug and synonyms only.
Fails: never blocks. Missing knowledge sets `knowledge_missing` and weakens the brand axis.
Learn first (#26): with `learn_first`, after the `clarify` hook and before step 5, a category that may learn now (the condition in Learning a category) raises `NeedsLearning` (`check_learn_first`); the caller learns it and calls again without the flag. A related or parent profile with books is not new, so nothing is waited for. MCP, the API and the worker never pass the flag.
The run itself writes knowledge in four cases: aliases learned in step 21 (to the owner of the model book), healing, moving an old slug, and the classifier's capabilities. It never learns a whole category; it logs a hint to run `learn-category`.
Entry points write the rest, after the report: the learning marks (`services/auto_learn` `mark_*`), the learned books (`learn_category`) and the user's switches (`knowledge/store.set_user_choice`). When a category is learned on its own: see Learning a category.
Module: `knowledge/store`, `db/repo`, `knowledge/profile`, `knowledge/brands`, `knowledge/models_book`, `knowledge/ingredients`, `capabilities/classify`, `capabilities/flow`, `services/auto_learn`

### 7. Extra searches (capabilities)

Decides: extra Kaspi searches the active capabilities ask for.
Composition: the required active substances come from the search phrase and required features without their "без X" phrases, mapped to canonical names by the ingredient book; each substance gets searches by its name and its equivalent product names (at most 5 in all).
Style: one search "<product type> <brand>" for up to 6 of the profile's brands, those the category's brand book knows first, then unknown ones, then those only other stored books know (sneaker brands do not crowd out jacket ones); a hit must name the brand.
No capability asks → none.
Module: `capabilities/composition`, `capabilities/style`, `services/collect`

### 8. Collect

Decides: the raw pool.
All sources run in parallel; one source failing returns nothing for it and the run continues.

**Kaspi**
- main search by the search phrase; plus a search without Latin jargon if the phrase has it;
- a size limit among the required features ("высотой до 50 см"): the search runs again with Kaspi's own size facet rows that fit the limit ("Высота: менее 75 см"), both pages Kaspi serves without a login; those cards lead the main ones and the card limit is 24 instead of 16; no facet that narrows → the plain second page;
- extra searches (step 7) first, then brand searches from the brand book (tier A first);
- targeted hits are kept apart from the main search and are not cut by its card limit;
- specs for every card except apparel variant cards (no spec page); seller offers for 8 cards, 4 targeted + 4 main, a pool short of its half leaves the rest to the other;
- no budget cap at search time, by choice (#5): Kaspi's price filter turns a low budget into a stream of accessories ("iPhone 13" under 50 000 → cases and chargers); without it the user sees the real models marked over budget, and OLX.

**Ozon**
- one search with the budget as a server-side price cap;
- no city;
- only cards whose title matches the category; specs for the top 4 of 8, for all 8 with a size limit (a card without specs skips the check and would pass unchecked).

**WB**
- only when the user ticks it or `cross_market` adds it (`DEFAULT_SOURCES` leaves it out): it reads the site through the user's own Chrome over CDP (`market_sources.wb`, `$WB_CDP_URL`), which WB lets through where scripted HTTP and Playwright-launched browsers are refused;
- one search; only cards whose title matches the category, the top 10; each card's offer (seller, price, delivery day) comes from the same search, no extra page;
- prices in the currency the browser's region asks (`curr=kzt` for a KZ region); any currency but tenge fails the source (`ForeignPrices`): the pool, the budget and the price history count in tenge, and the report says to set the region to Kazakhstan; no Chrome listening → the source fails and the report says how to start it.

**OLX**
- search by category, by the product type when it differs ("посудомоечная машина" for "настольная посудомоечная машина": sellers seldom write the form), by the jargon-free variant and by the head noun, over the city's whole region (OLX `region_id`: Алматы with Алматинская область, so Коксай and Есик too; the city column says where); then up to 300 ads cheapest first (`search_cheapest`, free ones skipped) within the OLX category the category's and the product type's own hits share (a head noun's hits do not vote: "машина" brings washers): a broad query around a city has hundreds of ads and the relevance order shows ~50; the cards keep the order precise hits, cheapest pages, head-noun hits, and the first 400 stay;
- keep only cards that match the category, read as used, and are not "for parts".

Module: `services/collect`, `services/size_search`, `services/olx_search`, `services/matching`, `ranking/used_defects`

### 9. Normalize

Decides: one `Candidate` per card.
- Price = cheapest seller offer (stock is not checked), else the search-card price.
- Available = has a usable price.
- Brand resolved through the brand book (spec field first, then title) with its tier; `brand_from_title` marks a brand read only from the title.
- Brand mimicry ("J BL") and official seller are flagged here.
- A device after a compatibility word ("для", "на", "к", "for", "совместим с") is what the item fits: it is neither the brand nor a mimic ("Чехол для Apple iPhone 15"). The device is a Latin word, plus the next one after a brand of the book, plus model numbers and line words; a brand after it is still read ("для iPhone Apple AirPods").
No I/O.
Module: `normalize/candidate`

### 10. Official stores

Decides: extra candidates from brand sites named in the brand book. The official_stores capability's `candidates` hook does it (on unless the category switched it off); the step is a no-op when it is off.
Each store page is read as schema.org product data; offers a capability's listing check rejects (another audience, another tyre or mattress size) are dropped before the per-store cut, then the cheapest in-budget items are added, each with its main photo (the style axis compares it).
No brand book or no store URLs → nothing added. A store that blocks us → nothing from it.
Module: `services/official_stores`, `capabilities/official_stores`, `capabilities/flow`

### 11. Price history and review velocity

Decides: 30-day price history and how fast reviews grow, per candidate, from earlier runs.
Fails: store unavailable → no history; the price axis works without it.
Module: `services/collect`, `ranking/velocity`, `db/repo`

### 12. Relevance filter

Decides: which candidates are the product at all (drops a battery in a robot-vacuum search).
It judges the search phrase without excluded-substance phrases ("шампунь", not "шампунь без сульфатов"); the same for OLX ads (step 14).
1. Protected: candidates a capability's `relevance` hook names skip the filter (composition: a title naming a required substance).
2. Heuristic: accessory markers in the title → drop. Goods for the category ("Таблетки для посудомоечных машин": the goods' word only after "для", in the title or Kaspi's leaf category) → drop (`for_the_category`).
3. LLM pass (only with LLM and more left than the floor still needs): a title naming the queried model skips it (`names_query_model`); Jev scores each other title; below 0.25 → drop. If Jev fails, a fallback LLM returns a plain keep list with no threshold; if that fails too, everything stays.
4. Floor: if fewer than 3 remain, protected ones included, the best-rated dropped ones come back; goods for the category never do.
Every drop and restore is logged with its reason.
Fails: fully fail-open.
Module: `services/recommend`, `llm/relevance`, `llm/jev`, `capabilities/composition`, `capabilities/flow`

### 13. Dedupe and reference prices

Decides: same product → one candidate, the cheaper.
Only across sources: a listing never joins a group that already holds one from its source, so two Kaspi cards or two items of one official store stay apart; an official-store item still merges with its Kaspi or Ozon copy.
Same product = same canonical model in the model book, or the same brand string with heavy title overlap (shared tokens / the smaller token set ≥ 0.6).
A different model number (also a one-letter code: S23/S24, chip M2/M3), storage, RAM ("8/256" vs "12/256") or line word (Pro, Max, Mini, Plus or "+", Ultra, Lite, and the editions FE and SE) forbids a merge on either path.
A merge with a 2x price gap marks the survivor (`dup_price_gap`); it is barred from roles (step 18) only when its price is also under the pool's price reference (step 17).
A much pricier copy elsewhere becomes a warning later (step 21 notes).
Then each candidate gets a reference price: the model's official price, else the brand's cheapest genuine item.
Module: `services/matching`, `normalize/candidate`

### 14. Filter used listings

Decides: which OLX ads stay. Runs at the same time as step 12: the two LLM passes are one wait.
- a capability's listing check rejects it (another audience, another tyre or mattress size) → drop;
- relevance threshold 0.35, stricter than step 12, and no floor: an empty section is fine, a wrong one is not. With a size limit the ads are judged against the product type ("посудомоечная машина"), not the search phrase: the form the size put there ("настольная") is the size check's job (step 21), and sellers seldom write it;
- an ad naming every word of that phrase, whatever the endings ("Продам посудомоечную машину"), skips the LLM pass once the accessory pass kept it: Jev scored "Посудомоечная машина б/у за 55.000 тенге" 0.30;
- a title naming the queried model skips the LLM pass (as in step 12);
- with at least 5 priced ads, an ad priced under 0.3 of the median is dropped as bait (`_drop_bait_prices`; logged);
- The threshold applies only on the Jev path; the fallback LLM keeps its own list. If both fail, only ads naming the queried model stay. Without LLM only the accessory heuristic runs.
Module: `services/recommend`, `services/matching`, `llm/relevance`, `capabilities/flow`

### 15. Benchmark (capability enrich)

Decides: a performance index (feeds the specs axis) and model specs in Kaspi wording ("120 Гц").
The benchmark capability is on only with a provider (`capabilities/benchmark_providers`; today only Kimovil). The profile names it (with the provider as a parameter, or the rule picks one), else the rule alone, over the product type (the search phrase when the parse gave none): смартфон(ы), телефон(ы) or smartphone as a whole word before the first preposition (для, на, к, под, от, с), or iphone/айфон as the first word. "мобильный телефон" → yes; "чехол для телефона", "держатель телефона", "радиотелефон", "телефонный кабель", "кнопочный телефон", "стационарный телефон" → no. RAM and storage are not copied: the listing may be another variant.
The core averages `benchmark_index` into the specs axis without knowing its source. A model the source does not know (`benchmark_missing`) counts as the weakest known index in the pool when that index is below 50 (a pool of strong phones does not lift it); a model never looked up (past `MAX_LOOKUPS`) or whose lookup failed keeps the neutral half.
Cached; fails open.
Module: `capabilities/benchmark`, `capabilities/benchmark_providers`, `services/phone_specs`

### 16. Ingredients (composition capability enrich)

Decides: which active substances and concentration each candidate has.
First the title: a candidate whose title names a required substance or its equivalent gets that substance and counts as checked (`ingredients_checked`).
Then, with LLM, one batch request over the pool reads the title and composition text; it may add substances and the concentration. Only a candidate that got an answer is checked: a failed request, or an index the LLM skipped, leaves it unchecked, never "absent".
Then the substance guard: if nothing passes the hard filters and at least one candidate failed on a required substance (earlier checks such as the budget name the others), the run stops with `NoSubstanceMatch` and 3 of those substance rejects, best-rated first. A product without the asked substance is never shown as the best pick. Only checked candidates can be rejected, so a failed extraction never stops the run.
No LLM: only the title check; the rest stay unchecked and the report says so (Output).
Module: `capabilities/composition`, `llm/ingredients`, `ranking/filters`

### 16a. Style photos (style capability enrich)

Decides: how close each card's main photo is to the user's samples: the nearest liked photo, «нравится» phrase, disliked photo and «нет» phrase (`Candidate.style_match`, cosine and the sample's name).
Only with sample photos or phrases, the `style` extra and the model downloaded; else nothing (brands only: no axis; no model: no axis data, every card gets half).
Card photos are fetched 8 at a time and encoded once (vectors kept by URL in `style_vectors`); phrase descriptions are encoded once too (`text`). The whole step stops after 30 s; cards not reached keep no match.
A photo sample counts only for a card sharing one of its 2 likeliest garments (sneakers, jacket, jeans…, read zero-shot by the text tower, `style/match.GARMENTS`); phrases are always compared. No liked sample of the card's garments: the axis gives half, "нет образцов такого типа".
A shoe card (its likeliest garment sneakers, boots, dress shoes or sandals) is compared with the shoes cut out of the sample photos instead of the whole photos, when any were cut (`style/shoes`: a clothes segmenter, the shoes on white, cut once per photo after photos or a 👍/👎 are added and after the model download; a photo without shoes is kept as an empty vector and not cut again).
A photo that cannot be fetched: that card is not compared.
Module: `capabilities/style`, `style/match`, `style/cache`, `style/encoder`, `style/shoes`

### 17. Rank

Decides: score, confidence, pros and cons for every candidate.
Pure: no DB, no LLM, no network.

**Hard filters** (first failing check names the reason):
over budget → excluded brand → unknown brand when trusted-only → not available → capability listing checks (other audience, another size in the title) → missing required feature (as capabilities adjust the list: composition drops a bare concentration) → capability content checks (required substance proven absent; an excluded substance named in the composition text; the size specs — width, length, profile, diameter, never "Размер упаковки" — say another size).
Required features are checked only when the candidate has specs. A feature is matched as text in the title and spec values, except a size limit ("высотой до 50 см", "глубина не более 440 мм"): it is compared as a number with the spec of that side ("Высота": "43.8 см", "Высота, мм": "438", Ozon's "Размер (ДхШхВ), см": "50х55х43,8" with Д as the depth; packaging sizes never count); no spec for that side means the feature is missing. Ozon cards past the top 4, official-store candidates and apparel variant cards skip the check (they get an "unverified" con). Benchmark (step 15) fills specs for phones, which turns the check on. A clothing fit word ("relaxed", "оверсайз", "slim fit", "свободного кроя") never filters: few cards name it, so it only ranks, on the specs axis, through the title (`ranking/filters.is_fit_wish`).
"Proven absent" is decided per candidate: checked, the substance not detected, and a composition text present. Unchecked or no composition text is a data gap, not a rejection.
Ingredient axis: substance present 25 (0.7 of it with an unknown or other concentration); unchecked 0.3 × 25 = 7.5 for every candidate, with the con "состав не проверен: <substance>?"; checked and absent 0.
Style axis («Стиль»): the card's percentile in the pool by its nearest liked photo or «нравится» phrase (ties share a rank), less 0.15 for every standard deviation its nearest «нет» sample is closer than the pool's average, clamped to 0–1; no photo compared: half, "нет фото — не сравнивали". Its reason is the offer's own, so every row says it: the console and markdown «Оси» cell in brackets, the app's score tooltip (`cli/report.ROW_REASONS`).
Nothing passes → `NoNewPick` (a `ValueError`: "no candidates passed hard filters") with the rejection reasons, the OLX ads (step 21) and whether OLX was searched ("На OLX тоже ничего" only then, `cli/report.no_new_pick_message`). CLI: exit 0 with ads, else 1; the app shows the same OLX table under the message, as for `NoSubstanceMatch` the nearest products. Worker: `no_match` with `rejected_reasons` and `used_listings`. The same path runs when `original_only` hid every candidate (step 19).

**Market context**: price reference and review maximums are computed from the passed pool, so price is judged relative to the pool.

**Axes and weights**

| Axis | No capability axis | Composition |
|---|---|---|
| brand | 25 | 10 |
| price | 25 | 25 |
| specs | 20 | 15 |
| reviews | 12 | 12 |
| popularity | 8 | 3 |
| availability | 10 | 10 |
| ingredient | – | 25 |

Brand tier factors: A 1.0, B 0.8, C 0.55, unknown 0.15.
Reviews and popularity are trusted less for unknown brands.

**Adjustments**
- price history: a real dip is rewarded;
- suspicious price (far under the genuine item) → penalty and a con; an outlet or clearance word ("outlet", "аутлет", "распродажа", "ликвидация", "sale") in the title or seller softens a deep gap to a mild one only for a brand whose counterfeit risk is known to be normal or low (unknown keeps the penalty); a brand with high risk gets the con "бренд часто подделывают" on every listing not from an official seller;
- model code in the query ("F300") missing from the title → score cut; a code the query names whole ("Galaxy S23") must be named whole once a passed listing does, so "S23 FE" and "S23 Ultra" are cut ("S23 Ultra" in the query keeps the plain check); with a fit the device replaces the codes and must be named whole ("iPhone 15" is not in "iPhone 15 Pro", is in "iPhone 15/15 Pro"); a device no passed listing names cuts nothing;
- low confidence for a brand read only from the title, a risky price, or a pool with fewer than 3 tiered prices.

Capability axes come before the base axes; weights follow the rule in Capabilities.

**Pros and cons**: official seller, unknown brand, price risk, price history verdict, unverified features, then each capability's notes (size: unverified size; fit: "подходит к <device>"; dims: unverified size; exclude: composition not checked for the substance, or "без X" in the title; composition: ingredient equivalence, and it replaces "weak ingredient"), model mismatch, spec conflicts in the title (a size chain "160x200x22 см" gives the unit to every side), fast delivery.
Module: `ranking/engine`, `ranking/models`, `ranking/filters`, `ranking/price_risk`, `capabilities/composition`, `capabilities/size`, `capabilities/fit`, `capabilities/dims`, `capabilities/exclude`, `capabilities/flow`, `capabilities/weights`, `ranking/model_tokens`, `ranking/spec_conflicts`, `ranking/delivery`, `ranking/flags`

### 18. Roles

Decides: the best pick and the alternatives (best value, budget, premium).
Best = highest score that is not barred: suspicious price, big duplicate price gap, brand mimicry, counterfeit verdict (also "у части продавцов"). A listing with price <= 0 is best only when no unbarred priced one is left (#27 ✅).
All barred → the top score anyway.
Roles are taken in order best value → budget → premium; one product takes one role, and a flavor or color variant of a taken product (`variant_key`) takes none. Barred listings get no role.
Best value = highest score/price among priced candidates scoring at least 0.8 of the best, so cheap junk cannot win on price. Price <= 0 gets neither best value nor budget.
Budget = the cheapest priced candidate that scores at least half of the best and is cheaper than the best.
Premium = the most expensive tier A/B candidate in the top quarter of the whole pool (max(1, ⌈n/4⌉) by score, barred and best included); no one there → the most expensive tier A/B left anywhere in the ranking, so it may be the lowest-scored (#28, question). The fallback is chosen before best value and budget take their cards.
Alternatives prefer listings with a named brand: when any unbarred card other than the best names one, unnamed cards take no role, even when no named card fits that role (#32). The best pick ignores the brand.
Scores compare in hundredths, so the 0.8 and 0.5 cuts are exact and an equal score/price ratio goes to the higher-ranked card (#29 ✅).
Module: `ranking/selection`

### 19. Review pass

Decides: whether reviews change the ranking.
1. Kaspi only, top 6 Kaspi candidates: fetch reviews; discount review axes that look fake; penalize a high share of defect complaints; check counterfeit signals.
2. With LLM and summaries on: summaries for the top 3 of any source, chosen before penalties. A summary needs at least 5 review texts, else `review_summary_note` says why. The LLM writes the text (pros, cons, complaints, verdict, red flags); Jev decides counterfeit, reliability and the required-feature verdicts (Jev fails → none of them this run). Counterfeit or serious reliability concerns cut the score; review verdicts on required features apply. A best pick the penalties lift from below the top 3 gets its own summary, applied the same way, up to 3 more times (#14); past that `review_summary_note` says it was not among the summarized.
3. No summaries (no LLM, or `--no-review-summary`) with required features: stem search over fetched reviews instead.
After each change the roles are picked again (step 18), so the best pick may change.
With `original_only` the core then hides every candidate barred from roles (`ranking/selection.without_barred`): they leave the ranking, add to `rejected_count` and to the reason "suspected counterfeit" (shown as "подозрение на подделку"), and go to `RecommendResult.hidden`. All of them barred → nothing passed: the run takes the no-new-pick path with the OLX ads (step 21).
Every render then shows each offer's authenticity level (`ranking/authenticity`): barred → likely fake; the brand's own site → certainly original; an official seller or a low-counterfeit-risk brand → likely original; else unclear. With `original_only` the notes count the unclear ones.
The summary shown is the final best pick's.
With `cross_market` on, the core builds the comparison (`ranking/landed_cost.market_rows`): the best-ranked offer of each marketplace (one barred from the roles, a likely fake, only when the marketplace has no other), priced to the door by its cheapest delivery route (`knowledge/landed_cost_rules`: duty, VAT, cargo, typical weights, each rule with its source and check date), cheapest first. A query naming a brand with a Chinese site reader (`services/cn_stores`, uniqlo.cn so far) adds that site's offers in yuan, searched by the product type's Chinese word: they join the comparison (source `official_cn`, by cargo, authenticity certain) but never the ranking, whose prices are in tenge. An offer priced in another currency is converted at the National Bank's rate of the day (`services/fx`: fetched once a day, kept in the local store, the last saved rates when the feed is down; no rates leave the offer out), plus the bank's mark-up; the mark-up and the cargo rate are the user's settings (`bank_margin`, `cargo_usd_per_kg`, in the app's settings and `buysmarter prefs`). Every render shows it as «Сравнение площадок»; a rule checked over 90 days ago adds a note when a row leans on it, and a converted row adds the rates' day. A compared offer priced in yuan carries seller questions (`knowledge/seller_questions`): the size always, the parcel weight when it was estimated on a cargo or direct route, the authenticity unless the brand sells it itself. The core marks only the topics; the terminal and the app fill the Chinese and English message with the user's body measurements from the local store (`height_cm`, `weight_kg`, `chest_cm`, `waist_cm`, `inseam_cm`), while a report file, MCP and the HTTP API get blanks.
Module: `services/review_pass`, `services/recommend`, `ranking/selection`, `ranking/authenticity`, `ranking/landed_cost`, `knowledge/landed_cost_rules`, `services/fx`, `services/cn_stores`, `knowledge/seller_questions`, `capabilities/original_only`, `ranking/review_trust`, `ranking/review_requirements`, `ranking/penalties`, `llm/review_summary`

### 20. Persist

Decides: what the next run knows.
Each Kaspi/Ozon product, its offers and one price snapshot are saved; the search phrase is added to the tracked list for `refresh`.
Always runs: no entry point passes `persist=False`; CLI `--no-save` skips only the markdown report.
Runs after steps 8-14 and the OLX size check (step 21), before ranking: `NoSubstanceMatch` or "no candidates" still saves. The rows are every Kaspi/Ozon card collected, the ones the relevance filter dropped included; official-store items are not saved.
The snapshot price is the candidate price: the cheapest offer, else the card price (`normalize/candidate.pick_price`).
A store failure is logged and ignored.
Module: `services/collect`, `db/repo`

### 21. Notes and used market

Decides: the final warnings and the OLX section. A used query (`condition` "used") shows the section before the best pick, in every surface (`cli/report.used_first`); otherwise it comes last.
- Cross-source notes from step 13 reach only the best pick and the alternatives, and only at a gap of 1.8x or more, as a con ("⚠ та же модель на ozon за … — разрыв цен 2.1×"); a smaller gap shows nothing.
- First, with LLM and knowledge, OLX titles the model book missed are mapped to model names: Jev's confident picks only (unsure → no name), the LLM only when Jev fails; a name whose model number, line or storage contradicts the title is dropped. Learned aliases are saved to the profile that owns the model book (its own, the parent or the related profile); only the model book is written, and a borrowed book never creates a record under the query.
- OLX ads are matched to every ranked candidate (same model or brand + title); an ad shows only if its price is under 0.7 of the matched new product's.
- Then notable ads of trusted brands, only when a budget is set. No new pick, no brand book and nothing else shown: the three cheapest ads within budget (`cheapest_used_listings`).
- Then no-name ads cheaper than a no-name or tier-C best pick.
- A size limit among the required features ("высотой до 50 см") is checked for every ad before the section is built (while the sources are still open), cheapest rung first: the sizes the ad states in words ("высота 44 см"); then its model (the model book resolves the title and description): the model's `specs` in the book (learned from notes or the web), a new card of that model in the pool, a Kaspi search for the model (at most 5 per run). An ad that fails never shows; one that passes says why in «Заметки» ("высота 50 см (книга моделей: Midea MDWT-527TFG)"), and passing ads no new product matched join the section on their own (within budget, cheapest first, at most 5); an ad nothing answers stays, marked "не проверено: высотой до 50 см". Photos are not read yet.
Module: `services/matching`, `services/used_specs`, `llm/canonicalize`, `knowledge/store`

### Output

`RecommendResult`: the ranking, the constraints used, used listings, and flags the UI shows as warnings:
`restricted_note` (first line of the report), `assumed` (the option searched on the last clarification round), `city_defaulted`, `city_unsupported`, `knowledge_missing`, `skipped_llm_steps`, `unavailable_sources`, `failed_sources` (marketplaces whose search failed: "Ozon: ошибка — его предложений нет в отчёте" in the markdown and console reports, «Не удалось проверить» in the GUI), `review_summary_note` (with `--no-llm` / the app's AI checkbox off the console and the GUI say "AI выключен" instead, `cli/report.summary_note`), `hidden` (the suspected fakes "только оригинал" hid: "Скрыто подозрительных предложений: N" and their titles in the markdown and console reports, a group in the GUI, `RecommendOutcome.hidden` in the API, empty by default), `profile_found` (the related profile the lookup found), `capabilities` (below), `ingredients_unchecked` (set by the composition capability's report section: a ranked candidate whose composition was not checked, "Состав не проверен у N из M — вещество не подтверждено").
Every surface renders the same result. `capabilities` (each registry capability: switch, active, who set it) gives the line "Как оценивали: состав — обучение; бенчмарк Kimovil — Jev." (sources: обучение, Jev, правило, запрос, включено/выключено вами), built once in `capabilities/provenance` and shown by the markdown and console reports, the GUI and the API (`RecommendOutcome.assessed_by`, empty by default so an old stored result still validates); no line when no capability took part and none was switched off by the user. A category capability that is on by default (used_market) is named only once learning or the user decided about it ("рынок б/у — выключено: обучение"). `RecommendOutcome` carries `hidden` and `assessed_by`.
Module: `services/recommend`, `capabilities/composition`, `capabilities/provenance`, `cli/report`, `cli/console`, `jobs`, `gui/screens/report`

## Side flows

### Learning a category

Builds category knowledge: brand book, model book, category type, ingredient book, and the benchmark provider (only one from the registry, an enum in the answer schema). Composition and benchmark are written as learned capabilities, merged by name: a user's choice stays. From notes (`learn --file`) benchmark is written only when the notes name a provider.
- `learn-category` (CLI) or the button on the report screen (GUI); both run `learn_category`.
- One strong-model call, grounded by web search when the `claude` CLI is present.
- Official store prices are checked on real pages and kept as brand price floors.
- Merged into the local store under the category name (other keys of the record stay); step 6 finds it next time.
- `learn --file` merges with the category's own record only, never a parent's or a related one. The notes only add: a brand the record has keeps its tier, price floor, official sellers and store (notes seldom rate a brand, the extractor would guess); only a brand the notes judge themselves ("X is solid", `rated_brands` in the answer) takes the notes' tier; brands and aliases match whatever the case, under the first spelling, and model entries take the book's spelling; a model matches whatever the case and brand prefix ("CDWC421BE-i" is "Comfee CDWC421BE-i"), the fuller name stays and the aliases and codes join. The extraction prompt says a shop or marketplace that sells the goods is no official seller or store.
- Automatic runs go through `services/auto_learn.auto_learn` (mark started, `learn_category`, mark done; a failure is marked, logged, returned as `False`). `should_auto_learn` decides: no profile with books, intent `product`/`need`, the request uses the LLM (also when its parse fell back to the naive one), the `claude` CLI present, a product type of at most 60 letters/digits/spaces/hyphens, no `learning_started_at` mark younger than 15 minutes, no `learn_failed_at` younger than 24 hours, and fewer than `auto_learn_per_hour` (default 10; `BUYSMARTER_AUTO_LEARN_PER_HOUR=0` turns it off) starts in the last hour in this process. The search never waits for it.
- Who starts it: MCP after a `parse_with_llm=True` recommend (a background task; the report says to repeat in a few minutes); CLI before the search (`recommend(learn_first=True)` raises `NeedsLearning`) asks on a terminal "Категория «…» новая. Изучить её перед поиском?" (default yes; no searches now while the category learns in the background, then waits for it and asks "Повторить поиск?"; `--learn` learns without asking, off a terminal without it nothing waits), then searches again without the flag (`cli/learning`); API/worker only with `BUYSMARTER_AUTO_LEARN=true` and `use_llm=true`, after the job finishes, as the taskiq task `buysmarter.learn_category` (600 s limit, one Redis `SET NX` slot per category); the desktop app before the search (`gui/screens/search` → `gui/learning.learn_now`).
- Variant: extract the same knowledge from the user's own notes; notes with more than 10 list items go in chunks of 10, each headed by the notes' intro, merged in code.
Feeds: step 6, and through it steps 7, 8, 10, 13, 16, 17.
Module: `knowledge/generate`, `knowledge/store`, `services/official_stores`, `services/auto_learn`, `gui/learning`

### Price tracking

`refresh` re-collects every tracked category with its brand book (no LLM, no budget) and reports the biggest price drops.
It runs all sources without category knowledge, ranking or LLM.
`history` shows one product's stored snapshots.
Feeds: step 11.
Module: `services/price_tracking`

### Catalog walk (gift showcase)

Collects the popular cards of Kaspi's catalog sections under a price cap; no request and no search phrase stand behind it, nothing is ranked. Entry: `buysmarter gifts`; the showcase and the gift marks also on the app's «Подарки» screen.
- Tree: `gifts sections` reads the stored tree of catalog sections; when none is stored (or on `--refresh`) it asks Kaspi once for the top sections and once per top section (each answer's `treeCategory` goes two levels down), about 22 requests. Three levels are stored with the count of goods under the price bucket «до 10 000 т». A repeated read updates titles, places and counts and keeps both priorities and the time of the last walk.
- Priority: every section has an automatic priority and may have the user's own (`gifts sections set <раздел> <0-3|auto>`). The user's value on a section also covers the sections under it that have none of their own. The automatic one starts at 2 (Автозапчасти, Автохимия и автокосметика, Защита и внешний тюнинг and everything under them at 0), then Jev sets it: right after the tree is read from Kaspi and on `gifts rate`.
- Jev on sections: one Score question per section (the section's title and the chain of titles above it), 50 a request: how fit the section's goods are to be given, level 0 to 3. Under 1.5 → priority 1, from 1.5 → 2, from 2.5 → 3; never 0. The sections at 0 by default are not asked about; the user's value is never written. Jev is away (no OmniRoute key, an error): the sections it did not answer for keep the priority they had, and it is not asked again in that run.
- Plan: a section holding more goods than the threshold (50 000, `--threshold`) gives way to its subsections; the third level is walked whatever its size; priority 0 leaves a section out. Sections go from priority 3 down.
- Walk: `gifts collect [раздел]` asks 2 / 5 / 20 pages of 12 cards for priority 1 / 2 / 3, in Kaspi's "popular" order, through `pl/results` on the Kaspi client's paced HTTP (`pl/filters`, the search endpoint, answers 400 from the third page on). Only the answer's own cards are read, not `promotedCards`. A page shorter than 12 ends the section. A card dearer than `--cap` (default and maximum 10 000 ₸) is not stored.
- Ozon sections: `gifts sections add <ozon.kz link>` stores a category or search link (its filters, price range included; the site's paging dropped) as a section of priority 2 with no tree above it, named by the page heading or the search phrase and the price range («Ozon: Электроника, 3–5 000 ₸»); a link with no cards on its page, a product link or another site is refused. `gifts collect` walks Kaspi's plan first, then the due Ozon sections in the same priority scale (2 / 5 / 20 answers); a named Ozon section is walked alone. Ozon's browser (`OzonBrowser`, composer-api) starts only when an Ozon section is due. One answer holds 8 cards (36 when the link sorts by price, which loses the popular order); `page=N` jumps a whole site page and skips cards, so the walk follows each answer's `nextPage` (the first answer's `infiniteVirtualPaginator`), 2–4 s apart, until the answers end. No price cap and no Jev for the section itself: the link's own filters decide. A block, an anti-bot page, a non-JSON answer, a first answer that is no page (no widgets, no heading), a dropped connection or no browser stops the walk at that section like a Kaspi refusal. Ozon photos come from its CDN (ir.ozone.ru) without a browser, named `ozon-<sku>`. Screen: «Добавить раздел Ozon» under «Разделы каталога» does the same as `gifts sections add` (`cli.add_ozon`).
- Picked Ozon products: `gifts import <file>` reads every Ozon product link in any text (ozon.kz, ozon.ru or ozon.com: the sku is the same), once each, opens each product page on ozon.kz (`/product/<sku>/`, 2–4 s apart) and stores it as a card with gift mark 3 in the section «Ozon: отобрано вручную» (priority 0, never walked, even at a priority the user gives it). A product not on sale is skipped and named; a page with no product heading, a block or no browser stops the import, the cards stored so far stay. Screen: «Товары из файла…» beside «Добавить», a file picker, the same lines (`ozon_walk.import_products`, `cli.import_lines`).
- Stored per card: the product, a price snapshot, the section, the place in the popular order, the delivery term, all photo links. Gift appeal and the gift mark of a card seen before stay.
- Gift appeal: after a section's pages Jev answers one Noul per card of the section that has none yet (by the title, 50 a request): would it make a gift. Without Jev the walk goes on, those cards stay without gift appeal, in the popular order, and `gifts collect` says how many; Jev is not asked again in that walk. `gifts rate` asks about them later.
- Gift taste: free text of what the user likes to give and what not (`gifts taste "<текст>"`, `--clear`; stored with the preferences). When set, it goes with every section and card question to Jev: Jev judges for the user, not for most people. Saving it asks Jev again about every section and every card, the ones that have gift appeal too; gift marks are not touched.
- Fresh: a section walked in the last 7 days is not asked again. The section keeps the time its last finished walk began; a card of the section collected before that was not in it.
- Kaspi refuses (429, 5xx, any HTTP or network failure) or answers 200 with something the walk cannot read (not JSON, no list of cards, a tree without sections): the walk stops at that section and says so (exit code 1); what is stored stays, and the next run goes on from the same section because the ones before it are fresh.
- Showcase: `gifts list` shows the stored cards, the highest gift appeal first, the cards without one last, in the popular order. A section shows one card of a kind (`showcase.kind`: the title's first words up to the noun, «худи», «набор кружек»), the one with the highest gift appeal, with «ещё N похожих»; `--similar` shows every card, and the shortlist (`--mark 1` and up) always does. A section of priority 0 (its own or from above; a walk leaves it out) is hidden, its cards too, except on the shortlist, when `--section` picks it, and for «Ozon: отобрано вручную». Filters: `--cap` (price), `--section` (the section and the ones under it; a card belongs to the section that was walked, so a subsection of a walked section holds none), `--mark N` (gift mark N and up), `--unmarked`; pages of 30 (`--limit`, `--page`). A row has the card's number, the day its price was last read, and the delivery: the term the walk saw, or the date a refresh read.
- Gift mark: `gifts mark <numbers> <0-3>` writes the user's mark on the cards named by number, comma-separated; an unknown number writes none. A walk never changes a mark. The shortlist is the cards marked 1 or more.
- Seen page: a page the user turns is seen, and its cards without a gift mark get 0; a mark already given stays. When the page shows one card of a kind (no `--similar`), an unmarked card stands for its kind: the unmarked cards of its kind in its section («ещё N похожих») get 0 with it, except those over the page's price cap, which that count left out; a card the user marked leaves its kind unmarked. CLI: `gifts list --seen` writes the zeros right after it prints the page (with `--unmarked` the next cards then come to the same page). Screen: «Дальше» (or the space key) writes them for the page it leaves; «Назад» (or Backspace) writes nothing; turning the last page keeps it on screen with its zeros.
- Screen «Подарки»: the same showcase as tiles, 30 a page, in as many columns as fit: photo, price, gift mark, title, section and delivery. Filters as `gifts list`: section (a field with the tree's paths), price cap, gift mark (all, without a mark, from 0 to 3), «Похожие» (`--similar`). Keys on the current tile: 0-3 give the gift mark, arrows pick, Enter (or a double click) opens the card at Kaspi. A card that leaves the filter after its mark makes the next page start that much earlier. Marks and page turns reach the store in the order of the key presses.
- Screen, under the showcase: three cards with the same work as the commands, their lines taken from the CLI, with the screen's own buttons named where the CLI names a command. «Шорт-лист»: «Обновить цены» (`gifts refresh`) and «Выгрузить…» (`gifts export` into a picked folder; a checkbox stands for `--no-refresh`). «Сбор»: «Собрать» walks the plan from the chosen priority up (`collect --priority`), «Только выбранный раздел» walks the section picked in the tree, «Прочитать разделы» reads the tree from Kaspi (`sections --refresh` once a tree is stored), «Оценить заново» is `gifts rate`; «Вкус»: the taste field, «Сохранить и оценить заново» is `gifts taste`; a walk shows how many of its sections are done and the last one's line. «Отмена» stops the job after the request under way: what is stored stays. «Разделы каталога»: the tree with the columns of `gifts sections`, top sections shut; keys 0-3 or the field give the picked section the user's priority (`sections set`), «автоматический» takes it back. One of these jobs runs at a time: while one runs, the buttons of the others are off. The price cap and the descent threshold are the defaults; `--cap` and `--threshold` are the CLI's only.
- Same elsewhere: `gifts same <номер>` opens the card's title as a search on the other sites — Kaspi, Ozon (the configured site, ozon.kz: ozon.ru answers the Ozon source 403) and WB, the card's own site left out — in the user's browser and prints the links; an unknown number exits 1. Screen: K, O and W (Л, Щ and Ц on the Russian layout) on the current tile; the key of the card's own site does nothing. A tile names its site (Kaspi or Ozon) beside the price. Nothing is fetched by the app: the user's own browser asks the sites, so no bot traffic reaches WB.
- Photos: only the screen shows them. A card's first photo is downloaded when the card is first shown (and for the page after it, ahead), one at a time through the Kaspi client's paced HTTP, and stays on disk in `gift-photos` of the app's data folder (`BUYSMARTER_GIFT_PHOTOS_DIR`), so a card seen once keeps its picture. A photo the site no longer has (404) is skipped. Kaspi refuses, the network fails or the answer is not a picture (an anti-bot page, an empty body): nothing of it is kept, and the rest stay without a picture until the page is shown again.
- Shortlist refresh: `gifts refresh` asks Kaspi for the sellers of every Kaspi card of the shortlist, one request a card at the client's pace, then Ozon for the product page of every Ozon card (`OzonSource(delivery=True).offers`: one offer, the buy-box price, and for a card on sale the date of its earliest delivery way from the `webDelivery` widget, one more request; the browser starts only when the shortlist holds an Ozon card); each site's cards checked longest ago first. It stores the cheapest seller's price, delivery term and delivery date with a price snapshot, and lists the cards whose price or delivery date changed, that nobody sells any more, or that are sold again. No sellers (or 404; for Ozon no price or not available): the card goes out of stock and keeps its price; a walk that meets it again puts it back. Kaspi refuses or answers without a list of sellers, Ozon blocks, answers with no product page (no heading) or drops the connection, or there is no browser for it: the refresh stops (exit code 1), what it checked stays, the next one begins with the rest.
- Export: `gifts export [--out <папка>]` runs the refresh first (`--no-refresh` skips it; a refresh Kaspi stopped does not stop the export), then writes `gifts-shortlist-<date>.csv` and `.md` with the shortlist, the highest gift mark first: title, price, link, gift mark, the day the price was read, delivery. An empty shortlist writes no file (exit code 1).
- Every Ozon request of the showcase (`collect`, `import`, `refresh`) goes through `ozon_walk.ShowcaseOzon`: a saved session Ozon rejects (`OzonSessionExpired`) is renamed to `*.expired` and the page is asked again without it on the bundled Chromium, as the search does; with only Chrome installed the work stops.
Feeds: nothing in the ranked answer; the price snapshots show in `history`.
Module: `services/catalog_walk`, `services/ozon_walk`, `services/showcase`, `llm/gift_appeal`, `cli/gifts`, `gui/screens/gifts`, `gui/screens/gift_panels`, `db/repo`

### Doctor

Checks the environment: LLM route, browser for Ozon, store, sources, the clothing-style module (the `style` extra installed? its model downloaded? — about 300 MB on first use, pinned and checked by SHA-256, `style/weights`).
Module: `services/doctor`

### Updates

`update` (CLI) and «О программе» (GUI) check GitHub and take what is newer, on one of two update channels: `code` (every commit on main) or `releases` (tagged releases). Settings live in `~/.config/buysmarter/update.json` (`BUYSMARTER_UPDATE_FILE`).
- A git checkout (`uv run` from a clone, the default channel `code`): `git fetch`, then `git merge --ff-only` to `origin/main` or to the release tag. Held, with the reason shown, on a branch other than main, with uncommitted changes, or with unpushed commits.
- A `uv tool` install (install.sh, default `releases`): `uv tool install --reinstall` with install.sh's spec (the release wheel, or main's tarball at the commit; that commit is saved, since the version number does not move). On Windows, or without `uv` on PATH, it only says to re-run the installer.
- The frozen desktop build and a pip install: releases only, and only a link to the release page.
- The GUI checks 5 s after start and every 6 hours when auto-update is on, and applies what it finds; the new code runs after «Перезапустить» (a checkout restarts through `uv run`, which syncs new dependencies). Without the network it says so and changes nothing.
Module: `services/update`, `cli/update`, `gui/screens/about`

## Known gaps

Short list; details and fixes are in the plan (number in brackets).
- Dedupe overlap is asymmetric (shared tokens / the smaller set): Jaccard splits real duplicates and breaks OLX (#13).
- Capabilities are switched on by stored profiles, the Jev classifier on the first sight of a product type (`ensure_profile`) and fallback rules. `recommend()` never learns a category itself; entry points may start learning after the report (Learning a category). Findings #1 and #2 are fixed.
- Without an LLM there is no intent detection: only an unreadable query and capabilities ask, so a keyless or opted-out run searches "подарок для мамы" as it is (phase 2).
