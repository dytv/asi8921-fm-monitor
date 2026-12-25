"""信号源：真实 RTL-SDR 与离线模拟源（无硬件时用于联调/演示）。"""
from __future__ import annotations

import subprocess
import threading
import time
from typing import Optional

import numpy as np


class SourceBase:
    def read(self, n_complex: int) -> Optional[np.ndarray]:
        """返回 2*n 个 uint8（I/Q 交织）；None 表示暂时无数据。"""
        raise NotImplementedError

    def close(self) -> None:
        pass

    @property
    def info(self) -> dict:
        return {}


class RTLSource(SourceBase):
    """RTL2832U + R820T2，pyrtlsdr 驱动。"""

    def __init__(self, device_index: int, sample_rate: int, center_hz: float,
                 gain_db: Optional[float] = 40.0, ppm: float = 0.0):
        from rtlsdr import RtlSdr  # 延迟导入，无硬件环境不影响 mock

        self.sdr = RtlSdr(device_index=device_index)
        self.sdr.sample_rate = sample_rate
        self.sdr.center_freq = center_hz
        self.sdr.freq_correction = int(round(ppm))
        if gain_db is None:
            self.sdr.gain = "auto"
        else:
            self.sdr.gain = float(gain_db)
        self._warm = 0
        self.dev = device_index
        self.center = center_hz
        self.gain = gain_db

    @property
    def info(self) -> dict:
        return {"device": self.dev, "center_hz": self.center, "gain_db": self.gain,
                "driver": "rtl-sdr"}

    def read(self, n_complex: int):
        raw = self.sdr.read_bytes(n_complex * 2)      # 阻塞读
        if self._warm < 20:                           # 丢弃调谐后的暂态
            self._warm += 1
            return None
        return np.frombuffer(raw, dtype=np.uint8)

    def close(self):
        try:
            self.sdr.close()
        except Exception:
            pass


class AlsaTunerSource(SourceBase):
    """ASI8921 调谐卡（AudioScience）ALSA 采集口。

    卡内 DSP 完成调谐与鉴频，每路调谐器对应一个 ALSA 采集子设备，
    输出已去加重的 PCM 音频（默认 48 kHz / 16 bit / 双声道）。
    因此本源返回的是“音频样点”而非 I/Q，read() 的长度单位为帧。
    """

    kind = "audio"

    def __init__(self, subdevice: int, card: int = 1, rate: int = 48000,
                 channels: int = 2):
        self.card = int(card)
        self.sub = int(subdevice)
        self.rate = int(rate)
        self.channels = int(channels)
        cmd = ["arecord", "-q", "-D", f"hw:{self.card},0,{self.sub}",
               "-f", "S16_LE", "-r", str(self.rate), "-c", str(self.channels),
               "-t", "raw"]
        self.p = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, bufsize=0)
        time.sleep(0.2)
        if self.p.poll() is not None:
            raise RuntimeError(f"ALSA 采集口 hw:{card},0,{subdevice} 打不开")

    @property
    def info(self) -> dict:
        return {"device": self.sub, "card": self.card, "rate": self.rate,
                "driver": "asi8921/alsa"}

    def read(self, n_frames: int):
        need = int(n_frames) * self.channels * 2
        # bufsize=0 时 stdout.read(n) 只是单次 read(2)，管道里有多少就返回多少，
        # 必须自己凑满 need 字节；否则短读会被丢弃，导致监听声音断续、节拍变慢。
        buf = self.p.stdout.read(need)
        while buf is not None and len(buf) < need:
            more = self.p.stdout.read(need - len(buf))
            if not more:
                break
            buf += more
        if not buf or len(buf) < need:
            if self.p.poll() is not None:
                raise RuntimeError("arecord 已退出")
            return None
        a = np.frombuffer(buf, dtype="<i2")
        if self.channels > 1:
            a = a.reshape(-1, self.channels)[:, 0]
        return a.astype(np.float32) / 32768.0

    def close(self) -> None:
        try:
            if self.p.poll() is None:
                self.p.kill()
        except Exception:
            pass


