"""HTTP / WebSocket 服务：指标推送、音频监听、历史趋势、各通道日志管理。"""
from __future__ import annotations

import asyncio
import json
import os
import queue
from contextlib import asynccontextmanager
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse

from .config import load_config
from .hub import Hub

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB_DIR = os.path.join(BASE_DIR, "web")
CONFIG_PATH = os.environ.get("FM_CONFIG", os.path.join(BASE_DIR, "config.yaml"))
DB_PATH = os.environ.get("FM_DB", os.path.join(BASE_DIR, "metrics.db"))

CFG = load_config(CONFIG_PATH)
if os.environ.get("FM_MOCK") == "1":
    CFG.mock = True
LOG_DIR = os.path.join(BASE_DIR, CFG.logs_dir)
REC_DIR = os.path.join(BASE_DIR, CFG.recordings_dir)
HUB = Hub(CFG, DB_PATH, LOG_DIR, REC_DIR, config_path=CONFIG_PATH)


@asynccontextmanager
async def lifespan(app: FastAPI):
    HUB.start()
    yield
    HUB.stop()


app = FastAPI(title="基于 Linux 系统的调频广播监测系统", version="1.1", lifespan=lifespan)


@app.get("/")
async def index():
    return FileResponse(os.path.join(WEB_DIR, "index.html"))


@app.get("/app.js")
async def js():
    return FileResponse(os.path.join(WEB_DIR, "app.js"), media_type="application/javascript")


@app.get("/style.css")
async def css():
    return FileResponse(os.path.join(WEB_DIR, "style.css"), media_type="text/css")


@app.get("/api/config")
async def api_config():
    return {
        "mock": CFG.mock,
        "sample_rate": CFG.sample_rate,
        "channel_rate": CFG.channel_rate,
        "audio_rate": CFG.audio_rate,
        "capture_rate": CFG.capture_rate,
        "logs_dir": CFG.logs_dir,
        "channels": [
            {"id": c.id, "name": c.name, "freq_mhz": c.freq_mhz, "device": c.device,
             "af_db": round(c.antenna_factor(), 2), "ref_dbm": c.ref_dbm_at_0dbfs,
             "field_min": c.thresholds.field_min_dbuv,
             "field_warn": c.thresholds.field_warn_dbuv,
             "cnr_min": c.thresholds.cnr_min_db}
            for c in CFG.active_channels
        ],
    }


@app.get("/api/metrics")
async def api_metrics():
    return HUB.snapshot()


# ---------------- 系统设置（全局 + 分通道） ----------------
SYS_SETTING_KEYS = [
    "record_auto", "record_format", "record_bitrate",
    "record_segment_minutes", "record_max_minutes", "record_retention_days",
    "record_window_enabled", "record_window_start", "record_window_end",
    "alarm_window_enabled", "alarm_window_start", "alarm_window_end",
    "retention_days",
]
CH_SETTING_KEYS = [
    "id", "enabled", "name", "freq_mhz", "device", "gain_db", "ppm",
    "antenna_factor_db", "antenna_gain_dbi", "deemphasis_us",
]


@app.get("/api/settings")
async def api_settings_get():
    """返回当前可编辑的全部设置项（全局 + 每个通道）。"""
    channels = []
    for c in CFG.channels:
        item = {k: getattr(c, k) for k in CH_SETTING_KEYS}
        item["af_db"] = round(c.antenna_factor(), 2) if c.freq_mhz else None
        item["thresholds"] = {k: getattr(c.thresholds, k) for k in
                              ("field_min_dbuv", "field_warn_dbuv", "cnr_min_db",
                               "audio_min_dbfs", "silence_seconds", "field_cut_dbuv",
                               "offair_seconds", "noise_dev_pct")}
        channels.append(item)
    return {
        "system": {k: getattr(CFG, k) for k in SYS_SETTING_KEYS},
        "channels": channels,
        "meta": {
            "mock": CFG.mock, "logs_dir": CFG.logs_dir,
            "recordings_dir": CFG.recordings_dir, "config_path": CONFIG_PATH,
            "sample_rate": CFG.sample_rate, "audio_rate": CFG.audio_rate,
            "capture_rate": CFG.capture_rate,
        },
    }


@app.post("/api/settings")
async def api_settings_post(payload: dict):
    """应用设置：参数热生效，改频点/设备号/启停通道会重建该路采集线程，并写回 config.yaml。"""
    try:
        return HUB.apply_settings(payload)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"应用设置失败：{e}")


@app.get("/api/history/{ch_id}")
async def api_history(ch_id: int, minutes: int = 60, max_points: int = 600):
    return {"ch": ch_id, "minutes": minutes, "max_points": max_points,
            "rows": HUB.history(ch_id, minutes, max_points)}


