# trading-brief-feed

## goldmap: gold and NQ options checklist and dealer map

`goldmap.py` reads the gold options CSVs you download from Barchart and prints:

- **One strike, one level**: the strike that passes your checklist, and its XAUUSD level with entry, stop loss (10) and target (15)
- **The dealer map**: your six levels, from open interest
- **A chart** (PNG) and rows for your journal (`output/journal.csv`, `output/dealer_maps.csv`)
- Optionally, a **NinjaTrader 8 order file** (Sim101 only)

The strike comes from **Barchart's own Greeks** (your book's method). The
Options Prices file (bid/ask) gives the exact futures price, so the gap is
measured, not guessed, and its open interest builds the dealer map.
Free: Python plus, for the chart, matplotlib.

### Setup on Windows (once)

1. Install Python from https://www.python.org/downloads/ and tick **"Add python.exe to PATH"**.
2. Download this repository (green **Code** button, **Download ZIP**) and unzip it, e.g. to `Documents\goldmap`.
3. Open that folder, click the address bar, type `cmd`, press Enter, then run:
   `pip install -r requirements.txt`

### Each session (London ~4:20pm Perth, NY ~9:40pm Perth)

1. On Barchart, gold options (GC), nearest weekly expiring **after today**, download both:
   - **Volatility & Greeks** (picks the strike)
   - **Options Prices** in the **Stacked** view, with **Bid** and **Ask** columns (gap + dealer map)
   - optionally today's expiry Options Prices too (adds its open interest to the map)
2. Double-click **run.bat** and type the XAUUSD price FastBull shows (or press Enter to skip).
3. Read the result. Your files are in the `output` folder.

The script only reads `gc*.csv` files saved to Downloads in the last 4 hours.

### The rules it applies

Using Barchart's IV, delta, gamma and IV skew:

1. Remove: IV 0, IV under 10%, last trade more than 3 hours before the download time.
2. IV skew positive for Buying (Call side), negative for Selling (Put side).
3. Delta above 0.5 (calls) or below -0.5 (puts).
4. Highest gamma wins: one strike.
5. Level = strike - gap. Gap = futures (from call/put bid/ask) - XAUUSD.

**Reversal vs Break Out (intraday only):**

| | Reversal | Break Out |
|---|---|---|
| Book | Gamma high, Theta high (-ve), Vega low, Low IV | Gamma low, Theta high (-ve), Vega high, High IV |
| How it is judged | ATM IV below your 20-day median | ATM IV above your 20-day median; "gamma low" = the level being broken has little open interest |
| Order | **Limit** at strike - gap (waits for price to come back) | **Stop entry** through the dealer map: Buying = buy stop at level 2 (Dealer Reclaim Gate), Selling = sell stop at level 5 (Primary Hedge Wall) |
| Stop / target | 10 / 15 | 10 back inside the level / 15 |

Until 5 days of IV history exist the setup is "Unknown" and the script shows the Reversal (limit) plan.

Without a Greeks file the script falls back to its own Greeks, but then the
skew test passes on both sides almost every time, so expect "mixed signal".
Without an Options Prices file the futures price is a rough estimate and
there is no dealer map.

Low IV / High IV (Reversal / Break Out) is judged against your own ATM IV
history once 5 days are saved in `output/iv_history.csv`. Until then the setup
shows "Unknown"; use `--setup Reversal` or `--setup "Break Out"` to set it.

### ES (S&P 500 futures options) - the second test from 28 Dec 2026

Same two Barchart views for **ESH27 options** (nearest expiry after today). ES is
plotted on Tradovate futures (MESH7), so the level is the strike itself: no gap.
Run `run.bat` and type **E**. Stop 15 / target 22.5 points (about the same 0.2%
move as NQ's 60 / 90). MES is $5 a point, so a 15-point stop is about $75.

### NQ (Nasdaq-100 futures options)

Same two Barchart views for **NQ options** (nearest expiry after today). NQ is
traded as futures on Tradovate, so the level is the strike itself: no gap and no
broker price needed. Run `run.bat` and type **N**. NQ uses stop 60 / target 90
points (scaled up from gold's 10 / 15). Trade **MNQ** (micro, $2 a point), so a
60-point stop risks about $120; a full NQ contract would risk about $1,200.
Results go to `output/nq`, gold to `output/gold`.

### Optional extras

- **Automatic spot price**: get a free key at twelvedata.com and run
  `setx TWELVEDATA_API_KEY yourkey` once. Then press Enter at the price prompt.
  (Typing the FastBull price is still more accurate.)
- **NinjaTrader 8 (simulation)**: create an ATM strategy template named `Gold10x15`
  (stop 100 ticks, target 150 ticks on MGC), enable *Tools > Options > Automated
  trading interface*, then run `python goldmap.py --downloads --nt`.
  It places a limit order at the **strike itself** (futures, no gap) on MGC Feb 2027.
  Order files are written for **Sim** accounts only.

### Tests

`python -m unittest discover tests` (uses a made-up option chain; no market data is stored here).
