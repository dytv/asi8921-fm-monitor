"""单信道 DSP：DDC → 信道滤波抽取 → 场强/CNR/频偏 → FM 解调 → 去加重 → 音频。

按块处理（默认 32 ms / 32768 点），单路 CPU 约 6~9 ms，6 路可实时。
"""
from __future__ import annotations

import numpy as np
from scipy.signal import lfilter, upfirdn


def design_lpf(cutoff_hz: float, fs: float, taps: int = 129, beta: float = 8.0) -> np.ndarray:
    """窗函数法低通 FIR，直流增益归一化为 1。"""
    n = np.arange(taps) - (taps - 1) / 2.0
    h = (2.0 * cutoff_hz / fs) * np.sinc(2.0 * cutoff_hz / fs * n) * np.kaiser(taps, beta)
    return (h / h.sum()).astype(np.float32)


class FIRDecimator:
    """带状态的 FIR 抽取器（保留 len(h)-1 个历史样点做 overlap）。"""

    def __init__(self, h: np.ndarray, decim: int):
        self.h = h.astype(np.float32)
        self.decim = int(decim)
        self.prev = None
        self._k0 = -(-(len(self.h) - 1) // self.decim)

    def __call__(self, x: np.ndarray) -> np.ndarray:
        keep = len(self.h) - 1
        dtype = np.complex64 if np.iscomplexobj(x) else np.float32
        if self.prev is None or self.prev.dtype != dtype:
            self.prev = np.zeros(keep, dtype=dtype)
        xin = np.concatenate([self.prev, x.astype(dtype, copy=False)])
        self.prev = xin[-keep:]
        y = upfirdn(self.h, xin, up=1, down=self.decim)
        return y[self._k0:]


class FMChannelDSP:
    def __init__(self, cfg, sample_rate: int, channel_rate: int, audio_rate: int,
                 tune_offset_hz: float, target_deviation_hz: float):
        self.cfg = cfg
        self.fs_in = sample_rate
        self.fs_ch = channel_rate
        self.fs_a = audio_rate
        self.offset = tune_offset_hz
        self.dev_ref = target_deviation_hz

        self.h_ch = design_lpf(0.095 * sample_rate, sample_rate, taps=65, beta=7.0)
        self.h_audio = design_lpf(14500.0, channel_rate, taps=97, beta=8.0)
        self.dec_ch = FIRDecimator(self.h_ch, sample_rate // channel_rate)
        self.dec_a = FIRDecimator(self.h_audio, channel_rate // audio_rate)

        # 下变频查找表：长度取 8192，要求 offset*L/fs 为整数，才能逐块循环使用
        L = 8192
        cycles = tune_offset_hz * L / sample_rate
        self._use_table = abs(cycles - round(cycles)) < 1e-9
        self._ddc = (np.exp(-1j * 2 * np.pi * tune_offset_hz * np.arange(L) / sample_rate)
                     .astype(np.complex64)) if self._use_table else None
        self._L = L

        tau = cfg.deemphasis_us * 1e-6
        dt = 1.0 / channel_rate
        self.a_de = dt / (tau + dt)
        self.de_state = np.zeros(1)

        self.n0 = 0
        self._win = None
        self._m = 8192

    # ---------- 主处理 ----------
    def process(self, raw: np.ndarray) -> dict:
        fs = self.fs_in
        n = len(raw) // 2
        s = raw.astype(np.float32) - 127.5
        z = (s[0::2] + 1j * s[1::2]).astype(np.complex64) / 127.5

        # 1) 数字下变频：频点搬到 0 Hz
        if self._use_table:
            z *= self._ddc[(self.n0 + np.arange(n)) % self._L]
        else:
            idx = self.n0 + np.arange(n, dtype=np.float64)
            z *= np.exp(-1j * 2 * np.pi * self.offset * idx / fs).astype(np.complex64)
        self.n0 += n

        # 2) 载噪比：在 1 MSPS 全带谱上量测（每块一次）
        cnr_db = self._cnr(z)

        # 3) 信道滤波 + 抽取到 256 kHz
        z4 = self.dec_ch(z)
        if len(z4) < 128:
            self.n0 -= n
            return {}
        p_ch = float(np.mean(np.abs(z4) ** 2))
        p_dbfs = 10 * np.log10(max(p_ch, 1e-20))

        # 3.5) 限幅/AGC：去掉幅度起伏，只保留相位信息（抗衰落、抑制 AM-PM 转换）
        rms = np.sqrt(p_ch) + 1e-9
        z4 = z4 / rms

        # 4) 正交鉴频
        inst_hz = np.angle(z4[1:] * np.conj(z4[:-1])) * (self.fs_ch / (2 * np.pi))
        dev_hz = inst_hz / self.dev_ref
        offset_hz = float(np.mean(inst_hz))

        # 5) 立体声导频 / RDS
        pilot_pct, rds_db = self._pilot(dev_hz)

        # 6) 去加重 + 音频抽取
        de, self.de_state = lfilter([self.a_de], [1.0, -(1.0 - self.a_de)],
                                    np.clip(dev_hz, -1.6, 1.6), zi=self.de_state)
        audio = self.dec_a(de.astype(np.float32))

        adev = np.abs(dev_hz)
        return {
            "p_dbfs": p_dbfs,
            "cnr_db": cnr_db,
            "offset_hz": offset_hz,
            # 取 99.9 分位作块峰值，避免个别相位跳变尖峰污染读数
            "dev_hz_peak": float(np.percentile(adev, 99.9) * self.dev_ref),
            "dev_hz_rms": float(np.sqrt(np.mean(dev_hz ** 2)) * self.dev_ref),
            "pilot_pct": pilot_pct,
            "rds_db": rds_db,
            "audio": audio,
        }

    # ---------- 内部 ----------
    def _cnr(self, z: np.ndarray) -> float:
        """信道内功率 / 带内噪底。噪底取信道外 240~460 kHz 守卫区中位数。"""
        m = min(self._m, len(z))
        if self._win is None or len(self._win) != m:
            self._win = np.hanning(m).astype(np.float32)
        seg = z[-m:] * self._win
        X = np.fft.fft(seg)
        psd = (X.real ** 2 + X.imag ** 2) / float(np.sum(self._win ** 2))
        f = np.fft.fftfreq(m, 1.0 / self.fs_in)
        af = np.abs(f)
        ch_mask = af <= 100e3
        noise_mask = (af > 240e3) & (af < 460e3)
        if noise_mask.sum() < 50:
            return float("nan")
        p_ch = float(np.sum(psd[ch_mask]))
        g = np.sort(psd[noise_mask])
        lo, hi = int(len(g) * 0.02), int(len(g) * 0.98)
        if hi - lo < 10:
            lo, hi = 0, len(g)
        noise_bin = float(np.mean(g[lo:hi]))
        noise_ch = noise_bin * int(ch_mask.sum())
        if noise_ch <= 0:
            return float("nan")
        return float(10 * np.log10(max(p_ch, 1e-20) / noise_ch))

    def _pilot(self, dev_hz: np.ndarray):
        """返回 (导频电平占100%调制的百分比, RDS 相对电平 dB)。"""
        n = len(dev_hz)
        if n < 1024:
            return float("nan"), float("nan")
        m = min(self._m, n)
        w = np.hanning(m)
        X = np.fft.rfft(dev_hz[-m:] * w)
        bw = self.fs_ch / m
        sw = float(np.sum(w))

        def band(f0, half):
            i0 = max(1, int((f0 - half) / bw))
            i1 = min(len(X) - 1, int((f0 + half) / bw))
            return float(np.max(np.abs(X[i0:i1 + 1]))) if i1 >= i0 else 0.0

        pilot_pct = min(30.0, 2.0 * band(19000, 200) / sw * 100.0)
        total = float(np.sum(np.abs(X[1:int(62000 / bw)]) ** 2)) + 1e-20
        rds = band(57000, 2500)
        rds_db = 10 * np.log10(max((rds / sw) ** 2 / total, 1e-20))
        return pilot_pct, rds_db
