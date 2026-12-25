# 部署说明：基于 Linux 系统的调频广播监测系统

目标机：`192.168.20.102`（Ubuntu 26.04 LTS / 内核 7.0.0-48 / Python 3.14.4 / 4 核 / 内存 7 GB）
接收卡：AudioScience **ASI8921**（PCI，4 路 AM/FM 调谐器，DSP TMS320C6713，S/N 44640）

## 一、接收卡与驱动

| 项目 | 说明 |
| --- | --- |
| 内核自带驱动 | `snd-asihpi 4.14.03` 探测失败（`hpioctl.c adapter_probe failed`），不可用 |
| 采用的驱动 | 官方 HPI 包 `hpklinux_4.20.59`，源码在 `/opt/asihpi-4.20.59` |
| 模块安装位置 | `/lib/modules/7.0.0-48-generic/updates/snd-asihpi.ko`（`make install` + `depmod -a`） |
| 固件 | `/lib/firmware/asihpi/4.20/dsp*.bin`（含 `dsp8900.bin`） |
| 开机加载 | `/etc/modules-load.d/asihpi.conf` 内含 `snd-asihpi` |
| 用户态库 | `/opt/asihpi-4.20.59/hpi-lib/libhpi.so`（桥接程序用 rpath 链接） |

验证：

```bash
cat /proc/asound/cards        # 应出现 "8 [ASI89210]: ASIHPI - ASI8921-0"
arecord -l                    # device 0 下应有 subdevice 0..3，分别对应调谐器 0..3
dmesg | grep -i asihpi        # 应出现 "Probe succeeded for ASI8921 HPI index 0"
```

> 曾遇问题：内核自带驱动 + 缺固件路径 `asihpi/4.20/` 都会导致 `adapter_probe failed`；
> 装官方 4.20.59 并把固件放到 `asihpi/4.20/` 后才正常。

## 二、桥接程序 `hpi_bridge`

- 位置：`/usr/local/bin/hpi_bridge`，源码 `~/mmio/hpi_bridge.c`
- 职责：常驻进程，向卡下发调谐命令、每 0.5 s 读回 4 路“频率 + RF 电平 + 状态”，以 JSON 行输出到 stdout
- 编译：

```bash
gcc -O2 -o hpi_bridge hpi_bridge.c \
    -I/opt/asihpi-4.20.59/hpi-lib -L/opt/asihpi-4.20.59/hpi-lib -lhpi -lm \
    -Wl,-rpath,/opt/asihpi-4.20.59/hpi-lib
```

## 三、系统本体

| 项目 | 说明 |
| --- | --- |
| 代码目录 | `/home/dytv/fm-monitor` |
| 虚拟环境 | `/home/dytv/fm-monitor/.venv`（numpy 2.5.5 / scipy 1.18.1 / fastapi 0.168.4） |
| 配置 | `config.yaml`：`source: asi`、`asi_card: 8`、`asi_rate: 48000`、`asi_tuners: 4` |
| 服务 | `/etc/systemd/system/fm-monitor.service`，`systemctl enable --now fm-monitor` |
| 访问 | `http://192.168.20.102:8090/`（8080 已被原 tc-web 占用） |
| 录音 | `recordings/`，MP3 96 kbps 单声道，30 min 分段，保留 5 天 |
| 日志 | `logs/CHxx_*.csv`（每分钟一行指标 + 事件） |

频点映射（`device` 字段即调谐器序号）：

| 通道 | 节目 | 频率 | 调谐器 |
| --- | --- | --- | --- |
| CH1 | 中国之声 | 94.9 MHz | 0 |
| CH2 | 东营交通音乐广播 | 98.4 MHz | 1 |
| CH3 | 东营生活广播 | 96.9 MHz | 2 |
| CH4 | 东营综合广播 | 105.3 MHz | 3 |

## 四、指标口径（与 SDR 模式的区别，重要）

- **场强**：取卡内 `HPI_Tuner_GetRFLevel`，单位 dBµV（天线端电压），
  再按 `场强(dBµV/m) = 电平(dBµV) + 天线系数 AF(dB/m)` 换算。
  AF 未实测标定时按半波偶极子估算（100 MHz 约 8 dB/m）。**该值未做标准场标定，用于趋势与门限比较。**
- **载噪比、载波频偏、调制频偏**：卡输出的是已鉴频、已去加重、经 AGC 的音频，
  这三个量无法从音频反演，界面显示“—”，不参与报警判定（静音、场强、断播三项照常工作）。
- 卡内 DSP 完成调谐与鉴频，主机只承担音频采集、电平测算、录音与报警，CPU 占用很低。

## 五、容量

