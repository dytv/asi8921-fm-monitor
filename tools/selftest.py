"""离线自检：不启服务，直接跑模拟信号 + DSP，打印各路指标与耗时。"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.config import load_config                    # noqa: E402
from app.dsp import FMChannelDSP                     # noqa: E402
from app.sources import MockSource                   # noqa: E402

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
cfg = load_config(os.path.join(BASE, "config.yaml"))
cfg.mock = True

for c in cfg.channels:
    src = MockSource(c, cfg.sample_rate, cfg.tune_offset_hz, cnr_db=34 - 3.2 * c.id,
                     level_dbfs=-24 - 1.8 * c.id, seed=7 + c.id)
    dsp = FMChannelDSP(c, cfg.sample_rate, cfg.channel_rate, cfg.audio_rate,
                       cfg.tune_offset_hz, cfg.target_deviation_hz)
    last = {}
    t0 = time.perf_counter()
    for _ in range(40):
        last = dsp.process(src.read(cfg.block_size))
    el = (time.perf_counter() - t0) / 40 * 1000
    print(f"CH{c.id} 耗时 {el:5.1f} ms/块 | 功率 {last['p_dbfs']:6.1f} dBFS | "
          f"CNR {last['cnr_db']:5.1f} dB | 频偏 {last['offset_hz']:7.0f} Hz | "
          f"峰值频偏 {last['dev_hz_peak']/1000:5.1f} kHz | 导频 {last['pilot_pct']:4.1f}% | "
          f"音频 {len(last['audio'])} 点")

print("单块处理时间需 <= 32 ms（块时长）才可实时运行。")