class MockSource(SourceBase):
    """合成 FM 信号：节目音频 + 19 kHz 导频 + 慢衰落 + 高斯噪声。

    信噪比由 cnr_db 控制，输出为 8 bit I/Q，与真实链路完全一致，
    因此 mock 模式下跑的是同一套 DSP、场强与报警逻辑。
    """

    def __init__(self, ch_cfg, sample_rate: int, offset_hz: float, cnr_db: float,
                 level_dbfs: float = -26.0, silence_period: tuple | None = None,
                 seed: int | None = None):
        self.cfg = ch_cfg
        self.fs = sample_rate
        self.offset = offset_hz
        self.cnr = cnr_db
        self.amp = 10 ** (level_dbfs / 20.0)
        self.rng = np.random.default_rng(seed)
        self.t = 0.0
        self.acc = 0.0
        self.fade = 0.0
        self.silence_period = silence_period     # (周期s, 静音起始s, 时长s)
        self.tone_phase = self.rng.uniform(0, 6.28, 4)
        # 噪声功率：使 200 kHz 信道内信噪比等于设定 CNR
        self.sigma = float(self.amp * np.sqrt((sample_rate / 200e3)
                                              / (10 ** (cnr_db / 10.0)) / 2.0))
        self.start = time.time()

    @property
    def info(self) -> dict:
        return {"device": self.cfg.device, "cnr_set_db": self.cnr, "driver": "mock"}

    def _program(self, t: np.ndarray) -> np.ndarray:
        """模拟节目声：语音/音乐包络 + 4 个分量，0.15~0.95 起伏。"""
        env = 0.55 + 0.35 * np.sin(2 * np.pi * 0.09 * t + self.tone_phase[0])
        a = (0.32 * np.sin(2 * np.pi * 210 * t + self.tone_phase[1])
             + 0.26 * np.sin(2 * np.pi * 430 * t + self.tone_phase[2])
             + 0.18 * np.sin(2 * np.pi * 880 * t + self.tone_phase[3])
             + 0.12 * np.sin(2 * np.pi * 1450 * t))
        return np.clip(a * env, -1.0, 1.0)

    def read(self, n_complex: int):
        n = n_complex
        fs = self.fs
        dt = 1.0 / fs
        t = self.t + np.arange(n) * dt
        self.t += n * dt

        p = self.silence_period
        silent = False
        if p is not None:
            period, start, dur = p
            silent = start <= (self.t % period) < start + dur

        if silent:
            mpx = 6.75e3 * np.sin(2 * np.pi * 19000 * t)     # 只有导频，无节目
        else:
            mpx = 75e3 * self._program(t) + 6.75e3 * np.sin(2 * np.pi * 19000 * t)

        # 慢衰落（±6 dB）
        self.fade = float(np.clip(self.fade + self.rng.normal(0, 0.02), -6, 6))
        fade_db = 5.0 * np.sin(2 * np.pi * 0.013 * self.t) + self.fade

        acc = self.acc + np.cumsum(mpx) * dt                # 累积调相（周期数）
        self.acc = float(acc[-1] - np.floor(acc[-1]))
        ph = (2 * np.pi * (acc - np.floor(acc[0]))).astype(np.float32)
        fm = np.cos(ph) + 1j * np.sin(ph)                   # float32，省一半时间

        amp = self.amp * 10 ** (fade_db / 20.0)
        if not hasattr(self, "_carrier"):
            L = 8192
            self._carrier = np.exp(1j * 2 * np.pi * self.offset
                                   * np.arange(L) / fs).astype(np.complex64)
            self._n0 = 0
        carrier = self._carrier[(self._n0 + np.arange(n)) % 8192]
        self._n0 = (self._n0 + n) % 8192

        nz = self.rng.standard_normal(2 * n, dtype=np.float32) * self.sigma
        noise = nz[0::2] + 1j * nz[1::2]

        z = (amp * fm * carrier + noise).astype(np.complex64)
        iq = np.empty(2 * n, dtype=np.uint8)
        iq[0::2] = np.clip(np.round(z.real * 127.5 + 127.5), 0, 255).astype(np.uint8)
        iq[1::2] = np.clip(np.round(z.imag * 127.5 + 127.5), 0, 255).astype(np.uint8)
        return iq
