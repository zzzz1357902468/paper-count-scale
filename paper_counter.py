#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""称重纸张计数助手 · 电脑端原型 v0.1.0

用法（在本文件夹打开命令行）：
    python paper_counter.py             启动图形界面；默认先连“模拟设备”试用
    python paper_counter.py --selftest  纯数值自检，不需要硬件、不弹窗口
    python paper_counter.py --smoke     自动冒烟测试：模拟 去皮→标定→计数→记录
    python paper_counter.py --version   版本号

依赖：
    * 界面：Python 3.10+ 自带的 tkinter（Windows 官方 Python 默认已带）
    * 真实串口模式：pyserial（python -m pip install pyserial）
    * 没有 pyserial 也可以用“模拟设备”体验全部流程。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime
from pathlib import Path

# 如果本文件夹下有随程序附带的 _deps（例如 pyserial），自动加入模块搜索路径
_DEPS = Path(__file__).resolve().parent / "_deps"
if _DEPS.is_dir() and str(_DEPS) not in sys.path:
    sys.path.insert(0, str(_DEPS))

import counter_core as core  # noqa: E402

try:
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog  # noqa: F401
    import tkinter.font as tkfont
    HAS_TK = True
except Exception:  # pragma: no cover - 仅在缺少 tkinter 的环境
    tk = None
    ttk = None
    messagebox = None
    filedialog = None
    tkfont = None
    HAS_TK = False

# ---- 配色与字体 -------------------------------------------------------------
NAVY = "#16324f"
INK = "#1b2733"
MUTED = "#637083"
BG = "#eef1f5"
CARD = "#ffffff"
LINE = "#d8e0e9"
ACCENT = "#0f766e"
ACCENT_DARK = "#0b5f58"
OK = "#15803d"
WARN = "#b45309"
BAD = "#b91c1c"
FONT_FALLBACK = ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "Arial")

MODE_SIM = "模拟设备（试用）"
MODE_SERIAL = "USB 串口"


