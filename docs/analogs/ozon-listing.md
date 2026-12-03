# Ozon listing walkers: 7 repos vs our nextPage chain

Checked 2026-12-03 via `gh api` (no clones). Our method: headless Playwright passes Variti on the home page, then `page.goto` of `/api/composer-api.bx/page/json/v2?url=<path>`, 8 tiles per answer, follow `nextPage` (first answer: `infiniteVirtualPaginator`, later: root `nextPage`), 2-4 s pause.

## Verdict

1. **Page size trick (the only real find): `sorting=price` / `price_desc` / `discount` gives 36 tiles per answer instead of 8.** Default sort (`score`), `new`, `rating` give 8.
   - eduard256/shopper-mcp `src/marketplaces/ozon/docs/search.md:18`: "Page size: 8 for score/new/rating, 36 for price/price_desc/discount."
   - Independent confirmation in omkarcloud/ozon-scraper fixtures: `ozon/fixtures/category_smartfony_p1.json.gz` (default sort) has 8 tiles in `tileGridDesktop-...`; `category_smartfony_price_p2.json.gz` (`pageInfo.url` = `/category/smartfony-15502/?page=2&sorting=price`) has 36; `ozon/test_parsers.py:306` asserts 8, `:316` asserts 36. Its README says "8-36 products per page".
   - Sort values live in omkarcloud `ozon/refs.py:50-57` (`SORTS`), appended by `ozon/fetch.py:325-340` (`listing_path`): `sorting=<v>` only when not `score`.
   - Caveat: the sorting changes ranking, so for a "by relevance/priority" walk it is a different order. Not verified live on ozon.kz; our answers there may also differ. Test it: one request `...?text=Q&sorting=price` vs the chain.
2. **Page 2+ of a price-sorted listing is a full 36-tile answer** (fixture above; its `infiniteVirtualPaginator.nextPage` is `...?layout_page_index=2&page=3&paginator_token=...&search_page_state=...`, `size: "10"`). Page 1 of the same listing is where the 8-tile "first chunk" shows up. This probably explains our "`&page=N` skips cards": a whole site page is 36 tiles and the first answer only returns 8 of them, the rest come through `layout_page_index=2..`. A cheap check: with `sorting=price`, does `page=1` return 36 and `page=2` the next 36 with nothing skipped? Nobody in these repos documents that; unverified.
3. **No repo found a hidden param** (`layout_container=categorySearchMegapagination`, `tile_grid`, etc.): grep over omkarcloud/shopper/neosheps/Vladimir fetch code finds none. The only layout param used is `layout_page_index` (follow-up chunks, from `nextPage`) and `layout_container=pdpPage2column` for product pages (omkarcloud `ozon/fetch.py:68`).
4. **Without a browser: partly.** omkarcloud uses a browser only to mint the `abt_data` cookie, then plain `curl_cffi` (`impersonate="chrome"`) with that cookie + the browser's UA on a **sticky IP**, against `/api/entrypoint-api.bx/page/json/v2?url=` (`ozon/fetch.py:61,291-294`, `recipes/ozon.py:15-21`: "`abt_data` is the pass token (alone it makes curl pass every entrypoint-api call)"). TTL 12 h (`recipes/ozon.py:49`). So the real trick for blocks: mint cookie once in a browser, replay with curl_cffi; every page is then a plain GET, no `page.goto`, no in-page fetch. It is ozon.ru only; for ozon.kz, untested, host is hardcoded (see below).
5. **Anti-block versus our chain:** nothing better. omkarcloud has retries (3, backoff 2 s, `config.py`), exit screening and re-mint, no per-request pause. Vladimir-Human has a paced gap (`polite_wait`, `v_server.py:303-311`). neosheps has a 750 ms minimum gap (`src/config.ts:54`, `OZON_MCP_MIN_REQUEST_INTERVAL_MS`). Our 2-4 s pause is already more careful than all of them.

