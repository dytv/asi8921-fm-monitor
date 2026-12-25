"""多路调度、历史存储与各通道日志管理。"""
from __future__ import annotations

import csv
import io
import os
import re
import sqlite3
import threading
import time

from .channel import ChannelWorker
from .recorder import recover_parts

SCHEMA = """
CREATE TABLE IF NOT EXISTS metrics (
  ts INTEGER NOT NULL,
  ch INTEGER NOT NULL,
  field REAL, cnr REAL, audio REAL, peak REAL, dev REAL, offset_hz REAL,
  status TEXT
);
CREATE INDEX IF NOT EXISTS idx_metrics ON metrics(ts, ch);
"""

CSV_HEADER = ["时间", "通道", "频率MHz", "节目", "场强dBuV/m", "CNR_dB", "音频dBFS",
              "峰值dBFS", "调制%", "频偏Hz", "状态"]
EVENT_HEADER = ["时间", "通道", "频率MHz", "级别", "说明"]
NAME_RE = re.compile(r"^CH(?P<ch>\d{2})_.+\.csv$")
LEVEL_CN = {"alarm": "报警", "warn": "预警", "ok": "恢复", "offline": "离线"}

# ---------- 系统设置：允许在线修改的字段与类型 ----------
SYS_FIELDS = {
    "record_auto": bool, "record_format": str, "record_bitrate": str,
    "record_segment_minutes": float, "record_max_minutes": float,
    "record_retention_days": int, "record_window_enabled": bool,
    "record_window_start": str, "record_window_end": str,
    "alarm_window_enabled": bool, "alarm_window_start": str, "alarm_window_end": str,
    "retention_days": int,
}
CH_FIELDS = {
    "enabled": bool, "name": str,
    "freq_mhz": float, "device": int, "gain_db": float, "ppm": float,
    "antenna_factor_db": float, "antenna_gain_dbi": float, "deemphasis_us": float,
}
CH_THRESHOLDS = {
    "field_min_dbuv": float, "field_warn_dbuv": float, "cnr_min_db": float,
    "audio_min_dbfs": float, "audio_max_dbfs": float, "offset_max_hz": float,
    "silence_seconds": float, "field_cut_dbuv": float, "offair_seconds": float,
    "noise_dev_pct": float,
}
RECORD_FORMATS = ("mp3", "ac3", "wav")


def _to_bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on", "开", "是")


def _cast(kind, v, key: str):
    try:
        if kind is bool:
            return _to_bool(v)
        if kind is str:
            s = str(v).strip()
            if not s:
                raise ValueError
            return s
        return kind(v)
    except (TypeError, ValueError):
        raise ValueError(f"参数 {key} 的取值无效：{v!r}")


def _check_hhmm(v: str, key: str):
    try:
        hh, mm = str(v).split(":")[:2]
        h, m = int(hh), int(mm)
        assert 0 <= h <= 24 and 0 <= m < 60 and (h < 24 or m == 0)
    except Exception:
        raise ValueError(f"时间格式须为 HH:MM（{key}={v}）")


