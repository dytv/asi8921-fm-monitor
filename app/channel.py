"""单路监测工作线程：采集 → DSP → 电平/门限判定 → 对外状态。"""
from __future__ import annotations

import os
import queue
import threading
import time
from collections import deque

import numpy as np

from .calib import dbfs_to_power, field_bar, power_to_dbuv_port, power_to_field
from .dsp import FMChannelDSP
from .hpi import HpiBridge
from .recorder import Recorder
from .sources import AlsaTunerSource, MockSource, RTLSource

REL_DB_PER_S = 24.0        # 峰值表的回落速度(dB/s)，接近 PPM 手感


class ChannelWorker(threading.Thread):
    def __init__(self, conf, syscfg):
        super().__init__(daemon=True, name=f"ch{conf.id}")
        self.conf = conf
        self.sys = syscfg
        self.dsp = FMChannelDSP(conf, syscfg.sample_rate, syscfg.channel_rate,
                                syscfg.audio_rate, syscfg.tune_offset_hz,
                                syscfg.target_deviation_hz)
        self.lock = threading.Lock()
        self.audio_q: queue.Queue = queue.Queue(maxsize=40)   # 4 s 抖动缓冲
        self.q_drops = 0                         # 监听队列溢出丢块计数（诊断用）
        self.listeners = 0                       # 当前监听客户端数，无人听时不入队
        self.blocks = 0                          # 已处理音频块计数（诊断用）
        self.trend = deque(maxlen=120)          # 1 Hz 场强趋势
        self.spectrum = deque(maxlen=256)       # 预留：信道频谱概览
        self.last_block_ts = 0.0
        self.last_trend_s = 0.0
        self.rec = None                          # 当前录音对象
        self.rec_dir = "recordings"              # 由 Hub 注入
        self.rec_max_seconds = 0.0                # 0 = 用配置默认
        self.auto_rec = False                    # 自动持续录制（默认开启）
        self.auto_paused = False                 # 人工停止后暂停自动录制
        self.window_blocked = False              # 当前处于录音时段外
        self.segment_seconds = 1800.0            # 自动录音每段时长
        self.rms_pow = 0.0
        self.peak_db = -120.0
        self.dev_hold = 0.0
        self.silence_s = 0.0
        self.offair_s = 0.0
        self.offair_reason = ""
        self.src = None
        self.hpi = None                          # ASI8921 桥（asi 模式）
        self.err = ""
        self._stop_evt = threading.Event()
        self.state = {
            "id": conf.id, "name": conf.name, "freq_mhz": conf.freq_mhz,
            "online": False, "status": "offline", "alarms": [], "warns": [],
            "field_dbuv": None, "field_bar": 0.0, "power_dbm": None, "p_dbfs": None,
            "cnr_db": None, "offset_hz": None, "dev_pct": 0.0, "dev_khz": 0.0,
            "audio_dbfs": -120.0, "peak_dbfs": -120.0, "peak_norm": 0.0, "rms_norm": 0.0,
            "pilot_pct": None, "stereo": False, "silent": False,
            "offair": False, "offair_s": 0.0, "offair_reason": "",
            "af_db": round(conf.antenna_factor(), 2), "gain_db": conf.gain_db,
            "device": conf.device, "trend": [], "updated": 0.0,
        }

    # ---------- 源管理 ----------
    def _open_source(self):
        mode = (getattr(self.sys, "source", "") or "").lower()
        if mode == "asi":                                  # ASI8921 调谐卡
            self.hpi = HpiBridge.get(int(getattr(self.sys, "asi_tuners", 4)))
            if not self.hpi.alive():
                raise RuntimeError(self.hpi.err or "8921 接收卡不可用")
            if not self.hpi.set_freq(self.conf.device, self.conf.freq_mhz):
                raise RuntimeError(f"调谐失败 {self.conf.freq_mhz:.1f} MHz")
            self.src = AlsaTunerSource(self.conf.device,
                                       card=int(getattr(self.sys, "asi_card", 1)),
                                       rate=int(getattr(self.sys, "asi_rate", 48000)))
            return
        if mode == "mock" or (not mode and self.sys.mock):
            cnr = 34.0 - 3.2 * self.conf.id
            sil = (60.0, 20.0, 14.0) if self.conf.id == 3 else None
            self.src = MockSource(self.conf, self.sys.sample_rate, self.sys.tune_offset_hz,
                                  cnr_db=cnr, level_dbfs=-13.0 - 1.2 * self.conf.id,
                                  silence_period=sil, seed=1000 + self.conf.id)
        else:
            self.src = RTLSource(self.conf.device, self.sys.sample_rate,
                                 self.conf.center_hz - self.sys.tune_offset_hz,
                                 gain_db=self.conf.gain_db, ppm=self.conf.ppm)

    def run(self):
        while not self._stop_evt.is_set():
            if self.src is None:
                try:
                    self._open_source()
                    self.err = ""
                except Exception as e:                     # 驱动/设备缺失
                    self.err = f"接收机不可用: {e}"
                    self._mark_offline()
                    time.sleep(5)
                    continue
            is_audio = isinstance(self.src, AlsaTunerSource)
            n = max(1024, int(getattr(self.sys, "asi_rate", 48000) / 10)) if is_audio \
                else self.sys.block_size
            try:
                raw = self.src.read(n)
            except Exception as e:
                self.err = f"读取失败: {e}"
                self._mark_offline()
                try:
                    self.src.close()
                except Exception:
                    pass
                self.src = None
                time.sleep(2)
                continue
            if raw is None or len(raw) < (n if is_audio else 2 * n):
                time.sleep(0.01)
                continue
            try:
                m = self._asi_metrics(raw) if is_audio else self.dsp.process(raw)
            except Exception as e:
                self.err = f"信号处理异常: {e}"
                time.sleep(0.5)
                continue
            if m:
                self.blocks += 1
                self._update(m)

    def _asi_metrics(self, audio: np.ndarray) -> dict:
        """8921 模式：卡已输出鉴频后音频，这里只算电平和场强。

        载噪比、载波频偏、调制频偏无法从解调后音频还原（卡内已有 AGC 与去加重），
        置为 NaN/0，不做相应判定；场强取自卡的 RF 电平输出（dBµV，天线端）。
        """
        p = float(np.mean(audio.astype(np.float64) ** 2)) + 1e-12
        rf = self.hpi.level(self.conf.device) if self.hpi is not None else None
        return {
            "audio": audio,
            "p_dbfs": 10.0 * np.log10(p),
            "rf_dbuv": rf,
            "cnr_db": float("nan"),
            "offset_hz": 0.0,
            "dev_hz_peak": 0.0,
            "pilot_pct": float("nan"),
        }

    def stop(self):
        """停止采集线程（改频点/停用通道时由 Hub 调用）。"""
        self._stop_evt.set()
        try:
            r = self.rec
            if r is not None and r.state == "recording":
                r.close()
        except Exception:
            pass
        try:
            if self.src is not None:
                self.src.close()
        except Exception:
            pass
        self.src = None

    # ---------- 指标与判定 ----------
    def _update(self, m: dict):
        conf, th = self.conf, self.conf.thresholds
        now = time.time()
        dt = now - self.last_block_ts if self.last_block_ts else self.sys.block_size / self.sys.sample_rate
        dt = min(max(dt, 0.005), 0.2)
        self.last_block_ts = now

        audio = m["audio"]
        if audio is not None and len(audio):
            p = float(np.mean(audio.astype(np.float64) ** 2)) + 1e-12
            alpha = min(1.0, dt / 0.3)
            self.rms_pow += (p - self.rms_pow) * alpha
            pk = 20 * np.log10(float(np.max(np.abs(audio))) + 1e-9)
            self.peak_db = max(pk, self.peak_db - REL_DB_PER_S * dt)
            pcm = np.clip(audio, -1, 1)
            pcm16 = (pcm * 32767).astype(np.int16).tobytes()
            if self.listeners > 0:
                try:
                    self.audio_q.put_nowait(pcm16)
                except queue.Full:
                    self.q_drops += 1
                    try:
                        self.audio_q.get_nowait()
                        self.audio_q.put_nowait(pcm16)
                    except Exception:
                        pass
            if self.rec is not None:
                try:
                    self.rec.write(pcm16)
                except Exception:
                    pass
            self._roll_recording()
        audio_db = 10 * np.log10(max(self.rms_pow, 1e-12))
        dev_pct = m["dev_hz_peak"] / self.sys.target_deviation_hz * 100.0
        self.dev_hold = max(dev_pct, self.dev_hold - 60.0 * dt)

        rf = m.get("rf_dbuv")
        if rf is not None:                       # 8921：卡直接给出天线端 RF 电平
            field = float(rf) + conf.antenna_factor()
            p_dbm = None
            port_dbuv = float(rf)
        else:
            p_dbm = dbfs_to_power(m["p_dbfs"], conf.ref_dbm_at_0dbfs)
            field = power_to_field(p_dbm, conf.antenna_factor())
            port_dbuv = power_to_dbuv_port(p_dbm)

        self.silence_s = 0.0 if audio_db > th.audio_min_dbfs else self.silence_s + dt

        alarms, warns = [], []
        if field < th.field_min_dbuv:
            alarms.append(f"场强 {field:.1f} dBμV/m 低于 {th.field_min_dbuv:.0f}")
        elif field < th.field_warn_dbuv:
            warns.append(f"场强偏低 {field:.1f} dBμV/m")
        cnr = m["cnr_db"]
        if cnr is not None and cnr == cnr and cnr < th.cnr_min_db:
            alarms.append(f"载噪比 {cnr:.1f} dB 偏低")
        if self.silence_s >= th.silence_seconds:
            alarms.append(f"节目静音 {self.silence_s:.0f}s")
        if self.dev_hold > 105.0:
            alarms.append(f"过调制 {self.dev_hold:.0f}%")
        if abs(m["offset_hz"]) > th.offset_max_hz:
            warns.append(f"载波偏移 {m['offset_hz']/1000:.1f} kHz")
        if self.peak_db > th.audio_max_dbfs and self.silence_s == 0:
            warns.append("音频电平接近满幅")

        status = "alarm" if alarms else ("warn" if warns else "ok")

        # ---- 断播判据：静音 / 沙沙声 / 场强过低，持续 offair_seconds ----
        cut = ""
        if field < th.field_cut_dbuv:
            cut = f"场强 {field:.1f} dBμV/m 低于 {th.field_cut_dbuv:.0f}"
        elif audio_db < th.audio_min_dbfs:
            cut = f"节目静音（音频 {audio_db:.1f} dBFS）"
        elif (cnr is not None and cnr == cnr and cnr < th.cnr_min_db
                and self.dev_hold < th.noise_dev_pct):
            cut = f"沙沙声（CNR {cnr:.1f} dB、调制 {self.dev_hold:.0f}%）"
        if cut:
            self.offair_s += dt
            self.offair_reason = cut
        else:
            self.offair_s = 0.0
            self.offair_reason = ""
        offair = self.offair_s >= th.offair_seconds
        if offair:
            alarms.insert(0, f"断播 {self.offair_s:.0f}s：{cut}")
            status = "alarm"

        with self.lock:
            s = self.state
            s.update({
                "name": conf.name, "freq_mhz": conf.freq_mhz,
                "online": True, "status": status, "alarms": alarms, "warns": warns,
                "field_dbuv": round(field, 1), "field_bar": round(field_bar(field), 4),
                "power_dbm": None if p_dbm is None else round(p_dbm, 1), "port_dbuv": round(port_dbuv, 1),
                "p_dbfs": round(m["p_dbfs"], 1),
                "cnr_db": None if m["cnr_db"] != m["cnr_db"] else round(m["cnr_db"], 1),
                "offset_hz": round(m["offset_hz"], 0),
                "dev_pct": round(min(self.dev_hold, 140), 1),
                "dev_khz": round(m["dev_hz_peak"] / 1000.0, 1),
                "audio_dbfs": round(audio_db, 1),
                "peak_dbfs": round(self.peak_db, 1),
                "rms_norm": round(max(0.0, min(1.0, (audio_db + 60.0) / 60.0)), 3),
                "peak_norm": round(max(0.0, min(1.0, (self.peak_db + 60.0) / 60.0)), 3),
                "pilot_pct": None if m["pilot_pct"] != m["pilot_pct"] else round(m["pilot_pct"], 1),
                "stereo": bool(m["pilot_pct"] == m["pilot_pct"] and m["pilot_pct"] > 5.0),
                "silent": self.silence_s >= th.silence_seconds,
                "offair": bool(offair),
                "offair_s": round(self.offair_s, 1),
                "offair_reason": self.offair_reason,
                "updated": now,
                "q_len": self.audio_q.qsize(), "q_drops": self.q_drops, "blocks": self.blocks,
            })
            if now - self.last_trend_s >= 1.0:
                self.last_trend_s = now
                self.trend.append(round(field, 1))
                s["trend"] = list(self.trend)

    def _mark_offline(self):
        with self.lock:
            self.state["online"] = False
            self.state["status"] = "offline"
            self.state["alarms"] = [self.err or "接收机离线"]
            self.state["updated"] = time.time()

    def snapshot(self) -> dict:
        with self.lock:
            s = dict(self.state, trend=list(self.trend))
        r = self.rec
        if r is not None:
            i = r.info()
            if i["active"] or i["encoding"]:
                s["rec"] = i
            else:
                s["rec"] = {"active": False, "error": i.get("error", "")}
                self.rec = None
        else:
            s["rec"] = {"active": False}
        if self.window_blocked:
            s["rec"]["window_blocked"] = True
        return s

    # ---------- 录音 ----------
    def set_window_blocked(self, blocked: bool) -> dict:
        """录音时段调度：时段外收尾当前分段并停止自动续录。"""
        self.window_blocked = bool(blocked)
        if not self.window_blocked:
            return {"blocked": False}
        r = self.rec
        if r is not None and r.state == "recording":
            r.close()                      # 转码在后台进行，采集不受影响
        return {"blocked": True}

    def _roll_recording(self):
        """自动录制：无录音时开新段；本段到时长上限则收尾并立刻开下一段（无缝滚动）。"""
        if not self.auto_rec or self.auto_paused or self.window_blocked:
            return
        r = self.rec
        if r is None or r.state in ("done", "encoding"):
            self.start_record(auto=True)
            return
        if r.duration >= self.segment_seconds:
            r.close()                      # 后台转码，新段立即开始，不中断采集
            self.start_record(auto=True)

    def start_record(self, max_minutes: float = 0, auto: bool = False) -> dict:
        if self.rec is not None and self.rec.state == "recording":
            return self.rec.info()
        name = (f"REC_CH{self.conf.id:02d}_{self.conf.freq_mhz:.1f}MHz_"
                f"{time.strftime('%Y%m%d_%H%M%S')}")
        if auto:
            limit = self.segment_seconds
        else:
            limit = self.rec_max_seconds or (max_minutes * 60 if max_minutes else 0) \
                or self.sys.record_max_minutes * 60
        r = Recorder(os.path.join(self.rec_dir, name), self.sys.capture_rate, 1, float(limit),
                     fmt=self.sys.record_format, bitrate=self.sys.record_bitrate)
        r.open()
        self.rec = r
        return r.info()

    def stop_record(self) -> dict:
        r = self.rec
        if not r:
            return {"active": False}
        self.auto_paused = True            # 人工停止后不再自动续录
        r.close()
        return r.info()
