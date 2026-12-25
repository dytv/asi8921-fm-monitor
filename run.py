"""启动入口：python run.py [--config config.yaml] [--mock] [--host 0.0.0.0] [--port 8000]"""
from __future__ import annotations

import argparse
import os
import sys

if __name__ == "__main__":
    here = os.path.dirname(os.path.abspath(__file__))
    sys.path.insert(0, here)
    ap = argparse.ArgumentParser(description="基于 Linux 系统的调频广播监测系统")
    ap.add_argument("--config", default=os.path.join(here, "config.yaml"))
    ap.add_argument("--mock", action="store_true", help="无硬件模拟模式")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    a = ap.parse_args()
    os.environ["FM_CONFIG"] = a.config
    if a.mock:
        os.environ["FM_MOCK"] = "1"
    import uvicorn

    uvicorn.run("app.main:app", host=a.host, port=a.port, log_level="info", workers=1)