**Bottom line:** adopt only the sort trick (`sorting=price|price_desc|discount` -> 36 per answer, i.e. 4.5x fewer requests) if the order change is acceptable. `entrypoint-api` instead of `composer-api` is used by omkarcloud and shopper-mcp with the same widgets (`tileGridDesktop`, `infiniteVirtualPaginator.nextPage`, `pageInfo.url`); same 8-tile first answer, so no gain by itself. Our nextPage chain matches omkarcloud's `parsers.next_page_link` (`ozon/parsers.py:419-426`: `infiniteVirtualPaginator` then `paginator` then root `nextPage`). Nothing else beats it.

## Per repo

### 1. Vladimir-Human/ru-marketplace-mcp (MIT, 218 stars, last commit 2026-12-03)
- Buyer-side. `packages/ozon-connector/src/ozon_connector/server.py`.
- Endpoint: `composer-api.bx/page/json/v2?url=<quoted path>` (`:551`). Search allowlist keeps only `text` and `page` (`:359-373`); `page` 1..10 (`:1455`); no `sorting`, so 8 tiles/page; tiles read from `tileGridDesktop-*` widgets (`:1416`). Uses `page=N`, not the nextPage chain.
- Anti-bot: tier 1 `curl_cffi` impersonate chrome (`:332`, headers `:156-163` incl. `x-o3-app-name: dweb_client`) from a residential IP; tier 2 `fetch()` inside the user's Chrome over CDP (`:376-395`, `open_page("https://www.ozon.ru/")`, optional Windows OS identity `OZON_CHROME_COMPAT=windows`). `docs/ANTI_BOT.md:281-290`: datacenter IP gets an endless 307 `__rr=N` loop; TLS impersonation alone does not clear it; works from the user's own Chrome and home RU IP ("the address decides more than the browser", `:144`).
- ozon.ru only (`:551`, `:626` "URL must be on ozon.ru"). No kz.

### 2. ilyautov/marketplaces-mcp-ru (MIT, 66 stars, 2026-11-11)
- Seller-API tool (WB/Ozon/Yandex/Avito seller cabinets, "1022 methods", needs API keys). Not a buyer listing scraper. Stopped.

### 3. jlcglobal/jlc-global-ozon-auto-listing (NOASSERTION, non-commercial source-available, 116 stars, 2026-11-17)
- Seller tool: 1688 -> Ozon auto-listing (create products on Ozon). Not a buyer listing scraper. Stopped. (License forbids commercial use anyway.)

### 4. eduard256/shopper-mcp (MIT per `package.json`, no LICENSE file/API license, 100 stars, 2026-11-14)
- Buyer-side. `src/marketplaces/ozon/index.ts:5-6`: `https://www.ozon.ru` + `/api/entrypoint-api.bx/page/json/v2?url=`. The model passes a raw path + jq filter (`docs/search.md`), so paging = follow `nextPage` (`docs/search.md:6`: `next: (.nextPage // .widgets.infiniteVirtualPaginator.nextPage)`), same as ours.
- Page size 8 vs 36 by sort: `docs/search.md:18` (the find above). Filters/sort params documented at `docs/search.md:20-33`.
- Anti-bot: patchright (Playwright fork) `launchPersistentContext`, channel chromium, visible or headless, UA fixed from `HeadlessChrome` to `Chrome` and spoofed as macOS via CDP `Emulation.setUserAgentOverride` (`src/shared/browser.ts:32-70`). Requests run as in-page `fetch(..., {credentials:'include'})` (`src/shared/fetch-in-page.ts:12-16`), which you report as blocked on ozon.kz. Detects captcha/challenge/`incidentId` bodies and tells the user to solve in the visible browser (`index.ts` `detectBlock`). Optional login for fewer captchas.
- ozon.ru only (`index.ts:14`).

