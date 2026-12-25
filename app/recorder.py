"""单路音频录音。

录制期先以 WAV（PCM 32 kHz 16 bit）实时落盘：掉电/异常也不会丢数据，且可在录制中直接播放；
停止录音后由 ffmpeg 后台转码为 MP3 或 AC-3（体积约 1/12），转码完成后删除临时 WAV。
ffmpeg 不可用时保持 WAV，功能不受影响。
"""
from __future__ import annotations

import os
import shutil
import struct
import subprocess
import threading
import time

# 目标格式 → (ffmpeg 编码器, 封装格式, 文件后缀, MIME)
FORMATS = {
    "mp3": ("libmp3lame", "mp3", ".mp3", "audio/mpeg"),
    "ac3": ("ac3", "ac3", ".ac3", "audio/ac3"),
    "wav": (None, "wav", ".wav", "audio/wav"),
}
_probe_cache = {}


def _ffmpeg_bin() -> str:
    return shutil.which("ffmpeg") or ""


def ffmpeg_ready(codec: str) -> bool:
    if codec in _probe_cache:
        return _probe_cache[codec]
    ok = False
    exe = _ffmpeg_bin()
    if exe:
        try:
            out = subprocess.run([exe, "-hide_banner", "-encoders"], capture_output=True,
                                 text=True, timeout=8).stdout
            ok = codec in out
        except Exception:
            ok = False
    _probe_cache[codec] = ok
    return ok


def _wav_header(channels: int, rate: int, bits: int) -> bytes:
    block = channels * bits // 8
    return (b"RIFF" + struct.pack("<I", 36) + b"WAVEfmt " + struct.pack("<I", 16)
            + struct.pack("<HHIIHH", 1, channels, rate, rate * block, block, bits)
            + b"data" + struct.pack("<I", 0))


class Recorder:
    def __init__(self, stem: str, rate: int, channels: int = 1, max_seconds: float = 7200,
                 fmt: str = "mp3", bitrate: str = "192k"):
        self.rate = rate
        self.channels = channels
        self.max_seconds = max_seconds
        self.bitrate = bitrate
        self.fmt = fmt if fmt in FORMATS else "mp3"
        if self.fmt != "wav" and not ffmpeg_ready(FORMATS[self.fmt][0]):
            self.fmt = "wav"                     # 无 ffmpeg 时保持 WAV
        self.path = stem + FORMATS[self.fmt][2]
        self.tmp_path = None if self.fmt == "wav" else stem + ".part.wav"
        self.frames = 0
        self.started = time.time()
        self.stopped = 0.0
        self.state = "idle"                      # idle / recording / encoding / done
        self.error = ""
        self._fh = None
        self._lock = threading.Lock()

    # ---------- 录制 ----------
    def open(self):
        target = self.tmp_path or self.path
        os.makedirs(os.path.dirname(target), exist_ok=True)
        self._fh = open(target, "wb")
        self._fh.write(_wav_header(self.channels, self.rate, 16))
        self._fh.flush()
        self.state = "recording"

    def write(self, pcm: bytes):
        with self._lock:
            if self.state != "recording" or not self._fh:
                return
            try:
                self._fh.write(pcm)
            except (OSError, ValueError):
                self._close_file_locked()
                return
            self.frames += len(pcm) // 2 // self.channels
            if self.frames % 200 == 0:           # 约 0.3 s 刷一次盘，可边录边播
                self._flush_locked()
                if self.duration >= self.max_seconds:
                    self._close_file_locked()

    def _flush_locked(self):
        if not self._fh:
            return
        try:
            self._patch_header()
            self._fh.flush()
        except Exception:
            pass

    def _patch_header(self):
        data = self.frames * 2 * self.channels
        pos = self._fh.tell()
        self._fh.seek(4)
        self._fh.write(struct.pack("<I", 36 + data))
        self._fh.seek(40)
        self._fh.write(struct.pack("<I", data))
        self._fh.seek(pos)

    def _close_file_locked(self):
        if self._fh:
            self._flush_locked()
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None
        self.stopped = time.time()
        if self.tmp_path and os.path.exists(self.tmp_path):
            self.state = "encoding"
            threading.Thread(target=self._encode, daemon=True,
                             name=f"enc-{os.path.basename(self.path)}").start()
        else:
            self.state = "done"

    def close(self):
        with self._lock:
            if self.state == "recording":
                self._close_file_locked()

    # ---------- 转码 ----------
    def _encode(self):
        codec, muxer = FORMATS[self.fmt][0], FORMATS[self.fmt][1]
        cmd = [_ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-y",
               "-i", self.tmp_path, "-c:a", codec, "-b:a", self.bitrate, "-f", muxer, self.path]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=1800)
            os.remove(self.tmp_path)
        except Exception as e:                   # 转码失败则保留 WAV，数据不丢
            self.error = f"转码失败，已保留 WAV: {e}"
            self.path = self.tmp_path
            self.fmt = "wav"
        finally:
            self.state = "done"

    # ---------- 信息 ----------
    @property
    def duration(self) -> float:
        return self.frames / float(self.rate)

    def info(self) -> dict:
        return {
            "name": os.path.basename(self.path),
            "format": self.fmt,
            "seconds": round(self.duration, 1),
            "started": self.started,
            "active": self.state == "recording",
            "encoding": self.state == "encoding",
            "error": self.error,
        }
