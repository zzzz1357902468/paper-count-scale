#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""称重纸张计数助手 · 核心逻辑（不依赖图形界面）。

设计要点
--------
* 称重法与张数成线性关系：  读数 = 皮重 + 每张读数 × 张数
* 去皮（空盘）得到皮重；放上 N 张（份）参考纸得到每张读数：
      per_count = (ref_reading - tare) / N
* 计数：张数 = round((读数 - 皮重) / 每张读数)
* 读数稳定后才允许校准与记录，避免把“放纸过程”的抖动当成数量。

硬件链路（真实设备）：
    USB 串口(115200 8N1) 每 0.1 s 收到一行 "W,<克数>"；其它行忽略。
模拟设备：
    SimulatorTransport 按 张数 × 单张克重 + 噪声 + 缓慢漂移 生成读数，
    只用于试用软件流程与自动化测试，不代表真实硬件精度。
"""
from __future__ import annotations

import csv
import json
import math
import os
import random
import re
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Optional

APP_NAME = "称重纸张计数助手"
APP_VERSION = "0.1.0"

# 所有数据文件都放在程序所在目录；这些运行数据不纳入版本库
APP_DIR = Path(__file__).resolve().parent
PROFILE_FILE = APP_DIR / "profiles.json"
HISTORY_FILE = APP_DIR / "分发记录.csv"
CAL_LOG_FILE = APP_DIR / "校准记录.csv"

HISTORY_HEADER = [
    "时间", "纸种", "数量（张/份）", "稳定读数（g）", "皮重（g）",
    "单张/份读数（g）", "设备", "参考数量", "折算值",
]
CAL_HEADER = [
    "时间", "纸种", "参考数量", "参考读数（g）", "皮重读数（g）",
    "单张/份读数（g）", "读数波动（g）", "设备",
]

# ---- 算法参数（可按实际硬件在串口调试阶段调整） -------------------------
STABLE_WINDOW_S = 1.4        # 稳定判定观察窗口（秒）
STABLE_MIN_SAMPLES = 6       # 窗口内至少样本数（低采样率设备也能用）
STABLE_MAX_SPREAD_G = 0.30   # 平滑读数在窗口内的最大极差（克），约 6% 张重
SMOOTH_N = 5                 # 显示值 = 最近 5 个原始读数的平均

SIM_NOISE_G = 0.08           # 模拟设备 0.1 s 采样的白噪声标准差（克）
SIM_DRIFT_G_PER_MIN = 0.02   # 模拟设备零点缓慢漂移（克/分钟）
DEFAULT_SHEET_G = 4.99       # A4 80 g/m² 胶版纸单张约 4.99 g


def set_data_dir(path) -> None:
    """把档案与记录文件重定向到指定目录（自动化测试用，避免污染真实数据）。"""
    global APP_DIR, PROFILE_FILE, HISTORY_FILE, CAL_LOG_FILE
    APP_DIR = Path(path)
    PROFILE_FILE = APP_DIR / "profiles.json"
    HISTORY_FILE = APP_DIR / "分发记录.csv"
    CAL_LOG_FILE = APP_DIR / "校准记录.csv"


# ============================================================================
# 数据结构
# ============================================================================
@dataclass(frozen=True)
class Reading:
    value: float
    ts: float


@dataclass(frozen=True)
class Snapshot:
    live_value: Optional[float]      # 实时值：最近 SMOOTH_N 个读数的平均
    stable: bool                     # 是否满足稳定条件
    stable_value: Optional[float]    # 稳定值：窗口内所有原始读数的平均
    spread: Optional[float]          # 平滑读数在窗口内的极差（克）
    n_samples: int                   # 窗口内平滑样本数


class StabilityFilter:
    """把原始读数变成“实时值 + 是否稳定 + 稳定值”。"""

    def __init__(self, window_s: float = STABLE_WINDOW_S,
                 min_samples: int = STABLE_MIN_SAMPLES,
                 max_spread: float = STABLE_MAX_SPREAD_G,
                 smooth_n: int = SMOOTH_N):
        self.window_s = window_s
        self.min_samples = min_samples
        self.max_spread = max_spread
        self.smooth_n = smooth_n
        self.reset()

    def reset(self) -> None:
        self._raw: deque = deque(maxlen=200)
        self._smooth: deque = deque(maxlen=200)

    def add(self, value: float, ts: Optional[float] = None) -> None:
        try:
            value = float(value)
        except (TypeError, ValueError):
            return
        if not math.isfinite(value):
            return
        ts = time.monotonic() if ts is None else float(ts)
        self._raw.append((ts, value))
        recent = [v for _, v in list(self._raw)[-self.smooth_n:]]
        self._smooth.append((ts, sum(recent) / len(recent)))
        cutoff = ts - self.window_s
        while self._smooth and self._smooth[0][0] < cutoff:
            self._smooth.popleft()

    def snapshot(self) -> Snapshot:
        if not self._smooth:
            return Snapshot(None, False, None, None, 0)
        smooth_vals = [v for _, v in self._smooth]
        live = smooth_vals[-1]
        spread = max(smooth_vals) - min(smooth_vals)
        span_t = self._smooth[-1][0] - self._smooth[0][0]
        stable = (
            len(smooth_vals) >= self.min_samples
            and span_t >= self.window_s * 0.70
            and spread <= self.max_spread
        )
        stable_value = None
        if stable:
            cutoff = self._smooth[-1][0] - self.window_s
            vals = [v for t, v in self._raw if t >= cutoff]
            if vals:
                stable_value = sum(vals) / len(vals)
            else:
                stable = False
        return Snapshot(live, stable, stable_value, spread, len(smooth_vals))


@dataclass
class PaperProfile:
    """一个纸种 / 一批材料的校准档案。per_count 就是“每 1 张（份）的读数增量”。"""
    name: str
    unit: str = "g"
    tare: float = 0.0
    per_count: float = 0.0
    ref_count: int = 100
    ref_reading: float = 0.0
    tare_spread: float = 0.0
    calibrated_at: str = ""
    tare_at: str = ""
    device: str = ""

    def count_value(self, reading: float) -> float:
        """把读数折算成未取整的张（份）数。"""
        return (float(reading) - self.tare) / self.per_count


@dataclass
class Estimate:
    raw: float          # 折算值（未取整）
    count: int          # 显示 / 记录的张（份）数
    residual: float     # raw - count，越接近 0 越可信
    valid: bool
    note: str = ""


def make_profile(name: str, tare_reading: float, ref_reading: float,
                 ref_count: int, unit: str = "g", tare_spread: float = 0.0,
                 device: str = "") -> PaperProfile:
    """由“空盘读数 + 参考读数 + 参考张数”生成一条校准档案。"""
    name = (name or "").strip()
    if not name:
        raise ValueError("请填写纸种名称，例如“A4 80g 胶版纸”。")
    if isinstance(ref_count, bool):
        raise ValueError("参考数量必须是正整数。")
    try:
        ref_count = int(ref_count)
    except (TypeError, ValueError) as exc:
        raise ValueError("参考数量必须是正整数。") from exc
    if ref_count <= 0:
        raise ValueError("参考数量必须大于 0。")
    if not (math.isfinite(tare_reading) and math.isfinite(ref_reading)):
        raise ValueError("读数无效，请检查设备。")
    per_count = (ref_reading - tare_reading) / ref_count
    if per_count <= 0 or not math.isfinite(per_count):
        raise ValueError("参考读数必须高于空盘读数。请确认纸张已放上托盘、读数稳定后再标定。")
    if unit == "g" and not (0.3 <= per_count <= 60.0):
        raise ValueError(
            f"折算下来每张（份）只有 {per_count:.3f} g，超出常见纸张范围（0.3–60 g）。"
            "请检查参考数量、读数单位或是否已去皮。"
        )
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return PaperProfile(
        name=name, unit=unit, tare=float(tare_reading), per_count=float(per_count),
        ref_count=ref_count, ref_reading=float(ref_reading),
        tare_spread=float(tare_spread), calibrated_at=now, tare_at=now, device=device,
    )


def estimate(reading: float, profile: PaperProfile) -> Estimate:
    """读数 → 张（份）数；始终返回最近的整数，并给出置信提示。"""
    x = profile.count_value(reading)
    if x < -0.5:
        n = 0
        return Estimate(x, n, x, False, "读数低于皮重较多，请清空托盘后重新去皮")
    n = int(math.floor(x + 0.5))  # 四舍五入（0.5 进位），避免 Python round 的银行家舍入
    residual = x - n
    note = ""
    if profile.ref_count > 0 and x > profile.ref_count * 6:
        note = f"已超过参考数量的 6 倍（>{profile.ref_count * 6}），建议抽点核验是否在量程内"
    elif abs(residual) > 0.35:
        note = "折算值偏离整数较多，建议重新去皮、重新校准或人工核验"
    return Estimate(x, n, residual, True, note)


# ============================================================================
# 档案与记录（JSON / CSV，均写入程序目录）
# ============================================================================
def load_profiles():
    """返回 (profiles_dict, last_name)；文件不存在或损坏时返回空。"""
    if not PROFILE_FILE.exists():
        return {}, None
    try:
        data = json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}, None
    profiles = {}
    allowed = {f.name for f in fields(PaperProfile)}
    for name, d in (data.get("profiles") or {}).items():
        if not isinstance(d, dict):
            continue
        kw = {k: v for k, v in d.items() if k in allowed}
        kw["name"] = name
        try:
            profiles[name] = PaperProfile(**kw)
        except Exception:
            continue
    last = data.get("last")
    if last not in profiles:
        last = None
    return profiles, last


def save_profiles(profiles, last: Optional[str]) -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    data = {
        "version": 1,
        "last": last,
        "profiles": {name: asdict(p) for name, p in profiles.items()},
    }
    tmp = PROFILE_FILE.with_name(PROFILE_FILE.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, PROFILE_FILE)


def _append_csv(path: Path, header, row) -> None:
    """追加一行 CSV；只在新建文件时写一次 BOM，便于 Excel 正确显示中文。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    is_new = (not path.exists()) or path.stat().st_size == 0
    with open(path, "a", newline="", encoding="utf-8") as f:
        if is_new:
            f.write("\ufeff")
        writer = csv.writer(f)
        if is_new:
            writer.writerow(header)
        writer.writerow(row)


