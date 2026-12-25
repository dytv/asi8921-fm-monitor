"""配置模型：台站频点、接收机与门限。"""
from __future__ import annotations

import math
import os
import shutil
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

import yaml


@dataclass
class Thresholds:
    """报警门限。默认值按地市级城区固定接收点经验值给出。"""
    field_min_dbuv: float = 48.0     # 场强下限（dBμV/m）
    field_warn_dbuv: float = 54.0    # 场强预警
    cnr_min_db: float = 12.0         # 载噪比下限
    audio_min_dbfs: float = -45.0    # 低于此值判为静音/无节目
    audio_max_dbfs: float = -0.5     # 接近或超过 0 dBFS 判为过调制
    offset_max_hz: float = 3000.0    # 载波频偏上限
    silence_seconds: float = 15.0    # 静音持续时间判据
    # 断播（停播）判据：静音 / 沙沙声 / 场强过低 持续 offair_seconds 即弹窗+响铃
    field_cut_dbuv: float = 30.0     # 场强断播门限
    offair_seconds: float = 15.0     # 断播持续时间
    noise_dev_pct: float = 10.0      # 调制低于此值且 CNR 偏低 → 判为“沙沙声”


@dataclass
class ChannelConfig:
    id: int
    name: str
    freq_mhz: float
    device: int = 0                  # RTL-SDR 设备序号
    gain_db: Optional[float] = 40.0  # None = 自动增益（不推荐用于场强测量）
    ppm: float = 0.0                 # 晶振频差修正
    ref_dbm_at_0dbfs: float = -30.0  # 标定常数：使 ADC 满幅正弦的输入功率(dBm)
    antenna_factor_db: Optional[float] = None
    antenna_gain_dbi: float = 2.15   # 半波偶极子
    deemphasis_us: float = 50.0      # 中国/欧洲 50μs，美洲 75μs
    enabled: bool = True
    thresholds: Thresholds = field(default_factory=Thresholds)

    @property
    def center_hz(self) -> float:
        return self.freq_mhz * 1e6

    def antenna_factor(self) -> float:
        """天线系数 AF(dB/m)。未标定时按理想半波偶极子估算。"""
        if self.antenna_factor_db is not None:
            return float(self.antenna_factor_db)
        return 20.0 * math.log10(self.freq_mhz) - self.antenna_gain_dbi - 29.79


@dataclass
class SystemConfig:
    sample_rate: int = 1024000        # 每路采样率，1.024 MSPS 足够 200 kHz 信道
    tune_offset_hz: float = 200000.0  # 偏离频点调谐，规避零中频直流尖峰
    channel_rate: int = 256000       # 抽取后信道速率
    audio_rate: int = 32000          # 音频速率
    target_deviation_hz: float = 75000.0  # 100% 调制对应的频偏
    block_size: int = 32768          # 每次读取的复数样点数（≈32 ms）
    mock: bool = False
    # 信号源："" 按 mock 开关；"asi" = ASI8921 调谐卡（ALSA 音频 + HPI 场强）；"rtl" = RTL-SDR
    source: str = ""
    asi_card: int = 1                # 调谐卡对应的 ALSA 卡号（cat /proc/asound/cards）
    asi_rate: int = 48000            # 卡输出音频采样率
    asi_tuners: int = 4              # 卡上调谐器路数
    logs_dir: str = "logs"           # 各通道日志目录（相对程序目录）
    retention_days: int = 30         # 日志保留天数
    recordings_dir: str = "recordings"   # 录音文件目录
    record_format: str = "mp3"       # mp3 / ac3 / wav（mp3、ac3 需 ffmpeg）
    record_bitrate: str = "192k"     # MP3 或 AC-3 码率
    record_auto: bool = True         # 服务启动后各通道默认自动持续录音
    record_segment_minutes: int = 30  # 自动录音分段长度（分钟），到点无缝切下一段
    record_max_minutes: int = 120    # 手动录音单次最长时长（分钟），到点自动停止
    record_retention_days: int = 10  # 录音保留天数
    # 录音时段：仅在设定时间窗内自动录制，其余时间停止，用于压缩磁盘占用
    record_window_enabled: bool = False
    record_window_start: str = "06:00"   # 含起点
    record_window_end: str = "24:00"     # 不含终点，可写 24:00 表示到当日结束
    # 报警生效时段：仅在该时段内弹窗与响铃（检修、试播时段可静默）
    alarm_window_enabled: bool = False
    alarm_window_start: str = "00:00"
    alarm_window_end: str = "24:00"
    channels: List[ChannelConfig] = field(default_factory=list)

    @property
    def active_channels(self) -> List[ChannelConfig]:
        """只有配置了频点且未显式关闭的通道才参与监测与显示。"""
        return [c for c in self.channels if getattr(c, "enabled", True) and c.freq_mhz]

    @property
    def capture_rate(self) -> int:
        """实际音频采样率：ASI 卡按卡输出速率，其余按内部音频速率。

        录音 WAV 头与前端监听的采样率都必须跟这里一致，否则声音会被拉长/变调。
        """
        if (getattr(self, "source", "") or "").lower() == "asi":
            return int(self.asi_rate or 48000)
        return int(self.audio_rate)

    @property
    def decim_channel(self) -> int:
        return self.sample_rate // self.channel_rate

    @property
    def decim_audio(self) -> int:
        return self.channel_rate // self.audio_rate

    # ---------- 录音时段 ----------
    def record_window(self):
        """返回 (开始分钟, 结束分钟)。格式非法时按全天处理。"""
        def _m(s, default):
            try:
                hh, mm = str(s).strip().split(":")[:2]
                return max(0, min(1440, int(hh) * 60 + int(mm)))
            except Exception:
                return default
        return _m(self.record_window_start, 0), _m(self.record_window_end, 1440)

    def in_record_window(self, ts: float | None = None) -> bool:
        """当前时间是否处于录音时段；支持跨零点（如 22:00-06:00）。"""
        if not self.record_window_enabled:
            return True
        lt = time.localtime(ts if ts is not None else time.time())
        now = lt.tm_hour * 60 + lt.tm_min
        s, e = self.record_window()
        if s == e:
            return True
        if s < e:
            return s <= now < e
        return now >= s or now < e

    def record_window_text(self) -> str:
        if not self.record_window_enabled:
            return "全天"
        s, e = self.record_window()
        fmt = lambda m: "24:00" if m >= 1440 else f"{m // 60:02d}:{m % 60:02d}"
        return f"{fmt(s)}-{fmt(e)}"

    # ---------- 报警生效时段 ----------
    def alarm_window(self):
        def _m(s, default):
            try:
                hh, mm = str(s).strip().split(":")[:2]
                return max(0, min(1440, int(hh) * 60 + int(mm)))
            except Exception:
                return default
        return _m(self.alarm_window_start, 0), _m(self.alarm_window_end, 1440)

    def in_alarm_window(self, ts: float | None = None) -> bool:
        """当前是否处于报警生效时段；未启用时全天有效，支持跨零点。"""
        if not self.alarm_window_enabled:
            return True
        lt = time.localtime(ts if ts is not None else time.time())
        now = lt.tm_hour * 60 + lt.tm_min
        s, e = self.alarm_window()
        if s == e:
            return True
        if s < e:
            return s <= now < e
        return now >= s or now < e

    def alarm_window_text(self) -> str:
        if not self.alarm_window_enabled:
            return "全天"
        s, e = self.alarm_window()
        fmt = lambda m: "24:00" if m >= 1440 else f"{m // 60:02d}:{m % 60:02d}"
        return f"{fmt(s)}-{fmt(e)}"