class Hub:
    def __init__(self, cfg, db_path: str = "metrics.db", log_dir: str = "logs",
                 rec_dir: str = "recordings", config_path: str | None = None):
        self.cfg = cfg
        self.config_path = config_path
        self.workers = [ChannelWorker(c, cfg) for c in cfg.active_channels]
        self.db_path = db_path
        self.log_dir = log_dir
        self.rec_dir = rec_dir
        self._wlock = threading.RLock()
        self._started = False
        for w in list(self.workers):
            w.rec_dir = rec_dir
            w.rec_max_seconds = float(cfg.record_max_minutes) * 60
            w.auto_rec = bool(cfg.record_auto)
            w.segment_seconds = max(60.0, float(cfg.record_segment_minutes) * 60)
        self._stop = threading.Event()
        self._db_lock = threading.Lock()
        self._conn = None
        self._fh = {}            # (ch, 日期, 类型) -> 文件句柄
        self._prev = {}          # ch -> 上一秒状态，用于生成事件日志
        self._win_blocked = None # 录音时段外标志（None=尚未判定）

    # ---------- 生命周期 ----------
    def start(self):
        os.makedirs(self.log_dir, exist_ok=True)
        os.makedirs(self.rec_dir, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        with self._db_lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()
        self._purge_old_logs()
        self._purge_old_records()
        # 回收上次异常退出遗留的 .part.wav（后台转码，不阻塞启动）
        threading.Thread(target=self._recover_parts, daemon=True,
                         name="recover-parts").start()
        self._tick_window(force=True)     # 按录音时段决定是否立即开录
        for w in list(self.workers):
            w.start()
        self._started = True
        threading.Thread(target=self._persist_loop, daemon=True, name="persist").start()

    def _tick_window(self, force: bool = False):
        """录音时段调度：进入时段恢复自动录制，离开时段收尾当前分段。"""
        blocked = not self.cfg.in_record_window()
        if not force and blocked == self._win_blocked:
            return
        self._win_blocked = blocked
        for w in list(self.workers):
            try:
                w.set_window_blocked(blocked)
            except Exception:
                pass

    def stop(self):
        self._stop.set()
        for w in list(self.workers):
            if w.rec is not None:
                try:
                    w.rec.close()
                except Exception:
                    pass
        for (ch, day, kind), fh in list(self._fh.items()):
            try:
                fh.close()
            except Exception:
                pass
        self._fh.clear()

    # ---------- 对外 ----------
    def snapshot(self) -> dict:
        with self._wlock:
            workers = list(self.workers)
        chans = [w.snapshot() for w in workers]
        return {
            "ts": time.time(),
            "system": {
                "mock": self.cfg.mock,
                "sample_rate": self.cfg.sample_rate,
                "channel_rate": self.cfg.channel_rate,
                "audio_rate": self.cfg.capture_rate,
                "channels": len(chans),
                "online": sum(1 for c in chans if c["online"]),
                "alarm_count": sum(len(c["alarms"]) for c in chans),
                "offair_count": sum(1 for c in chans if c.get("offair")),
                "record_window": {
                    "enabled": bool(self.cfg.record_window_enabled),
                    "text": self.cfg.record_window_text(),
                    "blocked": bool(self._win_blocked),
                },
                "alarm_window": {
                    "enabled": bool(self.cfg.alarm_window_enabled),
                    "text": self.cfg.alarm_window_text(),
                    "active": bool(self.cfg.in_alarm_window()),
                },
            },
            "channels": chans,
        }

    def worker(self, ch_id: int):
        with self._wlock:
            workers = list(self.workers)
        for w in workers:
            if w.conf.id == ch_id:
                return w
        return None

    def conf(self, ch_id: int):
        for c in self.cfg.channels:
            if c.id == ch_id:
                return c
        return None

    # ---------- 系统设置：在线应用 ----------
    def apply_settings(self, payload: dict) -> dict:
        """校验并应用设置页提交的全局参数与分通道参数，随后写回 config.yaml。

        改频点、设备号或启停通道会重建该路采集线程，其余参数（名称、门限、
        增益、录音/报警时段等）热生效，无需重启服务。
        """
        cfg = self.cfg
        system = payload.get("system") or {}
        chans = payload.get("channels") or []

        # ---- 先整体校验，避免半套配置生效 ----
        sys_new, ch_new = {}, []
        for k, kind in SYS_FIELDS.items():
            if k in system and system[k] is not None:
                sys_new[k] = _cast(kind, system[k], k)
        for k in ("record_window_start", "record_window_end",
                  "alarm_window_start", "alarm_window_end"):
            if k in sys_new:
                _check_hhmm(sys_new[k], k)
        if "record_format" in sys_new:
            fmt = sys_new["record_format"].lower()
            if fmt not in RECORD_FORMATS:
                raise ValueError(f"录音格式须为 {'/'.join(RECORD_FORMATS)}")
            sys_new["record_format"] = fmt
        for key in ("record_segment_minutes", "record_max_minutes"):
            if key in sys_new and sys_new[key] < 1:
                raise ValueError(f"{key} 至少为 1 分钟")
        for key in ("record_retention_days", "retention_days"):
            if key in sys_new and sys_new[key] < 1:
                raise ValueError(f"{key} 至少为 1 天")

        for item in chans:
            try:
                cid = int(item.get("id"))
            except (TypeError, ValueError):
                raise ValueError("通道设置缺少 id")
            conf = self.conf(cid)
            if conf is None:
                raise ValueError(f"CH{cid} 不在配置中")
            vals, ths = {}, {}
            for k, kind in CH_FIELDS.items():
                if k in item and item[k] is not None:
                    vals[k] = _cast(kind, item[k], k)
            for k, kind in CH_THRESHOLDS.items():
                if k in item and item[k] is not None:
                    ths[k] = _cast(kind, item[k], k)
            freq = vals.get("freq_mhz", conf.freq_mhz)
            if vals.get("enabled", conf.enabled) and not (76.0 <= float(freq) <= 108.0):
                raise ValueError(f"CH{cid} 频率 {freq} MHz 超出 76–108 MHz 范围")
            dev = vals.get("device", conf.device)
            if vals.get("enabled", conf.enabled) and not (0 <= dev <= 15):
                raise ValueError(f"CH{cid} 设备号 {dev} 无效")
            fmin = ths.get("field_min_dbuv", conf.thresholds.field_min_dbuv)
            fwarn = ths.get("field_warn_dbuv", conf.thresholds.field_warn_dbuv)
            if fwarn <= fmin:
                raise ValueError(f"CH{cid} 场强预警门限须高于报警门限")
            ch_new.append((conf, vals, ths))

        # ---- 应用全局参数 ----
        for k, v in sys_new.items():
            setattr(cfg, k, v)
        self._sync_workers()

        # ---- 应用通道参数 ----
        restarted = []
        with self._wlock:
            for conf, vals, ths in ch_new:
                was = (conf.enabled, conf.freq_mhz, conf.device)
                for k, v in vals.items():
                    setattr(conf, k, v)
                for k, v in ths.items():
                    setattr(conf.thresholds, k, v)
                if was != (conf.enabled, conf.freq_mhz, conf.device):
                    restarted.append(conf.id)
            if restarted:
                self._rebuild_workers(restarted)

        self._tick_window(force=True)      # 录音时段可能已改，立即重算
        saved = None
        if self.config_path:
            from .config import save_config
            try:
                saved = save_config(cfg, self.config_path)
            except Exception as e:         # 写盘失败不影响内存配置生效
                return {"ok": True, "saved": None, "restarted": restarted,
                        "warning": f"配置已生效但写盘失败：{e}"}
        return {"ok": True, "saved": saved, "restarted": restarted}

    def _sync_workers(self) -> None:
        """把全局的录音参数下发到全部采集线程。"""
        cfg = self.cfg
        with self._wlock:
            workers = list(self.workers)
        for w in workers:
            w.rec_dir = self.rec_dir
            w.rec_max_seconds = float(cfg.record_max_minutes) * 60
            w.auto_rec = bool(cfg.record_auto)
            w.segment_seconds = max(60.0, float(cfg.record_segment_minutes) * 60)

    def _rebuild_workers(self, ch_ids) -> None:
        """按新频点/设备号/启停状态重建指定通道的采集线程（调用方持有 _wlock）。"""
        want = {c.id: c for c in self.cfg.active_channels}
        for cid in ch_ids:
            old = next((w for w in self.workers if w.conf.id == cid), None)
            if old is not None:
                self.workers.remove(old)
                old.stop()
                try:
                    old.join(timeout=2.0)
                except Exception:
                    pass
            conf = want.get(cid)
            if conf is None:                # 已停用
                continue
            w = ChannelWorker(conf, self.cfg)
            w.rec_dir = self.rec_dir
            w.rec_max_seconds = float(self.cfg.record_max_minutes) * 60
            w.auto_rec = bool(self.cfg.record_auto)
            w.segment_seconds = max(60.0, float(self.cfg.record_segment_minutes) * 60)
            w.set_window_blocked(not self.cfg.in_record_window())
            if self._started:
                w.start()
            self.workers.append(w)
        self.workers.sort(key=lambda w: w.conf.id)

    def history(self, ch_id: int, minutes: int = 10, max_points: int = 600) -> list:
        """返回时间序列；行数超过 max_points 时按时间桶取平均，便于前端画 24 小时曲线。"""
        t0 = int(time.time() - minutes * 60)
        with self._db_lock:
            cur = self._conn.execute(
                "SELECT ts, field, cnr, audio, peak, dev, offset_hz, status FROM metrics "
                "WHERE ch=? AND ts>=? ORDER BY ts", (ch_id, t0))
            rows = cur.fetchall()
        cols = ["ts", "field", "cnr", "audio", "peak", "dev", "offset_hz", "status"]
        if len(rows) <= max_points:
            return [dict(zip(cols, r)) for r in rows]
        step = len(rows) / max_points
        out = []
        for i in range(max_points):
            seg = rows[int(i * step):int((i + 1) * step)] or [rows[-1]]
            rec = {"ts": seg[len(seg) // 2][0], "status": seg[-1][7]}
            for j in (1, 2, 3, 4, 5, 6):
                vals = [r[j] for r in seg if r[j] is not None]
                rec[cols[j]] = round(sum(vals) / len(vals), 2) if vals else None
            out.append(rec)
        return out

    def export_csv(self, minutes: int = 60) -> str:
        """导出全部通道指标明细（内存拼装，用于临时快查）。"""
        t0 = int(time.time() - minutes * 60)
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(CSV_HEADER)
        names = {c.conf.id: c.conf.name for c in self.workers}
        freqs = {c.conf.id: c.conf.freq_mhz for c in self.workers}
        with self._db_lock:
            cur = self._conn.execute(
                "SELECT ts, ch, field, cnr, audio, peak, dev, offset_hz, status "
                "FROM metrics WHERE ts>=? ORDER BY ts, ch", (t0,))
            for r in cur.fetchall():
                w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r[0])),
                            r[1], freqs.get(r[1], ""), names.get(r[1], ""),
                            "" if r[2] is None else f"{r[2]:.1f}",
                            "" if r[3] is None else f"{r[3]:.1f}",
                            "" if r[4] is None else f"{r[4]:.1f}",
                            "" if r[5] is None else f"{r[5]:.1f}",
                            "" if r[6] is None else f"{r[6]:.0f}",
                            "" if r[7] is None else f"{r[7]:.0f}", r[8]])
        return buf.getvalue()

    # ---------- 日志管理 ----------
    def list_logs(self) -> list:
        out = []
        if not os.path.isdir(self.log_dir):
            return out
        for name in sorted(os.listdir(self.log_dir), reverse=True):
            p = os.path.join(self.log_dir, name)
            if not os.path.isfile(p) or not name.lower().endswith(".csv"):
                continue
            m = NAME_RE.match(name)
            st = os.stat(p)
            out.append({"name": name, "ch": int(m.group("ch")) if m else None,
                        "size": st.st_size, "mtime": st.st_mtime})
        return out

    def log_path(self, name: str):
        """只接受日志目录内已存在的文件名，避免路径穿越。"""
        if os.path.basename(name) != name:
            return None
        p = os.path.join(self.log_dir, name)
        return p if os.path.isfile(p) else None

    def delete_log(self, name: str) -> bool:
        p = self.log_path(name)
        if not p:
            return False
        for (ch, day, kind), fh in list(self._fh.items()):
            if fh.name == p:
                try:
                    fh.close()
                except Exception:
                    pass
                self._fh.pop((ch, day, kind), None)
        try:
            os.remove(p)
            return True
        except OSError:
            return False

    def clear_channel_logs(self, ch_id: int) -> int:
        n = 0
        for f in self.list_logs():
            if f["ch"] == ch_id and self.delete_log(f["name"]):
                n += 1
        return n

    # ---------- 落库与写日志 ----------
    def _log_file(self, ch_id: int, freq: float, day: str, kind: str):
        key = (ch_id, day, kind)
        fh = self._fh.get(key)
        if fh:
            return fh
        os.makedirs(self.log_dir, exist_ok=True)
        name = f"CH{ch_id:02d}_{freq:.1f}MHz_{day}_{kind}.csv"
        path = os.path.join(self.log_dir, name)
        new = not os.path.exists(path)
        fh = open(path, "a", encoding="utf-8-sig", newline="")
        if new:
            csv.writer(fh).writerow(CSV_HEADER if kind == "metrics" else EVENT_HEADER)
        # 日期翻页时关掉旧句柄
        for k in [k for k in self._fh if k[0] == ch_id and k[2] == kind and k[1] != day]:
            try:
                self._fh.pop(k).close()
            except Exception:
                pass
        self._fh[key] = fh
        return fh

    def _persist_loop(self):
        last_purge = time.time()
        last_win = 0.0
        while not self._stop.is_set():
            time.sleep(1.0)
            if time.time() - last_win > 5:           # 每 5 s 核对一次录音时段
                last_win = time.time()
                try:
                    self._tick_window()
                except Exception:
                    pass
            if time.time() - last_purge > 3600:      # 每小时按保留期清理日志与录音
                last_purge = time.time()
                try:
                    self._purge_old_logs()
                    self._purge_old_records()
                except Exception:
                    pass
            ts = int(time.time())
            clock = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
            day = time.strftime("%Y%m%d", time.localtime(ts))
            rows = []
            for w in list(self.workers):
                s = w.snapshot()
                rows.append((ts, s["id"], s["field_dbuv"], s["cnr_db"], s["audio_dbfs"],
                             s["peak_dbfs"], s["dev_pct"], s["offset_hz"], s["status"]))
                try:
                    fh = self._log_file(s["id"], s["freq_mhz"], day, "metrics")
                    csv.writer(fh).writerow([
                        clock, s["id"], f"{s['freq_mhz']:.1f}", s["name"],
                        "" if s["field_dbuv"] is None else f"{s['field_dbuv']:.1f}",
                        "" if s["cnr_db"] is None else f"{s['cnr_db']:.1f}",
                        f"{s['audio_dbfs']:.1f}", f"{s['peak_dbfs']:.1f}",
                        f"{s['dev_pct']:.0f}",
                        "" if s["offset_hz"] is None else f"{s['offset_hz']:.0f}",
                        s["status"]])
                    fh.flush()
                    # 状态变化写事件日志
                    prev = self._prev.get(s["id"])
                    if prev != s["status"]:
                        self._prev[s["id"]] = s["status"]
                        msg = (s["alarms"] or s["warns"] or ["指标恢复正常"])[0]
                        ev = self._log_file(s["id"], s["freq_mhz"], day, "events")
                        csv.writer(ev).writerow([clock, s["id"], f"{s['freq_mhz']:.1f}",
                                                 LEVEL_CN.get(s["status"], s["status"]), msg])
                        ev.flush()
                except Exception:
                    pass
            with self._db_lock:
                try:
                    self._conn.executemany(
                        "INSERT INTO metrics(ts,ch,field,cnr,audio,peak,dev,offset_hz,status) "
                        "VALUES (?,?,?,?,?,?,?,?,?)", rows)
                    self._conn.commit()
                except Exception:
                    pass

    def _purge_old_logs(self):
        days = max(1, int(self.cfg.retention_days))
        limit = time.time() - days * 86400
        for f in self.list_logs():
            if f["mtime"] < limit:
                self.delete_log(f["name"])

    # ---------- 录音管理 ----------
    REC_EXT = (".mp3", ".ac3", ".wav")

    def _bpf(self) -> float:
        """按码率估算字节/秒，用于列表里的时长显示。"""
        br = str(self.cfg.record_bitrate).strip().lower()
        try:
            kbps = float(br.rstrip("k")) if br.endswith("k") else float(br) / 1000.0
        except ValueError:
            kbps = 192.0
        if kbps <= 0:
            kbps = 192.0
        return kbps * 1000.0 / 8.0

    def list_records(self) -> list:
        out = []
        if not os.path.isdir(self.rec_dir):
            return out
        bps = self._bpf()
        for name in sorted(os.listdir(self.rec_dir), reverse=True):
            p = os.path.join(self.rec_dir, name)
            if ".part." in name or not os.path.isfile(p) or not name.lower().endswith(self.REC_EXT):
                continue
            m = re.match(r"^REC_CH(?P<ch>\d{2})_", name)
            st = os.stat(p)
            ext = os.path.splitext(name)[1].lower()
            if ext == ".wav":
                secs = max(0, st.st_size - 44) / 2.0 / self.cfg.capture_rate
            else:
                secs = st.st_size / bps
            out.append({"name": name, "ch": int(m.group("ch")) if m else None,
                        "size": st.st_size, "mtime": st.st_mtime,
                        "format": ext.lstrip("."), "seconds": round(secs, 1)})
        return out

    def record_path(self, name: str):
        if os.path.basename(name) != name or ".part." in name or not name.lower().endswith(self.REC_EXT):
            return None
        p = os.path.join(self.rec_dir, name)
        return p if os.path.isfile(p) else None

    def start_record(self, ch_id: int, minutes: float = 0) -> dict:
        w = self.worker(ch_id)
        if w is None:
            return {}
        w.auto_paused = False              # 人工开始 = 恢复自动续录
        return w.start_record(minutes)

    def stop_record(self, ch_id: int) -> dict:
        w = self.worker(ch_id)
        return w.stop_record() if w else {}

    def delete_record(self, name: str) -> bool:
        p = self.record_path(name)
        if not p:
            return False
        # 正在录制或转码的文件不允许删除
        for w in list(self.workers):
            if w.rec is not None and w.rec.state != "done" \
                    and os.path.abspath(w.rec.path) == os.path.abspath(p):
                return False
        try:
            os.remove(p)
            return True
        except OSError:
            return False

    def clear_channel_records(self, ch_id: int) -> int:
        return sum(1 for f in self.list_records() if f["ch"] == ch_id and self.delete_record(f["name"]))

    def _purge_old_records(self):
        days = max(1, int(self.cfg.record_retention_days))
        limit = time.time() - days * 86400
        for f in self.list_records():
            if f["mtime"] < limit:
                self.delete_record(f["name"])
        # 旧遗留分段（.part.wav）同样受保留期约束，避免占满磁盘
        try:
            for name in os.listdir(self.rec_dir):
                if not name.endswith(".part.wav"):
                    continue
                p = os.path.join(self.rec_dir, name)
                if os.path.isfile(p) and os.path.getmtime(p) < limit:
                    os.remove(p)
        except OSError:
            pass

    def _recover_parts(self):
        """周期性回收遗留分段：正常关机/重启/异常退出都会留下 .part.wav。"""
        while True:
            try:
                n = recover_parts(self.rec_dir, self.cfg.record_format,
                                  self.cfg.record_bitrate, min_age=300.0)
                if n:
                    print(f"[record] 回收遗留分段 {n} 个", flush=True)
            except Exception as e:
                print(f"[record] 遗留分段回收失败: {e}", flush=True)
            time.sleep(300)
