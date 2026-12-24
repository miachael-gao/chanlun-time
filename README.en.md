[中文版 / Chinese](./README.md)

# chanlun-time

> Chanlun structure plus time-cycle resonance, as a local research workbench.

This repository is derived from [chanlun-trading-system](https://github.com/noahnan-max/chanlun-trading-system). It keeps the original Chanlun structure engine and visual workbench, and adds time-cycle resonance (the digital layer), free quote sources, watchlist scanning, and task-based screening. Since 2026-12-24 all code, including what used to live in `private_ext/`, is public in this repository.

> ⚠️ **For technical research and study only. Not investment advice. No buy/sell instructions. No return guarantee.** Chanlun has subjectivity and failure risk. You are responsible for your own gains and losses.

## What is inside

| Module | Entry point | Notes |
|---|---|---|
| Structure engine | `src/chanlun_visual/engine.py` | inclusion → fractal → stroke → segment → center → divergence → candidate buy/sell points; every object carries confirmation time, availability time, definition mode, and approximation loss |
| Digital layer | `src/chanlun_visual/digital_api.py`, `private_ext/p21_engine/` | six-direction cycle anchoring, anchor-1 and anchor-2, six-way angle and `dev` tolerance, five gates, resonance points |
| Visual workbench | `src/chanlun_visual/static/`, `ui/` | K-line annotations, layer toggles, point-in-time replay, `execution_allowed=false` locked globally |
| Quotes | `src/chanlun_visual/providers.py` | Baostock (long history), Tencent (intraday), Eastmoney MCP (credit based), unadjusted by default |
| Screening | `private_ext/screener_v792.py`, `src/chanlun_visual/public_screener.py` | two separate rule sets: v7.92 and public-structure-1 |
| Scan tasks | `private_ext/screen_tasks.py`, `market_scope.py` | asynchronous batch runs by scope, board and window, with result cache and cross-day endpoint reuse |
| Pages | `src/chanlun_visual/static/pages/` | home, stock detail, digital view, result page (prebuilt static assets) |

## Screens

Three screenshots from the running workbench, using a historical snapshot after the 2026-11-28 close.

**Chart research**: strokes, segments and centers drawn over the candles, with structure evidence and gate status on the right.

![Chart research](./docs/screenshots/chart-research.png)

**Screening result**: the candidate list after three-level resonance, with direction, window, buy-point type and resonance count.

![Screening result](./docs/screenshots/screening-result.png)

**Structure breakdown**: one symbol's center structure, buy/sell point types and level resonance.

![Structure breakdown](./docs/screenshots/structure-detail.png)

## Development history

Written in the order things actually happened, including the parts that broke.

### 1. Fix the structure contract before discussing signals

The upstream already had a structure pipeline. The first job here was pinning the contract: every fractal, stroke, segment, center and divergence object carries **confirmation time** and **availability time**, plus an explicit **definition mode** (strict or research_proxy) and its **approximation loss**. Any later change then has to answer two questions: at which bar does the conclusion actually become usable, and how far does it deviate from the original definition.

The structure layer is split by responsibility. `structure_parent.py` only assembles parent facts (segment-level center sequence, segment-level divergence points, stroke-level divergence tiers) and makes no judgement. `structure_score.py` only scores (nested levels 45, divergence 35, buy/sell point 20) and never vetoes or ranks. `signal_tiers.py` is the single source of truth for buy/sell point tiers (strict, weak, none), so modules are not allowed to keep private copies. The data quality gate `DataQualityError` sits at the front: missing data is rejected instead of being padded with broken bars.

### 2. Reconcile stroke by stroke with the formula and the DLL

Internal self-consistency in Python is not verification. The method used here is to re-implement the formulas actually used on the trading terminal as testable Python functions: `p21_engine/sim_fml_v792.py` (v7.92 formula replica), `chan_bi_fml.py` (strokes), `fml_segshadow.py` (segment shadow), `struct_pool.py` (endpoint pool). The same bars are fed to both the formula replica and the workbench engine, then strokes, segments and endpoints are compared one by one. Any mismatch is located to a specific bar index and classified as an implementation difference or a definition difference.

The same comparison discipline was later applied to the DLL side: stroke sequences exported from the terminal DLL were checked against workbench strokes, mismatches listed per stroke and attributed to inclusion handling, high/low preference, or old-versus-new stroke definition. The baseline set grows with every definition upgrade, so a fix in one place cannot silently shift results elsewhere.

### 3. Unify quotes, decide the adjustment basis first

Screening results are sensitive to price adjustment. The basis here is fixed to **unadjusted by default**, matching historical v7.92 results; forward adjustment is used only when the caller asks for it explicitly. Quote adapters are unified: Baostock for long daily history and 5/15/30/60 minute bars, Tencent public quotes for roughly six years of daily data and 60/30/5 minute bars with no key, Eastmoney MCP on a credit basis with automatic fallback when quota runs out. Every response carries a `source` field stating the source actually used, with no silent substitution.

### 4. Three rounds of workbench iteration

Frontend work went in three rounds. The first built the K-line canvas and layer toggles. The second added point-in-time replay and early rendering (skeleton first, data second, so long tasks do not show a blank page). The third was review and repair: annotation misalignment, empty states, mobile layout. All pages share one hard line: `execution_allowed=false`. The UI has no order entry, connects to no broker, and uploads no user data.

### 5. Digital layer: from shape to time window

Classical Chan theory defines structure by shape: fractals, strokes, segments, and centers describe what the chart looks like. Trend and consolidation are two core states in the theory, but the original system gives no computable numeric definition at the underlying level, so the judgement depends on reading the chart and on experience.

The digital layer is an initial attempt at that gap: structure objects are converted into fixed numeric coordinates, so trend and consolidation can be recomputed from numbers instead of being judged by eye. This is one step toward unifying the structural layer; it does not yet cover every ambiguous case in the original system.

The digital layer answers a different question: within which time window does a given structure still hold. `p21_engine` is split by responsibility: `lf6_core.py` for six-direction cycle math, `time_contract.py` for the time axis and availability, `num_evid.py` for the numeric evidence chain, `nest_detect.py` for nested ranges, `bs_points.py` for candidate buy/sell points. Every decision carries a tolerance and a gate: six-way angle deviation is limited per chain, the five gates are checked one by one, and if any of them fails the whole signal is voided or marked expired. There is no partial pass.

The layer has its own entry (`digital_api.py`) and contract (`digital_contract.py`) so the frontend and backend parse the same fixed field set.

### 6. Screening as tasks

Screening started as a synchronous endpoint, and a few thousand symbols in one request would time out. It became task based: `screen_tasks.py` creates tasks and owns state transitions, `market_scope.py` resolves symbols by market and board (Shanghai A, Shenzhen A, ChiNext, STAR, former SME), `ranking_pool.py` and `resonance.py` handle ranking and resonance merging. Caching has three layers: `struct_cache.py` for structure layers, `screen_fast_cache.py` for the fast path, `screen_result_cache.py` for whole batches, with cross-day reuse of endpoint pools so history is not recomputed every day.

One real defect is recorded here for the record: with a single-symbol pool, `scan_stream` skipped the multiprocess branch while `workers` stayed at its default of 4, and the single-process loop is gated on `workers <= 1`. The loop therefore iterated an empty list and returned zero rows silently, which looks exactly like "nothing hit today". The fix resets `workers` to 1 in the `else` branch and adds an offline regression test that locks the path.

### 7. Going public

On 2026-12-24 the decision was to publish everything: `private_ext/` moved into the repository in full, paths were rewritten to relative paths or environment variables, and no accounts, keys or machine-specific directories ship with it. The license changed to Business Source License 1.1, which permits research, evaluation, testing and non-production use, and requires a written license for production or commercial use. Publishing an algorithm cannot be undone, so commercial protection now sits in the distribution form (private wheels, DLL registration codes and trial periods), not in keeping source hidden.

## Quick start

```bash
git clone https://github.com/miachael-gao/chanlun-time.git
cd chanlun-time
pip install -e .
chanlun-visual doctor --json      # environment self-check
chanlun-visual                    # starts the workbench on 127.0.0.1:8791
```

Open <http://127.0.0.1:8791>. You can also run the API directly:

```bash
uvicorn chanlun_visual.api:app --host 127.0.0.1 --port 8791
```

The quote cache defaults to `data/` inside the repository; `CHANLUN_DATA_DIR` points it elsewhere. Without a local quote cache you can still exercise the generic Chanlun analysis with CSV input or the bundled sample.

## Quote sources

| Source | Cost | Adjustment | Daily history | Intraday | Notes |
|---|---|---|---|---|---|
| Baostock | free | forward / none | from 2005 | 5/15/30/60 min | default; 5-minute bars are fetched day by day and are slow |
| Tencent public | free | forward / none | about 6 years, pageable by year | 60/30/5 min | no key required |
| Eastmoney MCP | credits | forward | long | unsupported | requires `EM_API_KEY`, falls back automatically when quota runs out |

Basis: **unadjusted by default**, consistent with v7.92 screening. `/api/quote?source=baostock|tencent|eastmoney` selects a source explicitly, and the response `source` field reports what was actually used.

## Two screening rule sets

On startup the service tries to load `private_ext/`: first from `CHANLUN_PRIVATE_EXT`, then from `private_ext/` in the repository root. This repository contains that directory, so v7.92 is the default.

| Rule set | Loaded when | Engine id | Criteria |
|---|---|---|---|
| v7.92 | `private_ext/screener_v792.py` imports | `v7.92` | structure layers + digital layer + three buy/sell point classes + nested ranges, full chain |
| public-structure-1 | fallback when the private layer is missing | `public-structure-1` | public structure layers only: center breakout, segment turn, divergence, union of the three |

The two rule sets use **different criteria and are not reconcilable**. A symbol hitting on one side and not the other is normal, not a bug; the `engine_version` field tells you which one produced the result. The public fallback is [public_screener.py](src/chanlun_visual/public_screener.py), and its header states the three criteria and the disclosure.

## Layout

```
chanlun-time/
├── src/chanlun_visual/
│   ├── engine.py            # structure pipeline + data quality gate
│   ├── structure_parent.py  # parent fact assembly
│   ├── structure_score.py   # structure score (research proxy)
│   ├── signal_tiers.py      # buy/sell point tiers, single source of truth
│   ├── digital_api.py       # digital layer forwarder (returns None when private code is absent)
│   ├── digital_contract.py  # digital layer field contract
│   ├── public_screener.py   # public rule set, used when the private layer is absent
│   ├── providers.py         # Baostock / Tencent / Eastmoney adapters
│   ├── resonance.py         # multi-level alignment
│   ├── ranking_pool.py      # candidate ranking pool
│   ├── api.py               # FastAPI service
│   ├── private_loader.py    # private extension loader
│   └── static/              # prebuilt frontend assets
├── private_ext/
│   ├── p21/                 # digital layer integration
│   ├── p21_engine/          # digital algorithms (cycles, nesting, buy/sell points)
│   ├── v793_audit/          # definition audit scripts
│   ├── screener_v792.py     # v7.92 screener
│   ├── screen_tasks.py      # scan tasks
│   └── market_scope.py      # market and board symbol resolution
├── ui/                      # React + TypeScript + ECharts source
├── references/              # Chanlun rules, loaded on demand
├── tests/                   # data gates, no-future, public rule set, API
└── SKILL.md                 # AI Skill rules entry
```

## Tests

```powershell
$env:PYTHONPATH="<repo>\src"
python -m pytest tests -q
```

Results after the most recent change:

| Item | Result |
|---|---|
| `tests/test_public_screener.py` + `test_api.py` + `test_digital_contract.py` | all green |
| 300-symbol watchlist, v7.92, single as-of date | total 300, hits 152, stocks_hit 104, resonance_points 94, buy_type_available 74, errors 5 |
| Response fields from the same task | `rule_version=v7.92`, `scope=watchlist`, `combined_score` populated |
| `/api/health`, `/` (SPA shell) | 200 |

`errors=5` counts symbols whose data fetch failed. The task keeps going and reports the count instead of aborting the batch.

## Relation to upstream

- Structure engine, rule documents and the workbench skeleton come from chanlun-trading-system
- The structural-analysis layer (inclusion / fractal / stroke / segment / center / divergence / buy-sell points) builds on the MIT-licensed chan.py implementation; see `NOTICE`
- Added here: time-cycle resonance, free quote adapters with an unadjusted basis, task-based screening with three cache layers, and the public fallback screener
- Upstream updates can be merged with `git pull upstream main`

## License

Released under the **Business Source License 1.1 (BSL 1.1)**; full text in `LICENSE`.

- Permitted: copying, modifying, creating derivative works, redistribution, and non-production use for research, evaluation, testing and development.
- Requires a license: any production or commercial use needs a separate written commercial license.
- Change Date: 2030-12-24, after which this repository is licensed under Apache License 2.0.
- Exception: portions derived from chan.py (MIT, Copyright (c) 2022 Memos) remain under MIT and are not restricted by BSL 1.1; see `NOTICE`.

BSL 1.1 is not an OSI-approved open source license; it is a source-available license. Code already published will not be withdrawn. Commercial protection moves to the distribution form: private wheel channel, DLL registration codes and trial periods.

## Supporting this project

The workbench, the digital layer and the TDX formulas are free to download, and the code can be read and modified. If this project helps or inspires you, you are welcome to buy me a cup of milk tea.

- A tip is voluntary support. It unlocks no license and changes no functional limit.
- Commercial use still requires a written license under the terms of this repository. A tip is not a license.
- For a formal license of the TDX formula edition, see [`tdx/`](./tdx/): one-time fee of CNY 49.88, valid permanently.

Scan with WeChat if you would like to buy me a milk tea:

<img src="./docs/donation.png" width="240" alt="Donation QR">

## Security and data boundaries

- No quote accounts, API keys or machine-specific absolute paths are shipped; the Eastmoney key is read from `EM_API_KEY`
- The service binds to 127.0.0.1 by default, exposes nothing publicly, collects no user data and places no orders
- Scan results and quote caches are written to `data/`, which is excluded in `.gitignore`
