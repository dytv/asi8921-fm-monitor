# 基于 Linux 系统的调频广播监测系统（ASI8921 四路接收 + Web 看板）

在 Linux 上通过 **AudioScience ASI8921 四路 AM/FM 调谐卡**同时接收多个调频频点，实时输出
**场强（dBμV/m）**、**多色 LED 音量表**、**静音与断播报警**；网页看板 10 Hz 刷新、历史 1 Hz 落库、
按通道按天写 CSV 日志、**默认自动持续录音**（MP3），每一路的日志与录音都能单独查看、播放、下载、删除。
服务以 systemd 部署，浏览器管理，可无人值守连续运行。

> 本项目与另一个「基于软件无线电技术」的 RTL-SDR 版本是两条独立的产品线：
> 本系统走接收卡（DSP 解调）路线，不依赖 USB 电视棒与 I/Q 采样。

## 1. 快速开始

```bash
python -m pip install -r requirements.txt
python run.py --mock                 # 无硬件：合成信号源，完整界面可跑通
python run.py --host 0.0.0.0 --port 8090    # 接真实接收卡
```

浏览器打开 http://127.0.0.1:8090 。生产环境见第 6 节（或 `DEPLOY_ASI8921.md`）。

```bash
python tools/selftest.py            # 离线自检
```

## 2. 信号链路

```
天线 → ASI8921 调谐卡（卡内 DSP：调谐 / 鉴频 / 去加重）
     ├── ALSA 采集口 hw:8,0,N（48 kHz / 16 bit / 双声道，取左声道）
     │        ├── 浏览器监听（WebSocket PCM 48 kSPS）
     │        └── 录音（WAV 实时落盘 → ffmpeg 转 MP3，按段滚动）
     └── HPI 通道（hpi_bridge 常驻进程，0.5 s 一轮）
              ↘ 频率 / RF 电平(dBµV) / 信号状态 → 场强
```

- 每个调谐器对应一个 ALSA 子设备，`config.yaml` 里 `device` 就是调谐器序号（0–3）。
- 每块 100 ms（4800 帧）；`hpi_bridge` 通过 HPI 库下发调谐命令并读回 RF 电平。
- 场强换算：`E(dBμV/m) = RF 电平(dBμV) + 天线系数 AF(dB/m)`；AF 未实测标定时按半波偶极子估算，
  **要出正式数据必须用标准场强仪标定 AF**。
- 卡输出的是鉴频后音频，**载噪比、载波频偏、调制频偏无法反演**，看板显示「—」，不参与报警判定；
  静音、场强、断播三项照常工作。
- 音量表按音频满幅刻度：0 dBFS 为满幅，绿 < −18、黄 −18 ~ −6、红 > −6 dBFS。

## 3. 看板

- **每个频道占一列**，列内自左向右两根竖条：场强（30–90 dBμV/m，红线为门限）、多色 LED 音量表
  （20 段，绿/黄/红，右侧标 0 / −6 / −18 / −30 / −45 / −60 dBFS 刻度）。
- 列内还有载噪比 / 调制 / 载波偏移 / 导频四行指标（接收卡模式下为「—」）、场强趋势曲线、
  报警文字、监听·录音·详情按钮。
- **显示几路由配置决定**：`config.yaml` 里写了几路（且 `freq_mhz` 有效、`enabled` 不为 false）就显示几列。
- **详情**：点列名或“详情”，出该路历史趋势（场强 / 音频电平 + 峰值等），30 分钟 / 3 小时 / 24 小时，
  超量数据服务端自动按时间桶下采样到 400 点。
- **日志管理**：按通道按天生成 `CH01_94.9MHz_YYYYMMDD_metrics.csv`（1 Hz 一行）与
  `..._events.csv`（状态跳变），可单文件下载或删除，也可清空某路全部日志。
- **录音管理**：每路可单独查看、在线播放、下载、删除录音文件。
- **断播报警**：某路静音（音频 RMS 低于门限）或场强低于下限，**持续预设时间**即弹出报警菜单，
  列出断播通道、原因、场强/音频与持续秒数，同时播放双音警报（浏览器需一次点击授权，
  可用顶栏「铃声 开/关」关闭）；该列红框闪烁，恢复后自动解除。
- **系统设置**（顶栏「系统设置」）：分「全局设置」与「分频道设置」两页。全局可改录音开关、格式、
  码率、分段与保留天数、录音工作时段、报警生效时段、日志保留；分频道可逐路改启用状态、节目名称、
  频点、调谐器序号与各项门限。改完点「保存并应用」即热生效，同时写回 `config.yaml`
  （首次覆盖前自动留 `config.yaml.bak`）。

## 4. 配置（config.yaml）

| 字段 | 含义 |
|---|---|
| `source` | 信号源：`asi` 接收卡 / `mock` 合成源 |
| `asi_card` | 调谐卡对应的 ALSA 卡号（本机固定 **8**，见部署说明第七节） |
| `asi_rate` | 卡输出音频采样率，固定 48000 |
| `asi_tuners` | 卡上调谐器路数（本机 4） |
| `capture_rate` | 派生量：实际音频速率（asi 模式取 `asi_rate`，其余取 `audio_rate`）。录音头、前端播放都用它 |
| `logs_dir` / `retention_days` | 日志目录与保留天数（每小时按保留期清理） |
| `recordings_dir` | 录音目录 |
| `record_format` | `mp3`（默认）/ `ac3` / `wav`；缺 ffmpeg 时自动降级 WAV |
| `record_bitrate` | 码率，本机 `96k`（四路 5 天约 21 GB） |
| `record_auto` | **默认 true：服务启动后每路自动持续录音** |
| `record_segment_minutes` | 自动录音分段长度（默认 30 分钟），到点收尾并立刻开下一段，采集不中断 |
| `record_max_minutes` | 手动录音单次最长时长（默认 120 分钟） |
| `record_retention_days` | 录音保留天数，每小时清理超期文件 |
| `record_window_enabled` / `record_window_start` / `record_window_end` | 录音工作时段：只在窗内自动录，窗外自动收尾当前分段，压缩磁盘占用；支持跨零点 |
| `alarm_window_enabled` / `alarm_window_start` / `alarm_window_end` | 报警生效时段：窗外仍照常监测、写日志，但不弹窗、不响铃 |
| `channels[].device` | **调谐器序号**（0–3），与频点绑定 |
| `channels[].freq_mhz` | 频点；`null` 或 `enabled: false` 的通道不显示、不采集 |
| `channels[].antenna_factor_db` | 天线系数 AF(dB/m)；留空按半波偶极子估算 |
| `channels[].thresholds` | 门限（场强、音频、静音时长、断播时长等），可按频点单独设 |