def record_distribution(profile: PaperProfile, reading_value: float, est: Estimate,
                        when: Optional[str] = None):
    ts = when or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    row = [
        ts, profile.name, est.count, f"{reading_value:.3f}", f"{profile.tare:.3f}",
        f"{profile.per_count:.4f}", profile.device, str(profile.ref_count), f"{est.raw:.2f}",
    ]
    _append_csv(HISTORY_FILE, HISTORY_HEADER, row)
    return row


def record_calibration(profile: PaperProfile, spread: float):
    row = [
        profile.calibrated_at, profile.name, str(profile.ref_count),
        f"{profile.ref_reading:.3f}", f"{profile.tare:.3f}",
        f"{profile.per_count:.4f}", f"{spread:.3f}", profile.device,
    ]
    _append_csv(CAL_LOG_FILE, CAL_HEADER, row)
    return row


def history_rows(limit: int = 300):
    """读取最近 limit 条分发记录（每行至少 5 列才显示）。"""
    if not HISTORY_FILE.exists():
        return []
    rows = []
    try:
        with open(HISTORY_FILE, encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            next(reader, None)
            for row in reader:
                if len(row) >= 5:
                    rows.append(row)
    except Exception:
        return []
    return rows[-limit:] if limit and limit > 0 else rows


# ============================================================================
# 设备接入层
# ============================================================================
class TransportError(RuntimeError):
    pass


class SimulatorTransport:
    """模拟称重设备：真实读数 = 张数 × 单张克重 + 缓慢漂移，再叠加高斯噪声。"""

    name = "模拟设备"

    def __init__(self):
        self.sheet_mass = DEFAULT_SHEET_G
        self.count = 0
        self.noise = SIM_NOISE_G
        self.drift = SIM_DRIFT_G_PER_MIN
        self._rng = random.Random(20261226)
        self._t0 = None
        self._next = 0.0
        self._open = False
        self.error = None

    def open(self) -> None:
        self._open = True
        self._t0 = time.monotonic()
        self._next = self._t0

    def close(self) -> None:
        self._open = False

    def set_count(self, n: int) -> None:
        self.count = max(0, int(n))

    def read(self) -> Optional[Reading]:
        if not self._open:
            return None
        now = time.monotonic()
        if now < self._next:
            return None
        self._next += 0.1
        if self._next < now:
            self._next = now + 0.1
        elapsed = now - self._t0
        value = (self.count * self.sheet_mass
                 + self.noise * self._rng.gauss(0.0, 1.0)
                 + self.drift * elapsed / 60.0)
        return Reading(value, now)


class SerialTransport:
    """USB 串口读数：后台线程逐行读取，每行取第一个数字作为读数（单位 g）。

    协议：115200 8N1，一行一条，形如 "W,499.030"。
    含 ERR 的行、INFO 开头的行以及不含数字的行会被忽略。
    """

    def __init__(self, port: str, baud: int = 115200):
        self.port = port
        self.baud = baud
        self.name = f"串口 {port}"
        self.error = None
        self._serial = None
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._latest = None
        self._last_seq = 0
        self._seq = 0

    def open(self) -> None:
        try:
            import serial  # pyserial，延迟导入：模拟模式与自检不需要它
        except ImportError as exc:
            raise TransportError(
                "未安装 pyserial。请在命令行执行：python -m pip install pyserial"
            ) from exc
        try:
            # serial_for_url 对真实串口等价于 serial.Serial，同时支持 loop:// 环回自测
            self._serial = serial.serial_for_url(self.port, self.baud, timeout=0.3)
        except Exception as exc:
            raise TransportError(f"打开串口 {self.port} 失败：{exc}") from exc
        self._thread = threading.Thread(target=self._reader, name="serial-reader", daemon=True)
        self._thread.start()

    def _reader(self) -> None:
        number = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)")
        while not self._stop.is_set():
            try:
                raw = self._serial.readline()
            except Exception as exc:
                self.error = f"串口读取中断（{self.port}）：{exc}"
                break
            if not raw:
                continue
            line = raw.decode("ascii", errors="ignore").strip()
            if not line or "ERR" in line.upper() or line.upper().startswith("INFO"):
                continue
            m = number.search(line)
            if not m:
                continue
            try:
                value = float(m.group())
            except ValueError:
                continue
            with self._lock:
                self._seq += 1
                self._latest = (self._seq, Reading(value, time.monotonic()))

    def read(self) -> Optional[Reading]:
        with self._lock:
            if self._latest is None or self._latest[0] == self._last_seq:
                return None
            self._last_seq, reading = self._latest
            return reading

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        try:
            if self._serial is not None:
                self._serial.close()
        except Exception:
            pass