def _thresholds(d: Dict[str, Any]) -> Thresholds:
    t = Thresholds()
    for k, v in (d or {}).items():
        if hasattr(t, k) and v is not None:
            setattr(t, k, float(v))
    return t


def load_config(path: str) -> SystemConfig:
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    sys_raw = raw.get("system", {})
    cfg = SystemConfig(
        sample_rate=int(sys_raw.get("sample_rate", 1024000)),
        tune_offset_hz=float(sys_raw.get("tune_offset_hz", 200000)),
        channel_rate=int(sys_raw.get("channel_rate", 256000)),
        audio_rate=int(sys_raw.get("audio_rate", 32000)),
        target_deviation_hz=float(sys_raw.get("target_deviation_hz", 75000)),
        block_size=int(sys_raw.get("block_size", 32768)),
        mock=bool(sys_raw.get("mock", False)),
        source=str(sys_raw.get("source", "") or "").lower(),
        asi_card=int(sys_raw.get("asi_card", 1)),
        asi_rate=int(sys_raw.get("asi_rate", 48000)),
        asi_tuners=int(sys_raw.get("asi_tuners", 4)),
        logs_dir=str(sys_raw.get("logs_dir", "logs")),
        retention_days=int(sys_raw.get("retention_days", 30)),
        recordings_dir=str(sys_raw.get("recordings_dir", "recordings")),
        record_format=str(sys_raw.get("record_format", "mp3")).lower(),
        record_bitrate=str(sys_raw.get("record_bitrate", "192k")),
        record_auto=bool(sys_raw.get("record_auto", True)),
        record_segment_minutes=int(sys_raw.get("record_segment_minutes", 30)),
        record_max_minutes=int(sys_raw.get("record_max_minutes", 120)),
        record_retention_days=int(sys_raw.get("record_retention_days", 30)),
        record_window_enabled=bool(sys_raw.get("record_window_enabled", False)),
        record_window_start=str(sys_raw.get("record_window_start", "06:00")),
        record_window_end=str(sys_raw.get("record_window_end", "24:00")),
        alarm_window_enabled=bool(sys_raw.get("alarm_window_enabled", False)),
        alarm_window_start=str(sys_raw.get("alarm_window_start", "00:00")),
        alarm_window_end=str(sys_raw.get("alarm_window_end", "24:00")),
    )
    for item in raw.get("channels", []):
        th = _thresholds(item.pop("thresholds", {}))
        cfg.channels.append(ChannelConfig(thresholds=th, **item))
    cfg.channels.sort(key=lambda c: c.id)
    return cfg


def config_to_dict(cfg: SystemConfig) -> Dict[str, Any]:
    """把配置对象转成可直接写回的字典（system + channels）。"""
    d = asdict(cfg)
    channels = d.pop("channels", [])
    return {"system": d, "channels": channels}


def save_config(cfg: SystemConfig, path: str, backup: bool = True) -> str:
    """把当前配置写回 YAML。首次覆盖前留一份 .bak，返回实际写入路径。"""
    data = config_to_dict(cfg)
    if backup and os.path.exists(path) and not os.path.exists(path + ".bak"):
        try:
            shutil.copy2(path, path + ".bak")
        except OSError:
            pass
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("# 本文件由“系统设置”页面写回；也可手工编辑后重启服务生效。\n")
        yaml.safe_dump(data, f, allow_unicode=True, sort_keys=False, default_flow_style=False)
    os.replace(tmp, path)
    return path