### 5. neosheps/ozon-shopping-mcp (MIT, 17 stars, 2026-09-04)
- Buyer-side. `src/browser-session.ts:11`: `composer-api.bx/page/json/v2?url=`; one page per call, no paging (`src/ozon-client.ts:61-76` builds `/search/?text&from_global=true&sorting&currency_price`, so sort/price work, no page/nextPage).
- Anti-bot: user runs `setup` once in a visible real Chrome (`playwright`, channel chrome/msedge), saves state + UA; later headless Chrome with that state and `page.evaluate(fetch)` (`:240-262`), 750 ms min gap, idle shutdown. 307/401/403 -> "run setup again".
- ozon.ru only (`ozon-client.ts:38`).

### 6. msgcg/Market_Parser (no license, 3 stars, 2026-11-02)
- Django app, mostly DOM scraper. `app/parsing.py`: Selenium + `selenium_stealth` with fixed Linux UA (`:28-48`), cookie save/load to `ozon_cookies.json`, scrolls to the bottom with 1.9-2.5 s sleeps (`:528-540`), parses cards from the rendered HTML with BeautifulSoup, follows the "Дальше" link (`:636-641`) recursively. Composer-api is used only for product JSON (`:175`). Slowest and weakest. ozon.ru hardcoded (`:553,641`).

### 7. omkarcloud/ozon-scraper (MIT, 3 stars, 2026-11-17)
- Buyer-side, most complete. Endpoint `entrypoint-api.bx/page/json/v2?url=` (`ozon/fetch.py:61`). Paging: `page=N` param (`listing_path`, `:325-340`) and the nextPage link helper (`ozon/parsers.py:419-426`); API returns `has_next`. Cards per answer 8 (default sort) or 36 (price/price_desc/discount sort), see verdict.
- Anti-bot: cookie mint in a real Chrome via patchright (`recipes/ozon.py`: headless False, blocks image/font/media/stylesheet, waits for `abt_data`, passes the JS proof-of-work "Antibot Challenge Page"; slider captcha and hard block are not solved, the exit IP is dropped), then `curl_cffi` impersonate chrome with that cookie + browser UA (`ozon/fetch.py:41,96-123`), `adult_user_birthdate=1990-01-01` cookie. Optional sticky proxy `OZON_PROXY`, `OZON_IDENTITIES` (`config.py`). Per-IP reputation decides challenge vs captcha vs block.
- ozon.ru: `SITE = "https://www.ozon.ru"` in `ozon/refs.py:31`; links from ozon.kz/by/uz are accepted but rewritten to www.ozon.ru (`refs.py:12-14`, `:34`). Not configurable to ozon.kz without editing SITE.

## Table

| repo | buyer listing | endpoint | paging | cards/answer | engine | kz | license / stars / last commit |
|---|---|---|---|---|---|---|---|
| Vladimir-Human | yes | composer-api | `page=1..10` | 8 | curl_cffi (home IP) then user's Chrome CDP fetch | no | MIT / 218 / 2026-12-03 |
| ilyautov | no (seller API) | - | - | - | - | - | MIT / 66 / 2026-11-11 |
| jlcglobal | no (seller 1688->Ozon) | - | - | - | - | - | non-commercial / 116 / 2026-11-17 |
| eduard256 | yes | entrypoint-api | nextPage | 8, or 36 with price/discount sort | patchright persistent, in-page fetch | no | MIT (package.json) / 100 / 2026-11-14 |
| neosheps | yes | composer-api | none | 8 | Playwright Chrome, saved state, in-page fetch | no | MIT / 17 / 2026-09-04 |
| msgcg | partly (DOM) | HTML | "Дальше" link | scroll | Selenium + stealth | no | none / 3 / 2026-11-02 |
| omkarcloud | yes | entrypoint-api | `page=N` + nextPage | 8, or 36 with price/discount sort | patchright cookie mint, then curl_cffi | no (www.ozon.ru) | MIT / 3 / 2026-11-17 |
