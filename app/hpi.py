"""ASI8921 调谐卡桥：常驻 hpi_bridge 子进程，提供 RF 电平与调谐控制。

hpi_bridge 由 C 编写（AudioScience HPI 库），每 0.5 s 在 stdout 输出一行 JSON：
    {"ts":..., "t":[{"i":0,"f":94900,"l":24.00,"sm":8192,"sv":0}, ...]}
命令通过 stdin 下发：  T <tuner> <kHz>
"""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time

BRIDGE_BIN = os.environ.get("HPI_BRIDGE_BIN", "/usr/local/bin/hpi_bridge")


class HpiBridge:
    """全局单例：一块卡、多个通道共用同一个桥进程。"""

    _inst = None
    _cls_lock = threading.Lock()

    @classmethod
    def get(cls, tuners: int = 4) -> "HpiBridge":
        with cls._cls_lock:
            if cls._inst is None or not cls._inst.alive():
                cls._inst = HpiBridge(tuners)
            return cls._inst

    def __init__(self, tuners: int = 4):
        self.n = int(tuners)
        self.proc = None
        self.state: dict[int, dict] = {}
        self.err = ""
        self.ts = 0.0
        self.lock = threading.Lock()
        self._wlock = threading.Lock()
        self._start()

    # ---------- 进程与读取 ----------
    def _start(self) -> None:
        try:
            self.proc = subprocess.Popen(
                [BRIDGE_BIN, str(self.n)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, bufsize=1,
            )
            first = self.proc.stdout.readline() if self.proc.stdout else ""
            if '"ok":1' not in (first or ""):
                self.err = "接收卡初始化失败（8921 未就绪）"
                self.close()
                return
            threading.Thread(target=self._reader, daemon=True, name="hpi-bridge").start()
        except Exception as e:                     # 二进制缺失/无卡
            self.err = f"接收卡桥启动失败: {e}"
            self.proc = None

    def _reader(self) -> None:
        try:
            for line in self.proc.stdout:          # type: ignore[union-attr]
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    d = json.loads(line)
                except Exception:
                    continue
                if "t" in d:
                    with self.lock:
                        for it in d["t"]:
                            self.state[int(it["i"])] = it
                        self.ts = time.time()
        except Exception:
            pass

    def alive(self) -> bool:
        return bool(self.proc) and self.proc.poll() is None and not self.err

    def close(self) -> None:
        try:
            if self.proc and self.proc.poll() is None:
                self.proc.terminate()
        except Exception:
            pass
        self.proc = None

    # ---------- 查询与控制 ----------
    def level(self, idx: int):
        """返回该路 RF 电平（dBµV，天线端），无数据返回 None。"""
        with self.lock:
            it = self.state.get(int(idx))
            fresh = (time.time() - self.ts) < 3.0
        if not it or not fresh:
            return None
        try:
            return float(it["l"])
        except Exception:
            return None

    def freq_khz(self, idx: int):
        with self.lock:
            it = self.state.get(int(idx))
        return None if not it else it.get("f")

    def set_freq(self, idx: int, freq_mhz: float) -> bool:
        if not self.alive():
            return False
        try:
            khz = int(round(float(freq_mhz) * 1000.0))
            with self._wlock:                                  # 多通道并发调谐需串行
                self.proc.stdin.write(f"T {int(idx)} {khz}\n")  # type: ignore[union-attr]
                self.proc.stdin.flush()                        # type: ignore[union-attr]
            time.sleep(0.4)                                    # 等锁相环稳定
            return True
        except Exception:
            return False
