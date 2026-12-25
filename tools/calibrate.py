"""单路场强标定：信号源输入已知电平，反算 ref_dbm_at_0dbfs。

用法：
  python tools/calibrate.py --device 0 --freq 98.0 --gain 40 --level -60
  --level 为信号发生器送到天线端口（含馈线、衰减器）的已知功率，单位 dBm。

输出可直接写回 config.yaml 对应通道的 ref_dbm_at_0dbfs。
"""
from __future__ import annotations

import argparse
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.sources import RTLSource  # noqa: E402


def measure(device, freq_hz, gain, fs, seconds=3.0, ppm=0.0):
    src = RTLSource(device, fs, freq_hz, gain_db=gain, ppm=ppm)
    n = 32768
    blocks = int(seconds * fs / n)
    pows = []
    for _ in range(blocks + 25):
        raw = src.read(n)
        if raw is None:
            continue
        s = raw.astype(np.float32) - 127.5
        z = (s[0::2] + 1j * s[1::2]) / 127.5
        pows.append(float(np.mean(np.abs(z) ** 2)))
    src.close()
    pows = pows[len(pows) // 3:] or pows
    return 10 * np.log10(max(np.mean(pows), 1e-20))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", type=int, default=0)
    ap.add_argument("--freq", type=float, required=True, help="MHz")
    ap.add_argument("--gain", type=float, default=40.0)
    ap.add_argument("--level", type=float, required=True, help="信号源送到天线端口的电平 dBm")
    ap.add_argument("--fs", type=int, default=1024000)
    a = ap.parse_args()

    p_dbfs = measure(a.device, a.freq * 1e6, a.gain, a.fs)
    ref = a.level - p_dbfs
    print(f"测得信道功率      : {p_dbfs:.2f} dBFS")
    print(f"输入已知电平      : {a.level:.2f} dBm")
    print(f"标定常数          : ref_dbm_at_0dbfs = {ref:.2f}")
    print(f"该通道满幅对应场强 : {ref + 107 + (20*np.log10(a.freq) - 2.15 - 29.79):.1f} dBμV/m（按半波偶极子）")
    print("\n把上面 ref 值填到 config.yaml 该通道，并建议用第二个电平点复核线性度（偏差应 <1 dB）。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
