# trading-brief-feed

## goldmap: gold options checklist and dealer map

`goldmap.py` reads the gold options CSVs you download from Barchart and prints:

- **One strike, one level**: the strike that passes your checklist, and its XAUUSD level with entry, stop loss (10) and target (15)
- **The dealer map**: your six levels, from open interest
- **A chart** (PNG) and rows for your journal (`output/journal.csv`, `output/dealer_maps.csv`)
- Optionally, a **NinjaTrader 8 order file** (Sim101 only)

It works out its own Greeks from the bid/ask prices (Black-76), so stale or zero
Barchart Greeks don't matter. Free: Python plus, for the chart, matplotlib.

### Setup on Windows (once)

1. Install Python from https://www.python.org/downloads/ and tick **"Add python.exe to PATH"**.
2. Download this repository (green **Code** button, **Download ZIP**) and unzip it, e.g. to `Documents\goldmap`.
3. Open that folder, click the address bar, type `cmd`, press Enter, then run:
   `pip install -r requirements.txt`

### Each session (London ~4:20pm Perth, NY ~9:40pm Perth)

1. On Barchart, gold options (GC), download **Options Prices** in the **Stacked** view
   (it must have **Bid** and **Ask** columns):
   - the nearest weekly expiring **after today** (this picks the strike)
   - optionally today's expiry too (adds its open interest to the dealer map)
2. Double-click **run.bat** and type the XAUUSD price FastBull shows (or press Enter to skip).
3. Read the result. Your files are in the `output` folder.

The script only reads `gc*.csv` files saved to Downloads in the last 4 hours.

### The rules it applies

1. Remove: no IV, IV under 10%, last trade more than 3 hours before the download time.
2. IV skew positive for Buying (Call side), negative for Selling (Put side).
3. Delta above 0.5 (calls) or below -0.5 (puts).
4. Highest gamma wins: one strike.
5. Level = strike - gap. Gap = futures (from call/put prices) - XAUUSD.

Low IV / High IV (Reversal / Break Out) is judged against your own ATM IV
history once 5 days are saved in `output/iv_history.csv`. Until then the setup
shows "Unknown"; use `--setup Reversal` or `--setup "Break Out"` to set it.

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
