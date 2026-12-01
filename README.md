# Burgertone IMS

Sales reporting, demand forecasting and ingredient reordering for Burgertone,
built on the daily TouchBistro exports.

* **Sales**: daily and weekday sales, per-item tables, period-over-period
  changes, CSV export.
* **Forecast**: next 14 days per menu item with an 80% range, plus how accurate
  the model has actually been on each item.
* **Inventory**: on-hand stock from your counts, deliveries, waste and recipe
  usage, with order suggestions sized for lead time and a 95% service level.
* **Recipes**: menu item → ingredients, pre-filled with the real Burgertone
  menu (edit the quantities to match your kitchen).

## Run it

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python run.py
```

Open http://127.0.0.1:8000. With no exports in `data/reports/`, the app
generates **demo data** (clearly badged in the header) so you can click around.
The first start trains the model in the background (about 25 seconds). After
that it is cached until the data changes.

## Add your sales data

`data/reports/` holds one CSV per day (`2026-11-29.csv`). Keep it current with:

```bash
python -m scripts.touchbistro_scraper --yesterday --manual-login
```

(`pip install -r requirements-scraper.txt` first; `--manual-login` lets you
sign in yourself, or put your login in `.env`.) Then press **Refresh** in the app.

**Don't use the Sales Dashboard CSV export.** It only lists the top 20 menu
items per day, so 15-25% of units (the slower sellers) go missing every day.
That is what the old scraper saved to `gs://burgertone/reports/`. The scraper
now reads TouchBistro's *Sales by Menu Item* report, which has every item, and
checks each day against TouchBistro's own daily sales total. TouchBistro has
no report data for Burlington before Aug 24, 2022.

The parser also reads Sales Dashboard CSVs (`Upload CSV` in the app) and plain
`date,item_name,quantity,sales` tables. POS name variants (`Classic Burger
Combo 1`, `Rock Burger`, `JAZZ`) and non-items (`To Go`, gift cards) are handled
by `data/item_aliases.json`: exact, case-insensitive, `null` to drop a name.

## Forecasting: what's used and why

The app backtests several methods on **your own history** and uses whichever
is most accurate. It trains on data up to a cutoff, forecasts the next 14
days, compares with what really sold, and repeats from 6 cutoffs. Nothing
from the test days is visible during training.

| Method | What it is |
| --- | --- |
| Same weekday last week | The baseline everything has to beat |
| 4-week weekday average | The usual restaurant rule of thumb |
| **Gradient-boosted trees** | One model across all items (scikit-learn HistGradientBoosting, the LightGBM algorithm), Poisson loss for counts |
| Ensemble | Average of the two above |

Why gradient boosting replaced the per-item random forest:

* **One model for all items.** Slow sellers learn weekday, holiday and
  seasonal patterns from busy ones. This global-model approach won the M5
  retail forecasting competition.
* **Count-aware.** Poisson loss handles small integers and zero days properly.
* **Direct multi-day forecasts.** Each of the next 14 days is predicted from
  information available today, with no frozen inputs and no recursion.
* **Calendar aware.** It uses Ontario holidays, same time last year, and
  restaurant-wide trends.

Benchmark on Burgertone Burlington's real TouchBistro data, Aug 2022 to Nov
2026 (`python -m scripts.compare_models`: 6 folds × 14 days, Sep 2 to Nov 29,
2026, 3,108 item-days). Error is WAPE: units missed ÷ units sold. Lower is
better.

| Method | Error | Bias | Avg miss (units) |
| --- | ---: | ---: | ---: |
| **Gradient-boosted trees (in use)** | **55.8%** | +2.1% | 1.24 |
| Holt-Winters (statsmodels) | 56.7% | −0.2% | 1.27 |
| Ensemble | 56.8% | +1.1% | 1.27 |
| 4-week weekday average | 60.3% | +0.1% | 1.34 |
| Same weekday last week | 70.4% | −0.6% | 1.57 |
| Old random forest | 77.2% | +32.1% | 1.72 |

The old random forest did worse than copying last week and over-forecast by
32%. Item-day error looks high because most items sell a few a day (a miss of 1
on an item selling 2 a day is 50%). Ordering uses summed ingredient usage over
several days, which is far steadier: on demo data it is about 10-15%.

### What was wrong with the old version

* The dashboard's R² was `Math.random()` (0.705 hard-coded for Classic).
* Training features (7/30-day averages) included the day being predicted, and
  rows were shuffled before testing, so the scores were meaningless. On real
  data its reported item R² of 0.13 is −0.45 on future days.
* Days an item sold zero were missing, so every average was inflated (the old
  RF over-forecasts by 32% on real data) and "last week" meant "7 rows ago".
* The scraper saved the Sales Dashboard export, which drops everything past
  the top 20 items each day.
* All 7 forecast days got identical inputs apart from the weekday.
* Name matching used partial regexes: anything containing "classic" was
  counted as a Classic burger.
* Historical charts used "last N rows", not "last N days".
* AI insights called OpenAI `o1-preview`, which has been retired. The new
  insights are plain calculations from the data.

## Layout

```
app/
  data/          TouchBistro parser, aliases, daily sales panel, demo generator
  forecasting/   leak-free features, candidate models, backtest + selection
  reporting.py   sales reports
  inventory.py   SQLite ingredients/recipes/stock ledger + reorder planning
  insights.py    plain-language insights
  api/routes.py  JSON API (/api/...)
web/             dashboard (plain JS + Chart.js, no build step)
scripts/         compare_models.py, touchbistro_scraper.py
tests/           pytest suite
```

## Settings (`.env`)

| Variable | Default | |
| --- | --- | --- |
| `REPORTS_DIR` | `data/reports` | Where daily exports live |
| `ALLOW_DEMO` | `1` | Generate demo data when there are no exports |
| `GCS_BUCKET`, `GCS_PREFIX` | none, `reports/` | Sync exports from Cloud Storage |
| `HOLIDAY_COUNTRY`, `HOLIDAY_SUBDIV` | `CA`, `ON` | Holiday calendar |
| `FORECAST_HORIZON` | `14` | Days ahead |
| `BACKTEST_FOLDS` | `6` | Backtest cutoffs |
| `SERVICE_LEVEL` | `0.95` | Chance of not running out before the next delivery |
| `DB_PATH` | `data/burgertone.db` | Ingredient/recipe/stock database |

Run the tests with `.venv/bin/python -m pytest`.