@app.get("/api/export.csv")
async def api_export(minutes: int = 60):
    csv_text = HUB.export_csv(minutes)
    return PlainTextResponse(
        content="\ufeff" + csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="fm-monitor-{minutes}min.csv"'},
    )


# ---------------- 各通道日志 ----------------
@app.get("/api/logs")
async def api_logs():
    files = HUB.list_logs()
    names = {c.id: c.name for c in CFG.active_channels}
    for f in files:
        f["name_cn"] = names.get(f["ch"], "")
    return {"dir": CFG.logs_dir, "retention_days": CFG.retention_days, "files": files}


@app.get("/api/logs/{name}")
async def api_log_download(name: str):
    p = HUB.log_path(name)
    if not p:
        raise HTTPException(status_code=404, detail="日志不存在")
    return FileResponse(p, media_type="text/csv",
                        headers={"Content-Disposition":
                                 f"attachment; filename*=UTF-8''{quote(name)}"})


@app.delete("/api/logs/{name}")
async def api_log_delete(name: str):
    if not HUB.delete_log(name):
        raise HTTPException(status_code=404, detail="日志不存在")
    return {"ok": True, "name": name}


@app.delete("/api/logs")
async def api_log_clear(ch: int):
    n = HUB.clear_channel_logs(ch)
    return {"ok": True, "ch": ch, "deleted": n}


# ---------------- 录音 ----------------
@app.post("/api/record/{ch_id}/start")
async def api_record_start(ch_id: int, minutes: float = 0):
    info = HUB.start_record(ch_id, minutes)
    if not info:
        raise HTTPException(status_code=404, detail="通道不存在")
    return info


@app.post("/api/record/{ch_id}/stop")
async def api_record_stop(ch_id: int):
    info = HUB.stop_record(ch_id)
    return info or {"active": False}


@app.get("/api/recordings")
async def api_recordings():
    names = {c.id: c.name for c in CFG.active_channels}
    files = HUB.list_records()
    for f in files:
        f["name_cn"] = names.get(f["ch"], "")
    return {"dir": CFG.recordings_dir, "retention_days": CFG.record_retention_days,
            "max_minutes": CFG.record_max_minutes, "format": CFG.record_format,
            "bitrate": CFG.record_bitrate, "auto": CFG.record_auto,
            "window_enabled": CFG.record_window_enabled,
            "window_text": CFG.record_window_text(),
            "segment_minutes": CFG.record_segment_minutes, "files": files}


@app.get("/api/recordings/{name}")
async def api_record_file(name: str):
    p = HUB.record_path(name)
    if not p:
        raise HTTPException(status_code=404, detail="录音文件不存在")
    ext = os.path.splitext(name)[1].lower()
    mime = {".mp3": "audio/mpeg", ".ac3": "audio/ac3", ".wav": "audio/wav"}.get(ext, "application/octet-stream")
    return FileResponse(p, media_type=mime, filename=name,
                        headers={"Accept-Ranges": "bytes"})


@app.delete("/api/recordings/{name}")
async def api_record_delete(name: str):
    if not HUB.delete_record(name):
        raise HTTPException(status_code=404, detail="录音不存在或正在录制")
    return {"ok": True, "name": name}


@app.delete("/api/recordings")
async def api_record_clear(ch: int):
    return {"ok": True, "ch": ch, "deleted": HUB.clear_channel_records(ch)}


# ---------------- 实时通道 ----------------
@app.websocket("/ws/metrics")
async def ws_metrics(ws: WebSocket):
    await ws.accept()
    try:
        while True:
            await ws.send_text(json.dumps(HUB.snapshot(), ensure_ascii=False))
            await asyncio.sleep(0.1)
    except (WebSocketDisconnect, RuntimeError):
        pass


@app.websocket("/ws/audio/{ch_id}")
async def ws_audio(ws: WebSocket, ch_id: int):
    await ws.accept()
    w = HUB.worker(ch_id)
    if w is None:
        await ws.close()
        return
    try:
        while True:
            try:
                w.audio_q.get_nowait()          # 丢弃积压，从最新一块开始播
            except queue.Empty:
                break

        w.listeners += 1
        while True:
            try:
                chunk = await asyncio.to_thread(w.audio_q.get, True, 0.2)
            except queue.Empty:
                continue
            await ws.send_bytes(chunk)
            # 队列有积压时一次多发几块，避免每秒 10 次线程往返把节拍拉长
            for _ in range(8):
                try:
                    more = w.audio_q.get_nowait()
                except queue.Empty:
                    break
                await ws.send_bytes(more)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        w.listeners = max(0, w.listeners - 1)
        while True:                             # 收尾清队，避免下个监听者听到旧音频
            try:
                w.audio_q.get_nowait()
            except queue.Empty:
                break
