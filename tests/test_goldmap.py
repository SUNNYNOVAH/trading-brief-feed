"""Tests on a made-up option chain (no real Barchart data is kept in this repo)."""
import csv
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import goldmap as gm  # noqa: E402

F_TRUE = 3000.0
DOWNLOAD = "12-21-2026 02:30am CST"
EXP = "exp-12_23_26"


def vol_of(k):
    # smile: strikes above F cheaper, below F dearer -> put side negative skew,
    # call side (strikes below F) positive skew
    return 0.20 - 0.0006 * (k - F_TRUE)


def make_chain(folder, stale=(), oi=None):
    T_ = None
    path = os.path.join(folder, f"gcg27-options-weekly-{EXP}-near-the-money-stacked-intraday.csv")
    from datetime import datetime, timedelta
    down = datetime(2026, 12, 21, 2, 30)
    T_ = (datetime(2026, 12, 23) + timedelta(hours=gm.EXPIRY_HOUR_CT) - down).total_seconds() / (365 * 86400)
    rows = [["Strike", "Open", "High", "Low", "Latest", "Change", "Bid", "Ask", "Volume",
             "Open Int", "Premium", "Last Trade", "Type"]]
    for k in range(2950, 3055, 5):
        for is_call in (True, False):
            p = gm.b76_price(F_TRUE, k, T_, vol_of(k), is_call)
            last = "12/18/26" if (k, is_call) in stale else "01:45 CT"
            o = (oi or {}).get((k, is_call), 10)
            rows.append([f"{k:,.2f}{'C' if is_call else 'P'}", "", "", "", f"{p:.2f}", "",
                         f"{p - 0.3:.2f}", f"{p + 0.3:.2f}", "", str(o), "", last,
                         "Call" if is_call else "Put"])
    rows.append([f"Downloaded from Barchart.com as of {DOWNLOAD}"])
    with open(path, "w", newline="") as fh:
        csv.writer(fh).writerows(rows)
    return path, T_


def make_greeks(folder, rows):
    """rows: (strike, type, iv%, delta, gamma, skew%, last_trade)"""
    path = os.path.join(folder, f"gcg27-volatility-greeks-{EXP}-_moneyness_.csv")
    out = [["Strike", "Type", "Latest", "IV", "Delta", "Gamma", "Theta", "Vega", "IV Skew", "Last Trade"]]
    for k, typ, iv, d, g, sk, lt in rows:
        out.append([f"{k:,.2f}", typ, "10", f"{iv:.2f}%", d, g, "-10", "0.7", f"{sk:+.2f}%", lt])
    out.append([f"Downloaded from Barchart.com as of {DOWNLOAD}"])
    with open(path, "w", newline="") as fh:
        csv.writer(fh).writerows(out)
    return path


class GoldmapTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def test_parity_futures_and_iv(self):
        path, T_ = make_chain(self.dir)
        ch = gm.read_chain(path)
        self.assertTrue(ch.has_bidask)
        self.assertAlmostEqual(gm.years_to_expiry(ch), T_, places=6)
        F = gm.futures_from_parity(ch)
        self.assertAlmostEqual(F, F_TRUE, delta=0.2)
        gm.add_greeks(ch, F, T_)
        o = next(o for o in ch.options if o.strike == 3020 and not o.is_call)
        self.assertAlmostEqual(o.iv, vol_of(3020), delta=0.003)

    def test_pick_follows_rule(self):
        path, T_ = make_chain(self.dir)
        ch = gm.read_chain(path)
        F = gm.futures_from_parity(ch)
        gm.add_greeks(ch, F, T_)
        pick, passed = gm.pick_strike(ch)
        self.assertIsNotNone(pick)
        for o in passed:
            self.assertTrue(o.delta > 0.5 if o.is_call else o.delta < -0.5)
            self.assertTrue(o.skew > 0 if o.is_call else o.skew < 0)
        self.assertEqual(pick.gamma, max(o.gamma for o in passed))

    def test_stale_rows_removed(self):
        path, T_ = make_chain(self.dir)
        ch = gm.read_chain(path)
        F = gm.futures_from_parity(ch)
        gm.add_greeks(ch, F, T_)
        first, _ = gm.pick_strike(ch)
        path, _ = make_chain(self.dir, stale={(first.strike, first.is_call)})
        ch = gm.read_chain(path)
        gm.add_greeks(ch, F, T_)
        second, _ = gm.pick_strike(ch)
        self.assertNotEqual((second.strike, second.is_call), (first.strike, first.is_call))
        stale = next(o for o in ch.options if (o.strike, o.is_call) == (first.strike, first.is_call))
        self.assertIn("older than", gm.why_rejected(stale))

    def test_last_trade_previous_evening(self):
        from datetime import datetime
        down = datetime(2026, 12, 21, 2, 41)
        self.assertEqual(gm.last_trade_time("18:46 CT", down), datetime(2026, 12, 20, 18, 46))
        self.assertEqual(gm.last_trade_time("02:02 CT", down), datetime(2026, 12, 21, 2, 2))

    def test_dealer_map(self):
        oi = {3020: [5, 60], 3030: [20, 5], 3050: [300, 10], 3040: [10, 10],
              2990: [10, 40], 2980: [0, 200], 2960: [0, 50], 2950: [0, 50]}
        lv = gm.dealer_map(oi, 3001.0)
        self.assertEqual(lv[3], 3050)   # most call OI above price
        self.assertEqual(lv[1], 3020)   # most OI between price and 3
        self.assertEqual(lv[2], 3030)   # first strike above 1 where calls > puts
        self.assertEqual(lv[5], 2980)   # most put OI below price
        self.assertEqual(lv[4], 2990)   # most OI between 5 and price
        self.assertEqual(lv[6], 2955)   # put cluster below 5

    def test_strike_from_barchart_greeks(self):
        g = make_greeks(self.dir, [
            (3010, "Put", 30.0, -0.55, 0.006, -3.0, "01:00 CT"),   # pass
            (3020, "Put", 31.0, -0.62, 0.009, -4.0, "20:00 CT"),   # stale
            (3015, "Put", 0.0, -0.60, 0.010, -39.0, "01:00 CT"),   # IV 0
            (2990, "Call", 29.0, 0.52, 0.008, -0.5, "01:00 CT"),   # skew wrong sign
        ])
        ch = gm.read_chain(g)
        self.assertEqual(ch.kind, "greeks")
        gm.mark_fresh(ch)
        pick, passed = gm.pick_strike(ch)
        self.assertEqual((pick.strike, pick.is_call), (3010, False))
        self.assertEqual(len(passed), 1)
        self.assertAlmostEqual(pick.iv, 0.30)
        self.assertAlmostEqual(pick.skew, -0.03)

    def test_run_uses_greeks_file_and_prices_gap(self):
        p, _ = make_chain(self.dir)
        g = make_greeks(self.dir, [(3010, "Put", 30.0, -0.55, 0.006, -3.0, "01:00 CT")])
        out = os.path.join(self.dir, "out")
        self.assertEqual(gm.run([p, g, "--spot", "2980", "--out", out]), 0)
        with open(os.path.join(out, "gold", "journal.csv")) as fh:
            row = list(csv.DictReader(fh))[0]
        self.assertEqual(row["Strike"], "3010")
        self.assertEqual(row["Direction"], "Selling (Put side)")
        self.assertAlmostEqual(float(row["Entry"]), 3010 - (3000 - 2980), delta=0.3)

    def test_breakout_uses_stop_entry_through_levels(self):
        levels = {3: 3050, 2: 3030, 1: 3020, 4: 2990, 5: 2980, 6: 2960}
        call = gm.Option(strike=2995, is_call=True)
        put = gm.Option(strike=3010, is_call=False)
        b = gm.plan_trade(call, "Break Out", levels, 20)
        self.assertEqual((b["order"], b["entry"], b["stop"], b["target"]), ("BUY STOP", 3010, 3000, 3025))
        s = gm.plan_trade(put, "Break Out", levels, 20)
        self.assertEqual((s["order"], s["entry"], s["stop"], s["target"]), ("SELL STOP", 2960, 2970, 2945))
        r = gm.plan_trade(put, "Reversal", levels, 20)
        self.assertEqual((r["order"], r["entry"]), ("SELL LIMIT", 2990))
        self.assertIsNone(gm.plan_trade(put, "Break Out", {}, 20))

    def test_breakout_order_file_is_stop_market(self):
        path, _ = make_chain(self.dir)
        nt = os.path.join(self.dir, "nt")
        gm.run([path, "--spot", "2980", "--out", os.path.join(self.dir, "o"), "--setup", "Break Out",
                "--nt", "--nt-folder", nt])
        with open(os.path.join(nt, os.listdir(nt)[0])) as fh:
            self.assertIn(";STOPMARKET;0;", fh.read())

    def test_nq_market(self):
        # same made-up chain, renamed as an NQ file: wider stop/target, NAS100 labels, MNQ orders
        path, _ = make_chain(self.dir)
        nq = os.path.join(self.dir, os.path.basename(path).replace("gcg27", "nqh27"))
        os.rename(path, nq)
        ch = gm.read_chain(nq)
        self.assertEqual(gm.market_of(ch.contract), "nq")
        self.assertEqual(ch.expiry.hour, 15)
        out, nt = os.path.join(self.dir, "out"), os.path.join(self.dir, "nt")
        self.assertEqual(gm.run([nq, "--spot", "2980", "--out", out, "--nt", "--nt-folder", nt]), 0)
        with open(os.path.join(out, "nq", "journal.csv")) as fh:
            row = list(csv.DictReader(fh))[0]
        self.assertAlmostEqual(abs(float(row["Entry"]) - float(row["Stop loss"])), 60, delta=0.2)
        self.assertAlmostEqual(abs(float(row["Entry"]) - float(row["Target"])), 90, delta=0.2)
        with open(os.path.join(nt, os.listdir(nt)[0])) as fh:
            self.assertTrue(fh.read().startswith("PLACE;Sim101;MNQ 03-27;"))

    def test_both_markets_need_choice(self):
        path, _ = make_chain(self.dir)
        import shutil
        nq = os.path.join(self.dir, os.path.basename(path).replace("gcg27", "nqh27"))
        shutil.copy(path, nq)
        self.assertEqual(gm.run([path, nq, "--spot", "2980", "--out", os.path.join(self.dir, "o")]), 1)
        self.assertEqual(gm.run([path, nq, "--market", "gold", "--spot", "2980",
                                 "--out", os.path.join(self.dir, "o")]), 0)

    def test_instrument_name(self):
        self.assertEqual(gm.nt_instrument("gcg27"), "MGC 02-27")
        self.assertEqual(gm.nt_instrument("nqh27"), "MNQ 03-27")
        self.assertEqual(gm.nt_instrument("esh27"), "MES 03-27")

    def test_es_market(self):
        path, _ = make_chain(self.dir)
        es = os.path.join(self.dir, os.path.basename(path).replace("gcg27", "esh27"))
        os.rename(path, es)
        out = os.path.join(self.dir, "out")
        self.assertEqual(gm.run([es, "--gap", "0", "--out", out]), 0)
        with open(os.path.join(out, "es", "journal.csv")) as fh:
            row = list(csv.DictReader(fh))[0]
        self.assertAlmostEqual(abs(float(row["Entry"]) - float(row["Stop loss"])), 15, delta=0.2)
        self.assertAlmostEqual(abs(float(row["Entry"]) - float(row["Target"])), 22.5, delta=0.2)
        self.assertEqual(gm.nt_instrument("gcj27", micro=False), "GC 04-27")

    def test_full_run_writes_outputs(self):
        path, _ = make_chain(self.dir)
        out = os.path.join(self.dir, "out")
        nt = os.path.join(self.dir, "nt")
        rc = gm.run([path, "--spot", "2980", "--out", out, "--nt", "--nt-folder", nt])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.exists(os.path.join(out, "gold", "journal.csv")))
        self.assertTrue(os.path.exists(os.path.join(out, "gold", "dealer_maps.csv")))
        oif = os.listdir(nt)
        self.assertEqual(len(oif), 1)
        with open(os.path.join(nt, oif[0])) as fh:
            self.assertTrue(fh.read().startswith("PLACE;Sim101;MGC 02-27;"))

    def test_no_order_file_for_live_account(self):
        path, _ = make_chain(self.dir)
        nt = os.path.join(self.dir, "nt")
        gm.run([path, "--spot", "2980", "--out", os.path.join(self.dir, "o"),
                "--nt", "--nt-account", "Live123", "--nt-folder", nt])
        self.assertFalse(os.path.exists(nt))


if __name__ == "__main__":
    unittest.main()