**磁盘容量**：MP3 96 kbps 单路约 **1.0 GB/天**，四路 5 天约 21 GB；若磁盘充裕可把
`record_retention_days` 放宽到 10 天（约 42 GB）。

## 5. 接口

| 接口 | 说明 |
|---|---|
| `GET /api/metrics` | 全量指标快照（含每路录音状态、`blocks`/`q_drops` 诊断计数） |
| `GET /api/config` | 已启用的通道配置与 `capture_rate` |
| `GET /api/settings` · `POST /api/settings` | 读取 / 应用系统设置，应用后写回 `config.yaml` |
| `GET /api/history/{ch}?minutes=180&max_points=400` | 历史趋势（自动下采样） |
| `GET /api/export.csv?minutes=60` | 全通道明细导出（UTF-8 BOM） |
| `GET /api/logs` · `GET /api/logs/{name}` · `DELETE /api/logs/{name}` · `DELETE /api/logs?ch=` | 日志列表 / 下载 / 删除 / 按通道清空 |
| `POST /api/record/{ch}/start` · `POST /api/record/{ch}/stop` | 开始 / 停止录音（停止后自动转码） |
| `GET /api/recordings` · `GET /api/recordings/{name}` · `DELETE /api/recordings/{name}` | 录音列表 / 播放下载 / 删除 |
| `WS /ws/metrics` | 10 Hz 指标推送 |
| `WS /ws/audio/{ch}` | 48 kSPS / 16 bit 单声道 PCM（100 ms 一块） |

## 6. Linux 部署

接收卡驱动、固件、`hpi_bridge`、systemd 单元与排障步骤全部写在 **`DEPLOY_ASI8921.md`**，
本机（`192.168.20.102`）的现状：

```bash
cat /proc/asound/cards              # 8 [ASI89210]: ASIHPI - ASI8921-0
systemctl status fm-monitor         # 运行状态
journalctl -u fm-monitor -f         # 日志
arecord -D hw:8,0,0 -f S16_LE -r 48000 -c 2 -d 5 /tmp/ch1.wav   # 单路试录
```

- 依赖：`python3-venv / python3-pip / ffmpeg`；驱动为官方 HPI 4.20.59 编译的 `snd-asihpi`。
- 服务单元：`/etc/systemd/system/fm-monitor.service`，监听 `0.0.0.0:8090`，`Restart=always`。
- `ops/install.sh` 是早期一键部署脚本（面向 RTL-SDR 版本），接卡部署请按 `DEPLOY_ASI8921.md` 手工执行。

反向代理（可选，Nginx）：

```nginx
location / {
    proxy_pass http://127.0.0.1:8090;
    proxy_http_version 1.1;
    proxy_set_header Upgrade $http_upgrade;      # WebSocket 必需
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 3600s;
}
```

## 7. 目录

```
run.py              启动入口（--config/--mock/--host/--port）
config.yaml         频点、调谐器序号、门限、日志与录音策略
config.asi.yaml     接收卡部署用的配置模板
app/config.py       配置模型（含 capture_rate、录音/报警时段）
app/hpi.py          HPI 桥接（常驻 hpi_bridge 子进程，调谐 + 读 RF 电平）
app/sources.py      ALSA 采集（AlsaTunerSource）+ 合成信号源（mock）
app/channel.py      单路线程：电平统计、场强折算、门限判定、音频队列、自动分段录音
app/recorder.py     WAV 实时落盘 + ffmpeg 转 MP3/AC-3
app/hub.py          多路调度、SQLite 落库、日志/录音管理与保留期清理
app/main.py         REST + WebSocket
web/                看板（index.html / app.js / style.css）
ops/                fm-monitor.service、hpi_bridge.c、install.sh
tools/              场强标定、离线自检
DEPLOY_ASI8921.md   接收卡部署与排障说明
```

## 8. 已知边界

- **场强是“卡读数 + 天线系数”的折算值**，AF 未经标准场标定时只能看趋势与越限，不能当法定测量数据。
- 载噪比、载波频偏、调制频偏在接收卡模式下不可测（卡内已完成解调与去加重），界面显示「—」。
- 一块卡对外只有一个采集 PCM、四个 subdevice：**不要用 `plughw:8,0` 抓卡**，会独占 subdevice 0，
  把 CH1 顶掉；要抓就写 `hw:8,0,0` ~ `hw:8,0,3`。
- 录音在“录制中”先写 `.part.wav`，停止或分段后转码为 MP3 再删除临时文件，录制中的这一路不出现在
  录音列表里（界面顶部有“自动录制中”提示），避免下载到半成品。
- 采集按 100 ms 一块、前端垫 0.4 s 抖动缓冲；`/api/metrics` 里 `blocks` 每秒应稳定增加约 10，
  `q_drops` 长期为 0，否则说明采集或网络侧有卡顿。
