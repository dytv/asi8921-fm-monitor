"""列出已插入的 RTL-SDR 设备及序号（对应 config.yaml 的 device 字段）。

用法： python tools/list_devices.py
"""
import sys

def main():
    try:
        from rtlsdr import RtlSdr
    except Exception as e:
        print(f"未安装 pyrtlsdr 或缺少 librtlsdr: {e}")
        print("Windows: 用 Zadig 装 WinUSB 驱动，并把 librtlsdr.dll 放到 PATH；"
              "Linux: apt install rtl-sdr librtlsdr-dev")
        return 1
    devs = RtlSdr.get_device_serial_addresses()
    print(f"共发现 {len(devs)} 个 RTL-SDR 设备")
    for i, s in enumerate(devs):
        try:
            d = RtlSdr(device_index=i)
            print(f"  #{i}  serial={s}  tuner={d.get_tuner_type()}  "
                  f"增益档={len(d.valid_gains_db)} 个 ({min(d.valid_gains_db):.1f}~{max(d.valid_gains_db):.1f} dB)")
            d.close()
        except Exception as e:
            print(f"  #{i}  serial={s}  打开失败: {e}")
    print("\n提示：6 只设备的序号可能随插拔顺序变化，建议按 USB 口固定，"
          "或在 udev/驱动里绑定序列号。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