- 96 kbps × 4 路 ≈ **4.2 GB/天**，保留 5 天约 21 GB（当前系统盘可用 49 GB）。
- 如需更长保留：加装硬盘或调低码率/缩短保留天数（界面“系统设置→全局”可改）。

## 六、常用运维命令

```bash
sudo systemctl status fm-monitor      # 状态
sudo systemctl restart fm-monitor     # 改配置后重启
journalctl -u fm-monitor -n 50 --no-pager

# 手工调频 / 读电平（诊断用）
cd /opt/asihpi-4.20.59/hpi-cli-apps
export LD_LIBRARY_PATH=/opt/asihpi-4.20.59/hpi-lib
./asihpitune -t 0 -b FM -f 94900 -s     # 把 0 号调谐器设到 94.9 MHz 并读电平

# 直接听某一路（4 路分别为 subdevice 0..3）
arecord -D hw:8,0,0 -f S16_LE -r 48000 -c 2 -d 10 /tmp/ch1.wav
```

## 七、声卡编号为什么固定为 8（重要）

该机还跑着 `aiswitch`（智判应急倒换器），其 `config.json` 里把 4 路伴音写成 `plughw:1,0`～`plughw:4,0`。
8921 装好后默认抢到 **card 1**，aiswitch 就把 `plughw:1,0` 当成自己的采集口打开——而这块卡对外只有一个采集 PCM
（`pcmC8D0c`）挂 4 个 subdevice，subdevice 0 被占后 CH1 永远报“ALSA 采集口打不开”。

解决方式是把本卡强行挪出 1～4 号：

```bash
# /etc/modprobe.d/asihpi.conf
options snd-asihpi index=8
```

配套两处必须同步：

1. `config.yaml`：`asi_card: 8`（ALSA `hw:8,0,{0..3}`）；
2. 服务单元：`Environment=LIBHPI_DEV=/dev/snd/hwC8D0` —— HPI 用户态库只按顺序探测
   `/dev/asihpi` 与 `/dev/snd/hwC0D0`…`hwC4D0`，卡在 8 号时找不到节点会报
   `HPI_DriverOpen error: No such file or directory` → “接收卡初始化失败（8921 未就绪）”。

换 index 时需卸载重载模块（先停 fm-monitor，并确保没有 `arecord` 占着卡）：

```bash
sudo systemctl stop fm-monitor
sudo rmmod snd_asihpi && sudo modprobe snd-asihpi
cat /proc/asound/cards      # 应为 "8 [ASI89210]"
```

## 八、注意

1. 该机原有 `tc-enc-mediamtx`、`aiswitch`、`switchtest`、`tc-web` 服务未做功能改动；本系统独立占用 8090 端口，并把 8921 固定在 8 号声卡以避开 aiswitch 的 `plughw:1,0`～`plughw:4,0`（见第七节）。
2. `snd-asihpi` 与卡为独占关系，`asihpitune` 等工具与系统可同时使用（HPI 会话可并存）；但 ALSA 采集口按 subdevice 独占，**别用 `plughw:x,0`（不指定 subdevice）抓这块卡**，会把 CH1 顶掉。
3. 重启后若 `/proc/asound/cards` 无 ASI8921，先 `sudo modprobe -r snd_asihpi && sudo modprobe snd_asihpi`，仍失败则检查 `/lib/firmware/asihpi/4.20/dsp8900.bin` 是否在位。
4. 改了频点后请确认该路“场强”与“音频”都正常，避免调谐器与节目错配。

## 九、两个已修的口径/时序坑（排查时很有用）

1. **采样率**：卡输出 48 kHz，但前端与录音机原来按 SDR 链路的 32 kHz，表现为“声音变慢、音调变低”。
   统一由 `SystemConfig.capture_rate` 给出（asi→`asi_rate`，其余→`audio_rate`），录音 WAV 头、`/api/config`、前端 AudioContext 三处都用它。
2. **短读丢数据**：`subprocess.Popen(..., bufsize=0)` 时 `stdout.read(n)` 只做一次 `read(2)`，
   管道里有多少返多少。按 100 ms 块读时经常只拿到一半，旧代码把这半块直接丢掉，
   结果是每个通道每秒只出 7.8 块（应 10 块）、录音缺样、监听断续。现在 `AlsaTunerSource.read()`
   会循环凑满 `n*channels*2` 字节。
   自检命令：`/api/metrics` 里 `blocks` 每秒应稳定增加约 10。

监听链路现在：采集 100 ms/块 → 服务端队列 4 s（`maxsize=40`，无人听时不入队）→ WebSocket →
浏览器垫 0.4 s 抖动缓冲后连续播放，欠载才重新对时；`q_drops` 应长期为 0。


