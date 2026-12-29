# -*- coding: utf-8 -*-
"""串口协议解析自测：用 pyserial 的 loop:// 虚拟环回，不需要真实硬件。"""
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
import counter_core as core

t = core.SerialTransport("loop://")
t.open()
time.sleep(0.1)
frames = [
    b"INFO,READY\r\n",      # 应忽略
    b"ERR,OVERLOAD\r\n",    # 应忽略
    b"W,499.03\r\n",        # 499.03
    b"W,504.12\r\n",        # 504.12
]
got = []
for line in frames:
    t._serial.write(line)
    time.sleep(0.1)
    reading = t.read()
    got.append(None if reading is None else round(reading.value, 2))
    print(f"发送 {line.strip().decode():<14} → 解析 {got[-1]}")
assert got == [None, None, 499.03, 504.12], got
assert t.error is None
t.close()
print("串口协议解析自测：PASS")