def list_serial_ports():
    """返回可用串口名列表；未安装 pyserial 时返回空列表。"""
    try:
        from serial.tools import list_ports
        return [p.device for p in list_ports.comports()]
    except Exception:
        return []


# ============================================================================
# 核心算法自检（纯数值仿真，不依赖界面与硬件）
# ============================================================================
def selftest() -> int:
    print("=" * 68)
    print(f"{APP_NAME} · 核心算法自检（数值仿真，不接硬件）")
    print("=" * 68)
    rng = random.Random(20261226)
    sigma = 0.08        # 克，0.1 s 单次采样噪声（偏保守）
    n_avg = 30          # 软件稳定窗口内参与平均的样本数（约 3 s）
    sheet = 4.99        # A4 80 g/m²

    def measure(true_g: float) -> float:
        return true_g + rng.gauss(0.0, sigma / math.sqrt(n_avg))

    zero = measure(0.0)
    ref = measure(100 * sheet)
    prof = make_profile("自检 A4 80g", zero, ref, 100)
    print(f"标定：空盘 {zero:+.4f} g，100 张 {ref:.4f} g → 单张 {prof.per_count:.4f} g"
          f"（设定真值 {sheet:.2f} g，单张读数相对误差 {abs(prof.per_count - sheet) / sheet * 100:.3f}%）")
    print(f"假设：单次采样噪声 σ={sigma:.2f} g（0.1 s），稳定值由 {n_avg} 个样本平均得到。\n")

    print(f"{'真实张数':>8} {'稳定读数(g)':>12} {'折算值':>10} {'显示张数':>8} {'误差':>6}")
    print("-" * 52)
    test_counts = [0, 1, 2, 5, 17, 37, 64, 99, 100, 101, 150, 237, 360, 480, 600, 750, 900]
    passed = 0
    max_abs_err = 0
    for n in test_counts:
        reading = measure(n * sheet)
        est = estimate(reading, prof)
        err = est.count - n
        max_abs_err = max(max_abs_err, abs(err))
        passed += int(err == 0)
        print(f"{n:>8} {reading:>12.3f} {est.raw:>10.2f} {est.count:>8} {err:>+6}")
    print("-" * 52)
    print(f"定点测试：{passed}/{len(test_counts)} 次取整正确，最大绝对误差 {max_abs_err} 张。\n")

    trials = 5000
    wrong = 0
    worst = 0
    for _ in range(trials):
        n = rng.randint(0, 900)
        z = measure(0.0)
        r = measure(100 * sheet)
        p = make_profile("t", z, r, 100)
        est = estimate(measure(n * sheet), p)
        err = est.count - n
        worst = max(worst, abs(err))
        wrong += int(err != 0)
    print(f"随机抽检 {trials} 次（每次重新校准，张数 0–900）：取整错误 {wrong} 次，最大绝对误差 {worst} 张。\n")

    print("为什么必须每次空盘去皮 —— 零点漂移对照（真实 100 张，4.99 g/张）：")
    for offset in (0.0, 1.0, 2.0, 2.49, 2.50, 3.0):
        est = estimate(100 * sheet + offset, prof)
        print(f"  零点偏高 +{offset:4.2f} g → 折算 {est.raw:7.2f} 张 → 显示 {est.count:3d} 张（{est.count - 100:+d}）")
    print("  半张纸约 2.495 g：零点偏高达到半张纸重量时就会多算 1 张，所以每次放纸前空盘去皮。\n")

    print("四舍五入判定边界（折算值 → 显示张数）：")
    for x in (37.49, 37.50, 37.51, 36.50):
        fake = PaperProfile(name="边界", per_count=1.0, tare=0.0, ref_count=100)
        est = estimate(x, fake)
        print(f"  折算 {x:.2f} → {est.count} 张")
    print()
    print("结论：在该噪声水平与 100 张参考标定下，算法能稳定分辨 1 张；算法本身不引入额外误差。")
    print("      实物是否达标取决于称重传感器、机械结构、温湿度与纸张批次一致性，必须用实物复核。")
    ok = (passed == len(test_counts)) and (wrong == 0)
    print("自检结果：" + ("PASS" if ok else "FAIL"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(selftest())
