"""Quick variant comparison on local data (developer tool).

  python tools/explore.py recent      # stored 60-day bars, NIFTY + SENSEX
  python tools/explore.py long        # long NIFTY history, if built
Variants come from research/variants.yaml (or a file given as the 2nd argument).
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from scanner import backtest, config  # noqa: E402
from scanner.indicators import add_indicators  # noqa: E402
from scanner.report import stats  # noqa: E402


def line(name, s):
    if not s or not s.get("trades"):
        return f"{name:28s} no trades"
    return (f"{name:28s} n={s['trades']:4d} mm={s['made_money']*100:4.0f}% avg={s['avg_return']*100:+6.1f}% "
            f"w:l={s['win_loss'] or 0:4.2f} pf={s['profit_factor'] or 0:4.2f} net={s['net_rs']:+9.0f} dd={s['max_drawdown_rs']:+8.0f}")


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "recent"
    vfile = sys.argv[2] if len(sys.argv) > 2 else "research/variants.yaml"
    lidx = sys.argv[3] if len(sys.argv) > 3 else "NIFTY"
    cfg = config.load_settings()
    variants = yaml.safe_load(open(config.ROOT / vfile, encoding="utf-8"))
    if mode == "recent":
        frames, vmap, dates = backtest.load_frames(cfg)
        cut = backtest.split_date(dates)
    else:
        ldf, lv = backtest.load_long(cfg, lidx)
    for name, over in variants.items():
        c = backtest.deep_merge(cfg, over or {})
        if mode == "recent":
            fr = {k: add_indicators(backtest.load_store(k), c) for k in frames} if (over or {}).get("indicators") else frames
            rule = backtest.ExitRule.from_cfg(c)
            tt = backtest.run(c, fr, vmap, rule=rule)
            a, b = backtest.period_stats(tt, cut)
            print(line(name, stats(tt)), "| hold", line("", b)[29:60])
            if len(sys.argv) > 3:
                from scanner.report import by
                for k, v in by(tt, "index").items():
                    print("   ", line(k, v))
        else:
            rule = backtest.ExitRule.from_cfg(c)
            ls = backtest.long_stats(c, ldf, lv, rule=rule, index=lidx)
            yrs = " ".join(f"{y[2:]}:{v['avg_return'] * 100:+.0f}%" for y, v in ls["by_year"].items())
            yrs = f"ex-top1% avg {ls['all'].get('avg_ex_top1pct', 0) * 100:+.1f}% | " + yrs
            print(line(name, ls["all"]), f"| tune avg {ls['tuning'].get('avg_return', 0)*100:+.1f}% pf {ls['tuning'].get('profit_factor')} | hold avg {ls['holdout'].get('avg_return', 0)*100:+.1f}% pf {ls['holdout'].get('profit_factor')} | {sum(1 for v in ls['by_year'].values() if v.get('avg_return', 0) > 0)}/{ls['years']} yrs avg>0 | {yrs}")


if __name__ == "__main__":
    main()
