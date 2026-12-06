"""看最近几周“额度换来了什么”（口径见 src/anzhuo/value_report.py）。
用法（在仓库根）：.venv/bin/python scripts/weekly_value.py [周数，默认 4] [--no-ai]
--no-ai：不调 GPT Luna 判返工，没判过的记“未判”。判过的缓存在数据目录 value_labels.json。"""
from __future__ import annotations

import sys

from anzhuo import value_report
from anzhuo.config import DATA_DIR
from anzhuo.localspend import LocalSpend
from anzhuo.sessions import Registry

if __name__ == "__main__":
    n = next((int(a) for a in sys.argv[1:] if a.isdigit()), 4)
    spend = LocalSpend(DATA_DIR / "localspend.json")
    reg = Registry(DATA_DIR / "sessions.json")
    ask = None if "--no-ai" in sys.argv else value_report.luna_ask
    print(value_report.markdown(value_report.build(DATA_DIR, reg.sessions, spend.snaps, spend, ask, n=n)))