class PaperCounterApp:
    def __init__(self, root):
        self.root = root
        self.filter = core.StabilityFilter()
        self.transport = None
        self.snapshot = None
        self.profiles, self.last_profile = core.load_profiles()
        self.profile = None
        self.pending_tare = None
        self.pending_spread = 0.0
        self.rows = core.history_rows(limit=300)
        self._pill_cache = {}
        self._record_lock_until = 0.0

        self._setup_window()
        self._setup_style()
        self._build()
        self._refresh_ports(announce=False)
        self._refresh_saved_list()
        self._reload_tree()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(50, self._poll)

    # ------------------------------------------------------------------ 外观
    def _font(self, size, weight="normal"):
        return (self.font_family, size, weight)

    def _setup_window(self):
        self.root.title(f"{core.APP_NAME} · 原型 v{core.APP_VERSION}")
        self.root.configure(bg=BG)
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        w = min(1140, sw - 60)
        h = min(780, sh - 90)
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 2 - 10)
        self.root.geometry(f"{w}x{h}+{x}+{y}")
        self.root.minsize(1000, 680)
        self.font_family = "Microsoft YaHei UI"
        try:
            fams = set(tkfont.families(self.root))
            for f in FONT_FALLBACK:
                if f in fams:
                    self.font_family = f
                    break
        except Exception:
            pass

    def _setup_style(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        self.root.option_add("*Font", self._font(10))
        style.configure("TCombobox", padding=3)
        style.configure(
            "Treeview", font=self._font(10), rowheight=28, background=CARD,
            fieldbackground=CARD, foreground=INK, borderwidth=0,
        )
        style.configure(
            "Treeview.Heading", font=self._font(9, "bold"), background="#eef2f7",
            foreground=MUTED, relief="flat", padding=(6, 6),
        )
        style.map("Treeview", background=[("selected", "#d7e6f2")],
                  foreground=[("selected", INK)])

    def _card(self, parent, title, subtitle=None, expand=False):
        outer = tk.Frame(parent, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        outer.pack(fill="both" if expand else "x", expand=expand, pady=(0, 10))
        inner = tk.Frame(outer, bg=CARD, padx=16, pady=12)
        inner.pack(fill="both", expand=True)
        tk.Label(inner, text=title, bg=CARD, fg=INK,
                 font=self._font(12, "bold")).pack(anchor="w")
        if subtitle:
            tk.Label(inner, text=subtitle, bg=CARD, fg=MUTED, font=self._font(9),
                     justify="left", anchor="w").pack(anchor="w", pady=(3, 8))
        return inner

    def _button(self, parent, text, command, kind="neutral",
                padx=12, pady=6, fontsize=10, bold=None):
        if kind == "primary":
            bg, fg, active = ACCENT, "#ffffff", ACCENT_DARK
        elif kind == "navy":
            bg, fg, active = NAVY, "#ffffff", "#0f253c"
        else:
            bg, fg, active = "#e9eef4", INK, "#dbe3ec"
        weight = "bold" if (bold is True or (bold is None and kind != "neutral")) else "normal"
        return tk.Button(
            parent, text=text, command=command, bg=bg, fg=fg,
            activebackground=active, activeforeground=fg,
            disabledforeground="#ffffff", relief="flat", bd=0,
            highlightthickness=0, padx=padx, pady=pady,
            font=self._font(fontsize, weight), cursor="hand2",
        )

    def _entry(self, parent, var, width=10):
        return tk.Entry(
            parent, textvariable=var, width=width, font=self._font(10),
            relief="flat", bg="#f4f7fa", fg=INK, insertbackground=INK,
            highlightthickness=1, highlightbackground=LINE, highlightcolor=ACCENT,
        )

    def _spin(self, parent, var, frm, to, width=6):
        return tk.Spinbox(
            parent, from_=frm, to=to, textvariable=var, width=width,
            font=self._font(10), relief="flat", bg="#f4f7fa", fg=INK,
            buttonbackground="#e2e8f0", justify="center",
            highlightthickness=1, highlightbackground=LINE,
        )

    def _pill(self, label, text, bg, fg):
        key = (text, bg, fg)
        if self._pill_cache.get(str(label)) != key:
            self._pill_cache[str(label)] = key
            label.configure(text=text, bg=bg, fg=fg)

    def _set(self, label, text):
        if label.cget("text") != text:
            label.configure(text=text)

    # ------------------------------------------------------------------ 布局
    def _build(self):
        root = self.root

        # 顶部标题栏
        banner = tk.Frame(root, bg=NAVY, height=66)
        banner.pack(fill="x", side="top")
        banner.pack_propagate(False)
        left = tk.Frame(banner, bg=NAVY)
        left.pack(side="left", padx=22)
        tk.Label(left, text=core.APP_NAME, bg=NAVY, fg="white",
                 font=self._font(17, "bold")).pack(anchor="w", pady=(8, 0))
        tk.Label(left, text=f"称重估算张数 · 同规格纸张校准后使用 · 电脑端原型 v{core.APP_VERSION}",
                 bg=NAVY, fg="#b9c7d6", font=self._font(9)).pack(anchor="w")
        self.conn_banner = tk.Label(banner, text="○ 未连接", bg=NAVY, fg="#cbd5e1",
                                    font=self._font(10, "bold"))
        self.conn_banner.pack(side="right", padx=24)

        # 底部状态栏
        statusbar = tk.Frame(root, bg="#dfe6ee", height=28)
        statusbar.pack(fill="x", side="bottom")
        statusbar.pack_propagate(False)
        self.status_lbl = tk.Label(statusbar, text="就绪", bg="#dfe6ee", fg=INK,
                                   font=self._font(9), anchor="w")
        self.status_lbl.pack(fill="x", padx=16)

        # 主体两列
        body = tk.Frame(root, bg=BG)
        body.pack(fill="both", expand=True, padx=16, pady=12)
        body.columnconfigure(0, weight=0, minsize=452)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        left_col = tk.Frame(body, bg=BG)
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        right_col = tk.Frame(body, bg=BG)
        right_col.grid(row=0, column=1, sticky="nsew")
        self._build_device_card(left_col)
        self._build_calibration_card(left_col)
        self._build_count_card(right_col)
        self._build_history_card(right_col)

    def _build_device_card(self, parent):
        c = self._card(parent, "① 连接称重设备",
                       "USB 连接电脑；先用模拟设备体验流程，再接真实传感器。")

        row = tk.Frame(c, bg=CARD)
        row.pack(fill="x", pady=(2, 0))
        tk.Label(row, text="方式", bg=CARD, fg=INK, font=self._font(10)).pack(side="left")
        self.mode_var = tk.StringVar(value=MODE_SIM)
        self.mode_box = ttk.Combobox(row, textvariable=self.mode_var,
                                     values=[MODE_SIM, MODE_SERIAL],
                                     state="readonly", width=13, font=self._font(10))
        self.mode_box.pack(side="left", padx=(6, 8))
        self.mode_box.bind("<<ComboboxSelected>>", lambda e: self._on_mode_change())
        self.port_var = tk.StringVar()
        self.port_box = ttk.Combobox(row, textvariable=self.port_var, values=[],
                                     state="disabled", width=8, font=self._font(10))
        self.port_box.pack(side="left", padx=(0, 4))
        self.refresh_btn = self._button(row, "刷新", lambda: self._refresh_ports(True),
                                        kind="neutral", padx=6, pady=3, fontsize=9)
        self.refresh_btn.pack(side="left", padx=(0, 6))
        self.connect_btn = self._button(row, "连接设备", self._on_connect_clicked,
                                        kind="primary", padx=10, pady=3, fontsize=9)
        self.connect_btn.pack(side="left")

        r = tk.Frame(c, bg=CARD)
        r.pack(fill="x", pady=(10, 0))
        self.reading_lbl = tk.Label(r, text="-- g", bg=CARD, fg=NAVY,
                                    font=self._font(24, "bold"))
        self.reading_lbl.pack(side="left")
        self.stab_lbl = tk.Label(r, text="— 未连接", bg="#f1f5f9", fg=MUTED,
                                 font=self._font(9, "bold"), padx=10, pady=4)
        self.stab_lbl.pack(side="right", pady=(6, 0))

        self.device_hint = tk.Label(c, text="尚未连接设备。", bg=CARD, fg=MUTED,
                                    font=self._font(9), justify="left", anchor="w")
        self.device_hint.pack(fill="x", pady=(2, 0))

        # 模拟设备专属：放纸张数、单张克重
        self.sim_frame = tk.Frame(c, bg=CARD)
        tk.Label(self.sim_frame, text="模拟放纸", bg=CARD, fg=INK,
                 font=self._font(10)).pack(side="left")
        self.sim_count_var = tk.StringVar(value="0")
        sp = self._spin(self.sim_frame, self.sim_count_var, 0, 2000, width=6)
        sp.pack(side="left", padx=(6, 4))
        sp.bind("<Return>", lambda e: self.apply_sim())
        tk.Label(self.sim_frame, text="张", bg=CARD, fg=INK,
                 font=self._font(10)).pack(side="left", padx=(0, 12))
        tk.Label(self.sim_frame, text="单张克重", bg=CARD, fg=INK,
                 font=self._font(10)).pack(side="left")
        self.sim_mass_var = tk.StringVar(value=f"{core.DEFAULT_SHEET_G:.2f}")
        en = self._entry(self.sim_frame, self.sim_mass_var, width=6)
        en.pack(side="left", padx=(6, 4))
        en.bind("<Return>", lambda e: self.apply_sim())
        tk.Label(self.sim_frame, text="g", bg=CARD, fg=INK,
                 font=self._font(10)).pack(side="left", padx=(0, 8))
        self.sim_btn = self._button(self.sim_frame, "放到托盘", self.apply_sim,
                                    kind="navy", padx=10, pady=3, fontsize=9)
        self.sim_btn.pack(side="left")
        self.sim_frame.pack(fill="x", pady=(8, 0))

        self.serial_hint = tk.Label(
            c, text="串口 115200 8N1 · 固件每 0.1 s 输出一行 W,<克数>",
            bg=CARD, fg=MUTED, font=self._font(9), justify="left", anchor="w",
        )

    def _build_calibration_card(self, parent):
        c = self._card(parent, "② 校准当前纸种",
                       "先空盘去皮，再放参考纸张并填写实际数量。换纸种、批次或环境后请重新校准。")

        row = tk.Frame(c, bg=CARD)
        row.pack(fill="x", pady=(0, 6))
        tk.Label(row, text="纸种名称", bg=CARD, fg=INK,
                 font=self._font(10)).pack(side="left")
        self.name_var = tk.StringVar(value="A4 80g 胶版纸")
        self.name_entry = self._entry(row, self.name_var, width=20)
        self.name_entry.pack(side="left", padx=(8, 0), fill="x", expand=True)

        row2 = tk.Frame(c, bg=CARD)
        row2.pack(fill="x", pady=(0, 8))
        tk.Label(row2, text="参考数量", bg=CARD, fg=INK,
                 font=self._font(10)).pack(side="left")
        self.ref_var = tk.StringVar(value="100")
        sp = self._spin(row2, self.ref_var, 10, 2000, width=7)
        sp.pack(side="left", padx=(8, 4))
        tk.Label(row2, text="张（份）· 推荐 100 张左右", bg=CARD, fg=MUTED,
                 font=self._font(9)).pack(side="left")

        btns = tk.Frame(c, bg=CARD)
        btns.pack(fill="x", pady=(0, 8))
        self.tare_btn = self._button(btns, "① 空盘去皮", self.cmd_tare,
                                     kind="neutral", padx=14, pady=7, fontsize=10)
        self.tare_btn.pack(side="left")
        self.cal_btn = self._button(btns, "② 放纸后标定并保存", self.cmd_calibrate,
                                    kind="primary", padx=16, pady=7, fontsize=10)
        self.cal_btn.pack(side="left", padx=(8, 0))

        self.tare_lbl = tk.Label(c, text="皮重：本次会话尚未采集", bg=CARD, fg=MUTED,
                                 font=self._font(9), anchor="w", justify="left")
        self.tare_lbl.pack(fill="x")
        self.profile_lbl = tk.Label(c, text="当前未载入校准档案", bg=CARD, fg=MUTED,
                                    font=self._font(9), anchor="w", justify="left",
                                    wraplength=400)
        self.profile_lbl.pack(fill="x", pady=(2, 6))

        row3 = tk.Frame(c, bg=CARD)
        row3.pack(fill="x")
        tk.Label(row3, text="已保存纸种", bg=CARD, fg=INK,
                 font=self._font(10)).pack(side="left")
        self.saved_var = tk.StringVar()
        self.saved_box = ttk.Combobox(row3, textvariable=self.saved_var, values=[],
                                      state="readonly", width=20, font=self._font(10))
        self.saved_box.pack(side="left", padx=(8, 0), fill="x", expand=True)
        self.saved_box.bind("<<ComboboxSelected>>", lambda e: self._on_saved_selected())

    def _build_count_card(self, parent):
        outer = tk.Frame(parent, bg=CARD, highlightbackground=LINE, highlightthickness=1)
        outer.pack(fill="x", pady=(0, 10))
        c = tk.Frame(outer, bg=CARD, padx=18, pady=12)
        c.pack(fill="both", expand=True)
        tk.Label(c, text="③ 计数结果", bg=CARD, fg=INK,
                 font=self._font(12, "bold")).pack(anchor="w")

        row = tk.Frame(c, bg=CARD)
        row.pack(fill="x")
        self.number_lbl = tk.Label(row, text="—", bg=CARD, fg=MUTED,
                                   font=self._font(56, "bold"))
        self.number_lbl.pack(side="left")
        unit_box = tk.Frame(row, bg=CARD)
        unit_box.pack(side="left", padx=(8, 0), pady=(26, 0))
        tk.Label(unit_box, text="张（份）", bg=CARD, fg=MUTED, font=self._font(15)).pack(anchor="w")
        tk.Label(unit_box, text="按校准单位计数", bg=CARD, fg="#9aa5b1",
                 font=self._font(8)).pack(anchor="w")
        self.status_pill = tk.Label(row, text="未连接设备", bg="#f1f5f9", fg=MUTED,
                                    font=self._font(9, "bold"), padx=12, pady=5)
        self.status_pill.pack(side="right", pady=(16, 0))

        self.detail_lbl = tk.Label(c, text="请先在左侧连接设备并完成校准", bg=CARD, fg=MUTED,
                                   font=self._font(10), anchor="w", justify="left",
                                   wraplength=560)
        self.detail_lbl.pack(fill="x", pady=(2, 0))
        self.note_lbl = tk.Label(c, text="", bg=CARD, fg=WARN, font=self._font(9),
                                 anchor="w", justify="left", wraplength=560)
        self.note_lbl.pack(fill="x", pady=(2, 0))

        bottom = tk.Frame(c, bg=CARD)
        bottom.pack(fill="x", pady=(10, 0))
        self.record_btn = self._button(bottom, "记录本次分发", self.cmd_record,
                                       kind="primary", padx=22, pady=9, fontsize=12)
        self.record_btn.pack(side="left")
        tk.Label(bottom, text="读数稳定后才可记录；自动追加到 分发记录.csv", bg=CARD,
                 fg=MUTED, font=self._font(9)).pack(side="left", padx=(12, 0))

    def _build_history_card(self, parent):
        c = self._card(parent, "分发记录",
                       "每次“记录本次分发”自动追加一行；CSV 可直接用 Excel 打开。", expand=True)
        tree_wrap = tk.Frame(c, bg=CARD)
        tree_wrap.pack(fill="both", expand=True, pady=(2, 6))
        cols = ("time", "profile", "count", "reading", "per")
        headings = {
            "time": "时间", "profile": "纸种", "count": "数量",
            "reading": "稳定读数（g）", "per": "单张读数（g）",
        }
        widths = {"time": 142, "profile": 130, "count": 70, "reading": 96, "per": 106}
        self.tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", height=6)
        for col in cols:
            self.tree.heading(col, text=headings[col], anchor="w")
            self.tree.column(col, width=widths[col], anchor="w",
                             stretch=(col == "profile"), minwidth=60)
        vsb = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")

        bar = tk.Frame(c, bg=CARD)
        bar.pack(fill="x")
        folder_btn = self._button(bar, "打开数据文件夹", self._open_folder,
                                  kind="neutral", padx=10, pady=3, fontsize=9)
        folder_btn.pack(side="left")
        self.history_count_lbl = tk.Label(bar, text="", bg=CARD, fg=MUTED,
                                          font=self._font(9))
        self.history_count_lbl.pack(side="right")

    # ------------------------------------------------------------------ 设备
    def _refresh_ports(self, announce=True):
        ports = core.list_serial_ports()
        self.port_box.configure(values=ports)
        if ports:
            # 仅串口模式下自动选中第一个串口；模拟模式不显示无关的 COM 口
            if self.mode_var.get() == MODE_SERIAL and self.port_var.get() not in ports:
                self.port_var.set(ports[0])
            if announce:
                self.set_status(f"发现 {len(ports)} 个串口：{', '.join(ports)}")
        else:
            self.port_var.set("")
            if announce or self.mode_var.get() == MODE_SERIAL:
                self.set_status(
                    "未发现串口。真实设备请先插好 USB 线并安装 pyserial；"
                    "模拟设备不受影响。"
                )

    def _on_mode_change(self):
        serial_mode = (self.mode_var.get() == MODE_SERIAL)
        self.port_box.configure(state="readonly" if serial_mode else "disabled")
        self.refresh_btn.configure(state="normal" if serial_mode else "disabled")
        if serial_mode:
            self.sim_frame.pack_forget()
            self.serial_hint.pack(fill="x", pady=(8, 0))
            if self.transport is not None:
                self._disconnect("已切换为 USB 串口模式。请选择串口后点击“连接设备”。")
            self._refresh_ports(announce=False)
        else:
            self.serial_hint.pack_forget()
            self.sim_frame.pack(fill="x", pady=(8, 0))
            if self.transport is not None:
                self._disconnect(quiet=True)
            self._connect_sim()

    def _on_connect_clicked(self):
        if self.transport is not None:
            self._disconnect("已断开连接。")
            return
        if self.mode_var.get() == MODE_SERIAL:
            self._connect_serial()
        else:
            self._connect_sim()

    def _begin_session(self, status_msg):
        self.filter.reset()
        self.snapshot = None
        self.pending_tare = None
        self.pending_spread = 0.0
        is_sim = isinstance(self.transport, core.SimulatorTransport)
        self.conn_banner.configure(text=f"● 已连接 · {self.transport.name}", fg="#86efac")
        self.connect_btn.configure(text="断开连接")
        if is_sim:
            self.device_hint.configure(
                text="模拟设备：噪声 0.08 g + 缓慢漂移 0.02 g/min，仅用于试用软件流程。")
        else:
            self.device_hint.configure(
                text=f"串口 {self.transport.port} · 115200 8N1 · 等待固件数据（W,克数）…")
        if self.profile is not None:
            self.tare_lbl.configure(
                text="皮重：本次连接尚未去皮；请清空托盘后点“① 空盘去皮”", fg=MUTED)
        else:
            self.tare_lbl.configure(text="皮重：本次会话尚未采集", fg=MUTED)
        self._render()
        self.set_status(status_msg)

    def _connect_sim(self):
        if isinstance(self.transport, core.SimulatorTransport):
            self._disconnect(quiet=True)
        try:
            mass = float(self.sim_mass_var.get())
            if not (0.3 <= mass <= 60.0):
                raise ValueError
            n = int(float(self.sim_count_var.get()))
            n = max(0, min(5000, n))
        except ValueError:
            messagebox.showwarning("模拟参数有误", "单张克重应为 0.3–60 之间的数字，模拟张数为整数。",
                                   parent=self.root)
            return
        t = core.SimulatorTransport()
        t.sheet_mass = mass
        t.set_count(n)
        t.open()
        self.transport = t
        self._begin_session(
            f"已连接模拟设备（托盘上模拟 {n} 张 × {mass:.2f} g）。先点“① 空盘去皮”，"
            "再把模拟张数调到约 100 张完成标定。")

    def _connect_serial(self):
        port = self.port_var.get().strip()
        if not port:
            messagebox.showwarning(
                "没有可用串口",
                "未发现串口。请确认：① 已安装 pyserial（python -m pip install pyserial）；"
                "② USB 线已插好；③ 已点击“刷新”。\n\n也可以先切回“模拟设备（试用）”体验流程。",
                parent=self.root)
            return
        t = core.SerialTransport(port)
        try:
            t.open()
        except core.TransportError as exc:
            messagebox.showerror("连接失败", str(exc), parent=self.root)
            self.set_status(f"连接失败：{exc}")
            return
        self.transport = t
        self._begin_session(
            f"串口 {port} 已连接。请确认托盘为空、读数稳定后点“① 空盘去皮”。")

    def _disconnect(self, message=None, quiet=False):
        if self.transport is not None:
            try:
                self.transport.close()
            except Exception:
                pass
        self.transport = None
        self.filter.reset()
        self.snapshot = None
        self.pending_tare = None
        self.pending_spread = 0.0
        self._pill_cache.pop(str(self.stab_lbl), None)
        self._pill_cache.pop(str(self.status_pill), None)
        self.conn_banner.configure(text="○ 未连接", fg="#cbd5e1")
        self.connect_btn.configure(text="连接设备")
        self.device_hint.configure(text="尚未连接设备。")
        self._render()
        if message and not quiet:
            self.set_status(message)

    def apply_sim(self):
        if not isinstance(self.transport, core.SimulatorTransport):
            return
        try:
            n = int(float(self.sim_count_var.get()))
            mass = float(self.sim_mass_var.get())
            if not (0 <= n <= 5000):
                raise ValueError
            if not (0.3 <= mass <= 60.0):
                raise ValueError
        except ValueError:
            messagebox.showwarning("模拟参数有误",
                                   "模拟张数为 0–5000 的整数，单张克重为 0.3–60 g 的数字。",
                                   parent=self.root)
            return
        self.transport.set_count(n)
        self.transport.sheet_mass = mass
        extra = ""
        if self.profile is not None and abs(mass - self.profile.per_count) > 0.05:
            extra = " 单张克重与已保存档案不一致，请重新校准。"
        self.set_status(f"模拟：托盘上放了 {n} 张，单张 {mass:.2f} g（约 {n * mass:.2f} g）。{extra}")

    # ------------------------------------------------------------------ 校准
    def _refresh_saved_list(self):
        names = sorted(self.profiles.keys())
        self.saved_box.configure(values=names)
        if self.profile is not None and self.profile.name in names:
            self.saved_var.set(self.profile.name)
        elif not names:
            self.saved_var.set("")

    def _show_profile_label(self):
        p = self.profile
        if p is None:
            self.profile_lbl.configure(text="当前未载入校准档案", fg=MUTED)
            return
        when = (p.calibrated_at or "")[:16]
        self.profile_lbl.configure(
            text=f"当前纸种「{p.name}」：单张（份）≈ {p.per_count:.3f} {p.unit} · "
                 f"参考 {p.ref_count} 张（份）· 校准 {when}",
            fg=INK)

    def _activate_profile(self, name, announce=True):
        p = self.profiles.get(name)
        if p is None:
            return
        self.profile = p
        self.name_var.set(p.name)
        self.saved_var.set(p.name)
        self.pending_tare = None
        self.pending_spread = 0.0
        self.tare_lbl.configure(
            text="皮重：放纸计数前请清空托盘并点“① 空盘去皮”，更新当前纸种零点", fg=MUTED)
        self._show_profile_label()
        self._render()
        if announce:
            self.set_status(f"已载入纸种「{name}」。放纸前请先空盘去皮。")

    def _on_saved_selected(self):
        name = self.saved_var.get()
        if name in self.profiles:
            self._activate_profile(name)

    def cmd_tare(self):
        if self.transport is None:
            messagebox.showinfo("未连接设备", "请先连接称重设备（或使用模拟设备）。",
                                parent=self.root)
            return
        snap = self.filter.snapshot()
        if snap.live_value is None:
            messagebox.showinfo("还没有读数", "设备还没有传来读数，请稍等 1 秒再试。",
                                parent=self.root)
            return
        if not snap.stable:
            messagebox.showinfo(
                "读数未稳定",
                "当前读数仍在波动。请保持托盘静止，等界面显示“读数稳定”后再点“空盘去皮”。",
                parent=self.root)
            return
        value = snap.stable_value
        spread = snap.spread or 0.0
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.pending_tare = value
        self.pending_spread = spread
        # 若当前纸种名称与已载入档案一致，同时更新该档案的零点（应对温漂 / 零点漂移）
        active = self.profile
        if active is not None and self.name_var.get().strip() == active.name:
            active.tare = value
            active.tare_spread = spread
            active.tare_at = now
            self.profiles[active.name] = active
            self.last_profile = active.name
            try:
                core.save_profiles(self.profiles, self.last_profile)
            except Exception as exc:
                self.set_status(f"零点已更新，但保存档案失败：{exc}")
            self.tare_lbl.configure(
                text=f"皮重已采集：{value:.3f} g（{now[11:]}）· 当前纸种零点已更新", fg=OK)
            self.set_status(
                f"去皮完成（空盘读数 {value:.3f} g）。当前纸种零点已更新，可以放纸计数；"
                "若要重新校准，请继续放参考纸张后点“② 放纸后标定并保存”。")
        else:
            self.tare_lbl.configure(
                text=f"皮重已采集：{value:.3f} g（{now[11:]}）· 请放参考纸张后标定", fg=OK)
            self.set_status("去皮完成。请放上参考纸张、输入实际张数，再点“② 放纸后标定并保存”。")
        self._render()

    def cmd_calibrate(self):
        if self.transport is None:
            messagebox.showinfo("未连接设备", "请先连接称重设备（或使用模拟设备）。",
                                parent=self.root)
            return
        if self.pending_tare is None:
            messagebox.showinfo(
                "请先空盘去皮",
                "标定需要本次连接下的空盘读数。请清空托盘，等读数稳定后先点“① 空盘去皮”。",
                parent=self.root)
            return
        snap = self.filter.snapshot()
        if snap.live_value is None:
            messagebox.showinfo("还没有读数", "设备还没有传来读数，请稍等 1 秒再试。",
                                parent=self.root)
            return
        if not snap.stable:
            messagebox.showinfo(
                "读数未稳定",
                "请保持参考纸张和托盘静止，等界面显示“读数稳定”后再点“② 放纸后标定并保存”。",
                parent=self.root)
            return
        name = self.name_var.get().strip() or "未命名纸种"
        try:
            ref_n = int(float(self.ref_var.get().strip()))
        except ValueError:
            messagebox.showwarning("参考数量有误", "参考数量应为正整数，例如 100。",
                                   parent=self.root)
            return
        if ref_n <= 0:
            messagebox.showwarning("参考数量有误", "参考数量必须大于 0。", parent=self.root)
            return
        if ref_n < 10:
            if not messagebox.askyesno(
                    "参考数量较少",
                    f"参考数量只有 {ref_n} 张（份），校准误差会明显变大。推荐 100 张左右。\n\n仍要继续吗？",
                    parent=self.root):
                return
        try:
            prof = core.make_profile(
                name, self.pending_tare, snap.stable_value, ref_n, unit="g",
                tare_spread=self.pending_spread, device=self.transport.name,
            )
        except ValueError as exc:
            messagebox.showwarning("无法完成标定", str(exc), parent=self.root)
            return
        if name in self.profiles:
            if not messagebox.askyesno(
                    "覆盖已有纸种",
                    f"已存在同名纸种「{name}」。\n用本次标定结果覆盖它吗？", parent=self.root):
                return
        self.profiles[name] = prof
        self.profile = prof
        self.last_profile = name
        self.pending_tare = None
        self.pending_spread = 0.0
        save_error = None
        try:
            core.save_profiles(self.profiles, name)
            core.record_calibration(prof, snap.spread or 0.0)
        except Exception as exc:
            save_error = str(exc)
        self._refresh_saved_list()
        self._show_profile_label()
        self.tare_lbl.configure(
            text=f"皮重已用于本次校准（{prof.tare:.3f} g）；再次标定请重新去皮", fg=MUTED)
        self._render()
        if save_error:
            self.set_status(f"标定结果已生效，但写入文件失败：{save_error}")
        else:
            self.set_status(
                f"校准已保存：{name} · 单张（份）≈ {prof.per_count:.3f} g"
                f"（参考 {ref_n} 张/份，稳定读数 {snap.stable_value:.2f} g）")

    # ------------------------------------------------------------------ 计数
    def cmd_record(self):
        if self.transport is None:
            messagebox.showinfo("未连接设备", "请先连接称重设备。", parent=self.root)
            return
        if self.profile is None:
            messagebox.showinfo("尚未校准", "请先完成左侧的“① 空盘去皮 → ② 放纸后标定并保存”。",
                                parent=self.root)
            return
        now_mono = time.monotonic()
        if now_mono < self._record_lock_until:
            self.set_status("刚刚已经记录过一次，请稍后再点，避免重复。")
            return
        snap = self.filter.snapshot()
        if snap.live_value is None or not snap.stable:
            messagebox.showinfo("读数未稳定", "请等界面显示“读数稳定”后再记录。",
                                parent=self.root)
            return
        est = core.estimate(snap.stable_value, self.profile)
        if not est.valid:
            messagebox.showwarning("读数异常", est.note or "当前读数不可用。", parent=self.root)
            return
        try:
            row = core.record_distribution(self.profile, snap.stable_value, est)
        except Exception as exc:
            messagebox.showerror("写入失败", f"无法写入分发记录：{exc}", parent=self.root)
            self.set_status(f"写入分发记录失败：{exc}")
            return
        self._record_lock_until = time.monotonic() + 0.8
        self.rows.append(row)
        self.tree.insert("", "end", values=self._display_row(row))
        self.tree.yview_moveto(1.0)
        self.history_count_lbl.configure(text=f"已显示 {len(self.rows)} 条记录")
        self.set_status(f"已记录：{row[1]} · {row[2]} 张（份）· {row[0]} · 已追加到 分发记录.csv")

    # ------------------------------------------------------------------ 刷新
    def _poll(self):
        try:
            if self.transport is not None:
                err = getattr(self.transport, "error", None)
                if err:
                    msg = str(err)
                    self._disconnect(quiet=True)
                    self.set_status(msg)
                    messagebox.showwarning("连接中断", msg, parent=self.root)
                else:
                    got = False
                    for _ in range(200):
                        reading = self.transport.read()
                        if reading is None:
                            break
                        self.filter.add(reading.value, reading.ts)
                        got = True
                    if got or self.snapshot is None:
                        self.snapshot = self.filter.snapshot()
                    self._render()
        except Exception as exc:  # 定时刷新不能因为一次异常而停止
            self.set_status(f"界面刷新异常：{exc}")
        finally:
            try:
                self.root.after(50, self._poll)
            except tk.TclError:
                pass

    def _render(self):
        snap = self.snapshot
        connected = self.transport is not None
        prof = self.profile
        live = snap.live_value if snap is not None else None
        stable = bool(snap is not None and snap.stable and snap.stable_value is not None)

        reading_text = f"{live:.2f} g" if (connected and live is not None) else "-- g"
        self._set(self.reading_lbl, reading_text)
        if not connected:
            self._pill(self.stab_lbl, "— 未连接", "#f1f5f9", MUTED)
        elif live is None:
            self._pill(self.stab_lbl, "等待数据…", "#f1f5f9", MUTED)
        elif stable:
            self._pill(self.stab_lbl, "● 读数稳定", "#dcfce7", OK)
        else:
            self._pill(self.stab_lbl, "○ 波动中…", "#fef3c7", WARN)

        def disable_record():
            self.record_btn.configure(state="disabled", bg="#a9b7c6",
                                      activebackground="#a9b7c6", cursor="arrow")

        def enable_record():
            self.record_btn.configure(state="normal", bg=ACCENT,
                                      activebackground=ACCENT_DARK, cursor="hand2")

        if not connected:
            self.number_lbl.configure(text="—", fg=MUTED)
            self._pill(self.status_pill, "未连接设备", "#f1f5f9", MUTED)
            self._set(self.detail_lbl, "请在左侧连接称重设备（或先用模拟设备试用）。")
            self._set(self.note_lbl, "")
            disable_record()
            return
        if prof is None:
            self.number_lbl.configure(text="—", fg=MUTED)
            self._pill(self.status_pill, "尚未校准", "#fef3c7", WARN)
            self._set(self.detail_lbl,
                      "请按左侧步骤操作：清空托盘 → ① 空盘去皮 → 放上参考纸张 → ② 放纸后标定并保存。")
            self._set(self.note_lbl, "")
            disable_record()
            return
        if live is None:
            self.number_lbl.configure(text="—", fg=MUTED)
            self._pill(self.status_pill, "等待读数…", "#f1f5f9", MUTED)
            self._set(self.detail_lbl, "设备还没有传来读数，请稍候。")
            self._set(self.note_lbl, "")
            disable_record()
            return

        if stable:
            est = core.estimate(snap.stable_value, prof)
            self.number_lbl.configure(text=str(est.count) if est.valid else "—",
                                      fg=NAVY if est.valid else BAD)
            if est.valid:
                self._pill(self.status_pill, "● 读数稳定 · 可记录", "#dcfce7", OK)
                enable_record()
            else:
                self._pill(self.status_pill, "读数异常", "#fee2e2", BAD)
                disable_record()
            self._set(
                self.detail_lbl,
                f"折算 {est.raw:.2f} 张（份） · 偏差 {est.residual:+.2f} · "
                f"稳定读数 {snap.stable_value:.2f} g",
            )
            self._set(self.note_lbl, ("⚠ " + est.note) if est.note else "")
        else:
            est = core.estimate(live, prof)
            self.number_lbl.configure(text=str(est.count) if est.valid else "—", fg="#8a97a6")
            self._pill(self.status_pill, "波动中 · 等待稳定", "#fef3c7", WARN)
            disable_record()
            self._set(
                self.detail_lbl,
                f"实时估算：{est.raw:.2f} 张（份） · 当前读数 {live:.2f} g · 等读数稳定后锁定",
            )
            self._set(self.note_lbl, "")

    def _reload_tree(self):
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        for row in self.rows:
            self.tree.insert("", "end", values=self._display_row(row))
        if self.rows:
            self.tree.yview_moveto(1.0)
        self.history_count_lbl.configure(text=f"已显示 {len(self.rows)} 条记录")

    @staticmethod
    def _display_row(row):
        # CSV 列序：时间, 纸种, 数量, 稳定读数, 皮重, 单张读数, 设备, 参考数量, 折算值
        # 界面列序：时间, 纸种, 数量, 稳定读数, 单张读数
        return (row[0], row[1], row[2], row[3], row[5])

    def _open_folder(self):
        try:
            if sys.platform.startswith("win"):
                os.startfile(str(core.APP_DIR))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", str(core.APP_DIR)])
            else:
                subprocess.Popen(["xdg-open", str(core.APP_DIR)])
        except Exception as exc:
            messagebox.showwarning("无法打开文件夹", str(exc), parent=self.root)

    def set_status(self, text):
        self.status_lbl.configure(text=text)

    def _on_close(self):
        try:
            if self.transport is not None:
                self.transport.close()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    # ------------------------------------------------------------------ 启动
    def start(self, auto_sim=True):
        if self.last_profile and self.last_profile in self.profiles:
            self._activate_profile(self.last_profile, announce=False)
        self._refresh_saved_list()
        if auto_sim and self.mode_var.get() == MODE_SIM:
            self._connect_sim()


# ============================================================================
# 启动方式
# ============================================================================
def run_gui() -> int:
    if not HAS_TK:
        print("当前 Python 没有可用的 tkinter，无法启动图形界面。")
        print("Windows 请安装官方 Python（自带 tkinter），或运行 python paper_counter.py --selftest 验证算法。")
        return 1
    root = tk.Tk()
    app = PaperCounterApp(root)
    app.start(auto_sim=True)
    root.mainloop()
    return 0


def run_smoke() -> int:
    """无界面自动走一遍完整流程；数据写入临时目录，结束后清理。"""
    if not HAS_TK:
        print("SMOKE SKIP: tkinter 不可用")
        return 1
    original_dir = core.APP_DIR
    # 不用 tempfile.mkdtemp：Windows 上它会收紧目录 ACL，在受限环境里反而写不进去
    tmp = original_dir / f"_smoke_{os.getpid()}_{int(time.time())}"
    tmp.mkdir(parents=True, exist_ok=True)
    core.set_data_dir(tmp)
    root = None
    app = None
    ok = True
    try:
        root = tk.Tk()
        root.withdraw()
        app = PaperCounterApp(root)

        def pump(seconds):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                root.update()
                time.sleep(0.01)

        def wait_stable(timeout=6.0):
            end = time.monotonic() + timeout
            snap = None
            while time.monotonic() < end:
                root.update()
                snap = app.filter.snapshot()
                if snap.stable:
                    return snap
                time.sleep(0.02)
            return snap

        app.start(auto_sim=True)
        pump(0.3)
        snap = wait_stable()
        assert snap is not None and snap.stable, "模拟空盘读数未稳定"
        app.cmd_tare()
        assert app.pending_tare is not None, "空盘去皮失败"
        sim = app.transport
        assert isinstance(sim, core.SimulatorTransport)

        sim.set_count(100)
        pump(0.35)
        snap = wait_stable()
        assert snap is not None and snap.stable, "100 张参考读数未稳定"
        app.name_var.set("冒烟测试纸种")
        app.ref_var.set("100")
        app.cmd_calibrate()
        assert app.profile is not None and app.profile.name == "冒烟测试纸种", "标定失败"
        assert abs(app.profile.per_count - core.DEFAULT_SHEET_G) < 0.05, \
            f"单张读数异常：{app.profile.per_count}"

        results = []
        for n in (1, 37, 150, 321, 58):
            sim.set_count(n)
            pump(0.35)
            snap = wait_stable()
            assert snap is not None and snap.stable, f"{n} 张读数一直未稳定"
            est = core.estimate(snap.stable_value, app.profile)
            results.append((n, est.count, round(est.raw, 2)))
            assert est.count == n, f"计数错误：真实 {n}，显示 {est.count}（折算 {est.raw:.2f}）"

        app.cmd_record()
        pump(0.1)
        assert core.HISTORY_FILE.exists(), "分发记录未生成"
        rows = core.history_rows(10)
        assert len(rows) == 1, f"记录行数异常：{len(rows)}"
        shown = app.tree.item(app.tree.get_children()[0], "values")
        assert shown[2] == "58" and abs(float(shown[4]) - app.profile.per_count) < 1e-3, \
            f"记录列表显示列错位：{shown}"
        assert core.PROFILE_FILE.exists(), "纸种档案未生成"
        detail = "；".join(f"{n}→{got}（折算 {raw}）" for n, got, raw in results)
        print("SMOKE PASS:", detail)
        print(f"单张读数：{app.profile.per_count:.4f} g（真值 {core.DEFAULT_SHEET_G:.2f} g）；"
              f"分发记录 {len(rows)} 行；纸种档案已生成")
    except AssertionError as exc:
        ok = False
        print("SMOKE FAIL:", exc)
    except Exception as exc:
        ok = False
        print("SMOKE ERROR:", repr(exc))
        traceback.print_exc()
    finally:
        try:
            if app is not None:
                app._on_close()
            elif root is not None:
                root.destroy()
        except Exception:
            pass
        core.set_data_dir(original_dir)
        for _ in range(3):
            try:
                shutil.rmtree(tmp)
                break
            except OSError:
                time.sleep(0.2)
    return 0 if ok else 1


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=f"{core.APP_NAME} · 电脑端原型 v{core.APP_VERSION}")
    parser.add_argument("--selftest", action="store_true", help="运行核心算法自检（无需硬件）")
    parser.add_argument("--smoke", action="store_true", help="自动冒烟测试完整界面流程")
    parser.add_argument("--version", action="version", version=f"{core.APP_NAME} {core.APP_VERSION}")
    args = parser.parse_args(argv)
    if args.selftest:
        return core.selftest()
    if args.smoke:
        return run_smoke()
    return run_gui()


if __name__ == "__main__":
    sys.exit(main())
