"""电平换算：dBFS → dBm → dBμV(端口) → dBμV/m(场强)。

约定
----
0 dBFS  = 复数满幅正弦（|z| = 1）对应的功率，即 mean(|z|^2) = 1。
ref_dbm_at_0dbfs：标定得到的“使 ADC 刚刚满幅”的天线端口输入功率(dBm)，
                 包含接收机增益、LNA、线损，因此是整机常数。
50Ω 系统：0 dBm 对应 107 dBμV 端电压。
E(dBμV/m) = P(dBm) + 107 + AF(dB/m)
"""
from __future__ import annotations

import math


def dbfs_to_power(p_dbfs: float, ref_dbm_at_0dbfs: float) -> float:
    return p_dbfs + ref_dbm_at_0dbfs


def power_to_dbuv_port(p_dbm: float) -> float:
    return p_dbm + 107.0


def power_to_field(p_dbm: float, antenna_factor_db: float) -> float:
    return p_dbm + 107.0 + antenna_factor_db


def dbuv_to_dbm(dbuv: float) -> float:
    return dbuv - 107.0


def field_bar(field_dbuv: float, lo: float = 30.0, hi: float = 90.0) -> float:
    """把场强映射到 0~1 的条形长度，30/90 dBμV/m 为条形两端。"""
    return max(0.0, min(1.0, (field_dbuv - lo) / (hi - lo)))


def fs_pll_db(fs_hz: float, ppm: float) -> float:
    return fs_hz * ppm * 1e-6


def af_theory(freq_mhz: float, gain_dbi: float = 2.15) -> float:
    """理想半波偶极子的天线系数估算值(dB/m)。"""
    return 20.0 * math.log10(freq_mhz) - gain_dbi - 29.79
