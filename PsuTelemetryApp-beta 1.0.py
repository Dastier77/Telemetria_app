from collections import deque
import json
import math
from pathlib import Path
import threading
import time
import customtkinter as ctk
from PIL import Image
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure
import serial
from serial import SerialException
import serial.tools.list_ports

DEFAULT_BAUD = 115200
OUTPUT_FILE = "telemetry_obs.txt"
CONFIG_FILE = Path(__file__).with_name("psu_config.json")
HISTORY_LEN = 150

# Valores por defecto (se sobrescriben si existe psu_config.json):
SET_VOLTAGE_V = 1.00
VOLTAGE_OFFSET_V = 0.02
CURRENT_OFFSET_A = -0.009
CURRENT_SCALE = 1.00
CLP_CURRENT_A = 0.48
IDLE_OVP_MAX_CURRENT_A = 0.020  # Corriente máxima para considerar "sin carga" en Auto OVP
WARN_CURRENT_A = 2.50

HEIGHT_WITH_GRAPH = 545
HEIGHT_COMPACT = 245
WIDTH_MAIN = 600
WIDTH_DRAWER = 230

CARD_BG = "#e2e6ec"
CARD_BORDER = "#b8c0cc"
TEXT_DARK = "#14161a"
TEXT_VOLT = "#d94e00"
TEXT_WARN = "#c81e1e"
LOGO_FILE = Path(__file__).with_name("logo.png")
ICON_FILE = Path(__file__).with_name("icon.ico")


class PsuTelemetryApp(ctk.CTk):

  def __init__(self):
    super().__init__()
    self.title("DASTIER-Telemetría ESP32/INA219 BETA 1.0 FREE")
    self.resizable(False, False)
    ctk.set_appearance_mode("dark")

    self.set_voltage = float(SET_VOLTAGE_V)
    self.clp_current = float(CLP_CURRENT_A)
    self.voltage_offset = float(VOLTAGE_OFFSET_V)
    self.current_offset = float(CURRENT_OFFSET_A)
    self.current_scale = float(CURRENT_SCALE)
    self.auto_ovp_idle = True
    self._load_config()

    self.running = False
    self.serial_thread = None
    self.shunt_factor = 1.0  # 1.0 = 0.1 ohm | 2.0 = 0.05 ohm
    self.graph_enabled = True
    self.drawer_open = False
    self.hold_enabled = False
    self.topmost_enabled = False
    self.clp_enabled = False
    self.ovp_triggered = False
    self._tick = 0

    self.peak_v = 0.0
    self.peak_i = 0.0
    self.peak_w = 0.0

    self.hist_v = deque(maxlen=HISTORY_LEN)
    self.hist_i = deque(maxlen=HISTORY_LEN)

    self._build_ui()
    self._sync_drawer_inputs()
    self._apply_window_size()
    self._refresh_ports()
    self._apply_window_icon()
    self._write_obs("00.00V | 0.000A | 000.0W")
    self.attributes("-alpha", 1.0)

  @staticmethod
  def _load_brand_logo(height: int = 24) -> "ctk.CTkImage | None":
    if not LOGO_FILE.exists():
      return None
    try:
      with Image.open(LOGO_FILE) as img:
        rgba = img.convert("RGBA")
        w, h = rgba.size
        if h <= 0 or w <= 0:
          return None
        ratio = height / float(h)
        target_w = max(16, min(140, int(round(w * ratio))))
        resized = rgba.resize((target_w, height), Image.Resampling.LANCZOS)
        return ctk.CTkImage(light_image=resized, dark_image=resized, size=(target_w, height))
    except Exception:
      return None

  def _apply_window_icon(self):
    if ICON_FILE.exists():
      try:
        self.iconbitmap(str(ICON_FILE))
        return
      except Exception:
        pass
    if LOGO_FILE.exists():
      try:
        with Image.open(LOGO_FILE) as img:
          ico_path = Path(__file__).with_name("_runtime_icon.ico")
          img.convert("RGBA").resize((32, 32), Image.Resampling.LANCZOS).save(
              ico_path, format="ICO", sizes=[(16, 16), (32, 32)]
          )
          self.iconbitmap(str(ico_path))
      except Exception:
        pass

  def _load_config(self):
    if not CONFIG_FILE.exists():
      return
    try:
      data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
      self.set_voltage = float(data.get("set_voltage_v", self.set_voltage))
      self.clp_current = float(data.get("clp_current_a", self.clp_current))
      self.voltage_offset = float(
          data.get("voltage_offset_v", self.voltage_offset)
      )
      self.current_offset = float(
          data.get("current_offset_a", self.current_offset)
      )
      self.current_scale = float(data.get("current_scale", self.current_scale))
      self.auto_ovp_idle = bool(data.get("auto_ovp_idle", self.auto_ovp_idle))
    except (OSError, ValueError, TypeError):
      pass

  def _save_config(self):
    try:
      v_set = float(self.set_v_entry.get().replace(",", "."))
      i_set = float(self.set_i_entry.get().replace(",", "."))
      v_off = float(self.v_off_entry.get().replace(",", "."))
      i_off = float(self.i_off_entry.get().replace(",", "."))
    except ValueError:
      self.save_feedback_lbl.configure(
          text="Revisá los números", text_color="#ff6b6b"
      )
      return

    self.set_voltage = v_set
    self.clp_current = i_set
    self.voltage_offset = round(v_off, 3)
    self.current_offset = round(i_off, 4)
    self.auto_ovp_idle = self.auto_ovp_switch.get() == 1
    self._sync_drawer_inputs()

    payload = {
        "set_voltage_v": self.set_voltage,
        "clp_current_a": self.clp_current,
        "voltage_offset_v": self.voltage_offset,
        "current_offset_a": self.current_offset,
        "current_scale": self.current_scale,
        "auto_ovp_idle": self.auto_ovp_idle,
    }
    try:
      CONFIG_FILE.write_text(
          json.dumps(payload, indent=2), encoding="utf-8"
      )
      self.save_feedback_lbl.configure(
          text="Guardado OK", text_color="#4ade80"
      )
    except OSError:
      self.save_feedback_lbl.configure(
          text="Error al guardar", text_color="#ff6b6b"
      )

  def _sync_drawer_inputs(self):
    self.set_v_entry.delete(0, "end")
    self.set_v_entry.insert(0, f"{self.set_voltage:.2f}")
    self.set_i_entry.delete(0, "end")
    self.set_i_entry.insert(0, f"{self.clp_current:.3f}")
    self.v_off_entry.delete(0, "end")
    self.v_off_entry.insert(0, f"{self.voltage_offset:+.2f}")
    self.i_off_entry.delete(0, "end")
    self.i_off_entry.insert(0, f"{self.current_offset:+.3f}")
    if self.auto_ovp_idle:
      self.auto_ovp_switch.select()
    else:
      self.auto_ovp_switch.deselect()

  def _apply_window_size(self):
    height = HEIGHT_WITH_GRAPH if self.graph_enabled else HEIGHT_COMPACT
    width = WIDTH_MAIN + (WIDTH_DRAWER if self.drawer_open else 0)
    self.geometry(f"{width}x{height}")

  def _toggle_drawer(self):
    self.drawer_open = not self.drawer_open
    if self.drawer_open:
      self._sync_drawer_inputs()
      self.save_feedback_lbl.configure(text="")
      self.drawer_frame.pack(
          side="right", fill="y", padx=(0, 14), pady=12
      )
      self.drawer_toggle_btn.configure(
          text="◂ Set", fg_color="#ff6600", hover_color="#e05500"
      )
    else:
      self.drawer_frame.pack_forget()
      self.drawer_toggle_btn.configure(
          text="Set ▸", fg_color="#383844", hover_color="#4c4c5c"
      )
    self._apply_window_size()

  def _build_ui(self):
    main_col = ctk.CTkFrame(self, fg_color="transparent")
    main_col.pack(side="left", fill="both", expand=True)

    # --- Pestaña / panel lateral desplegable (estilo cajón Winamp) ---
    self.drawer_frame = ctk.CTkFrame(
        self, width=WIDTH_DRAWER, fg_color="#24242c", corner_radius=8
    )

    ctk.CTkLabel(
        self.drawer_frame,
        text="SET FUENTE / CALIBRACIÓN",
        font=("Consolas", 11, "bold"),
        text_color="#ff9e5e",
    ).pack(anchor="w", padx=12, pady=(12, 8))

    ctk.CTkLabel(
        self.drawer_frame,
        text="Voltaje seteado (V)",
        font=("Segoe UI", 11),
        text_color="#d0d0dc",
    ).pack(anchor="w", padx=12)
    self.set_v_entry = ctk.CTkEntry(
        self.drawer_frame, font=("Consolas", 12), height=28
    )
    self.set_v_entry.pack(fill="x", padx=12, pady=(2, 8))

    ctk.CTkLabel(
        self.drawer_frame,
        text="Corriente / CLP ref. (A)",
        font=("Segoe UI", 11),
        text_color="#d0d0dc",
    ).pack(anchor="w", padx=12)
    self.set_i_entry = ctk.CTkEntry(
        self.drawer_frame, font=("Consolas", 12), height=28
    )
    self.set_i_entry.pack(fill="x", padx=12, pady=(2, 10))

    ctk.CTkLabel(
        self.drawer_frame,
        text="Offset Voltaje (0.01 V)",
        font=("Segoe UI", 11),
        text_color="#ff9e5e",
    ).pack(anchor="w", padx=12)
    v_off_row = ctk.CTkFrame(self.drawer_frame, fg_color="transparent")
    v_off_row.pack(fill="x", padx=12, pady=(2, 8))

    ctk.CTkButton(
        v_off_row,
        text="-",
        width=32,
        height=28,
        fg_color="#383844",
        hover_color="#4c4c5c",
        command=lambda: self._step_voltage_offset(-0.01),
    ).pack(side="left", padx=(0, 4))

    self.v_off_entry = ctk.CTkEntry(
        v_off_row, font=("Consolas", 12), height=28, justify="center"
    )
    self.v_off_entry.pack(side="left", fill="x", expand=True)

    ctk.CTkButton(
        v_off_row,
        text="+",
        width=32,
        height=28,
        fg_color="#383844",
        hover_color="#4c4c5c",
        command=lambda: self._step_voltage_offset(0.01),
    ).pack(side="left", padx=(4, 0))

    ctk.CTkLabel(
        self.drawer_frame,
        text="Offset Corriente (0.005 A)",
        font=("Segoe UI", 11),
        text_color="#4dd0e1",
    ).pack(anchor="w", padx=12)
    i_off_row = ctk.CTkFrame(self.drawer_frame, fg_color="transparent")
    i_off_row.pack(fill="x", padx=12, pady=(2, 10))

    ctk.CTkButton(
        i_off_row,
        text="-",
        width=32,
        height=28,
        fg_color="#383844",
        hover_color="#4c4c5c",
        command=lambda: self._step_current_offset(-0.005),
    ).pack(side="left", padx=(0, 4))

    self.i_off_entry = ctk.CTkEntry(
        i_off_row, font=("Consolas", 12), height=28, justify="center"
    )
    self.i_off_entry.pack(side="left", fill="x", expand=True)

    ctk.CTkButton(
        i_off_row,
        text="+",
        width=32,
        height=28,
        fg_color="#383844",
        hover_color="#4c4c5c",
        command=lambda: self._step_current_offset(0.005),
    ).pack(side="left", padx=(4, 0))

    self.auto_ovp_switch = ctk.CTkSwitch(
        self.drawer_frame,
        text="OVP sin carga",
        font=("Segoe UI", 11),
        progress_color="#ff6600",
        command=self._on_auto_ovp_toggle,
    )
    self.auto_ovp_switch.pack(anchor="w", padx=12, pady=(0, 12))

    save_btn = ctk.CTkButton(
        self.drawer_frame,
        text="Guardar",
        height=32,
        fg_color="#ff6600",
        hover_color="#e05500",
        font=("Segoe UI", 12, "bold"),
        command=self._save_config,
    )
    save_btn.pack(fill="x", padx=12, pady=(0, 6))

    self.save_feedback_lbl = ctk.CTkLabel(
        self.drawer_frame,
        text="",
        font=("Segoe UI", 11),
        text_color="#a0a0b0",
    )
    self.save_feedback_lbl.pack(padx=12)

    # --- Barra superior: puerto, shunt, gráfico, drawer y conexión ---
    top_frame = ctk.CTkFrame(main_col, fg_color="#24242c", corner_radius=8)
    top_frame.pack(fill="x", padx=14, pady=(12, 6))

    self._brand_logo_img = self._load_brand_logo(height=24)
    if self._brand_logo_img is not None:
      ctk.CTkLabel(
          top_frame,
          image=self._brand_logo_img,
          text="",
      ).pack(side="left", padx=(10, 4), pady=8)

    self.port_menu = ctk.CTkOptionMenu(
        top_frame, values=["COM3"], width=90
    )
    self.port_menu.pack(side="left", padx=(4 if self._brand_logo_img is not None else 10, 4), pady=8)

    refresh_btn = ctk.CTkButton(
        top_frame,
        text="↻",
        width=28,
        fg_color="#383844",
        hover_color="#4c4c5c",
        command=self._refresh_ports,
    )
    refresh_btn.pack(side="left", padx=(0, 6), pady=8)

    self.shunt_switch = ctk.CTkSwitch(
        top_frame,
        text="0.05Ω",
        width=64,
        progress_color="#ff6600",
        command=self._toggle_shunt,
    )
    self.shunt_switch.pack(side="left", padx=4, pady=8)

    self.graph_switch = ctk.CTkSwitch(
        top_frame,
        text="Gráfico",
        width=70,
        progress_color="#ff6600",
        command=self._toggle_graph,
    )
    self.graph_switch.select()
    self.graph_switch.pack(side="left", padx=4, pady=8)

    self.connect_btn = ctk.CTkButton(
        top_frame,
        text="Conectar",
        width=86,
        fg_color="#ff6600",
        hover_color="#e05500",
        command=self._toggle_connection,
    )
    self.connect_btn.pack(side="right", padx=(4, 10), pady=8)

    self.drawer_toggle_btn = ctk.CTkButton(
        top_frame,
        text="Set ▸",
        width=58,
        fg_color="#383844",
        hover_color="#4c4c5c",
        command=self._toggle_drawer,
    )
    self.drawer_toggle_btn.pack(side="right", padx=2, pady=8)

    # --- Tarjetas redondeadas gris claro: V, A, W ---
    readout_frame = ctk.CTkFrame(main_col, fg_color="#24242c", corner_radius=8)
    readout_frame.pack(fill="x", padx=14, pady=6)

    v_card = ctk.CTkFrame(
        readout_frame,
        fg_color=CARD_BG,
        corner_radius=12,
        border_width=1,
        border_color=CARD_BORDER,
    )
    v_card.pack(fill="x", padx=10, pady=(10, 6))

    self.voltage_lbl = ctk.CTkLabel(
        v_card,
        text="00.00V",
        font=("Consolas", 34, "bold"),
        text_color=TEXT_VOLT,
    )
    self.voltage_lbl.pack(pady=5)

    sub_frame = ctk.CTkFrame(readout_frame, fg_color="transparent")
    sub_frame.pack(fill="x", padx=10, pady=(0, 10))

    a_card = ctk.CTkFrame(
        sub_frame,
        fg_color=CARD_BG,
        corner_radius=12,
        border_width=1,
        border_color=CARD_BORDER,
    )
    a_card.pack(side="left", fill="x", expand=True, padx=(0, 5))

    self.current_lbl = ctk.CTkLabel(
        a_card,
        text="0.000A",
        font=("Consolas", 22, "bold"),
        text_color=TEXT_DARK,
    )
    self.current_lbl.pack(pady=5)

    w_card = ctk.CTkFrame(
        sub_frame,
        fg_color=CARD_BG,
        corner_radius=12,
        border_width=1,
        border_color=CARD_BORDER,
    )
    w_card.pack(side="left", fill="x", expand=True, padx=(5, 0))

    self.power_lbl = ctk.CTkLabel(
        w_card,
        text="000.0W",
        font=("Consolas", 22, "bold"),
        text_color=TEXT_DARK,
    )
    self.power_lbl.pack(pady=5)

    # --- Franja de utilidad: Picos + CLP + OVP + Hold + Encima ---
    tools_frame = ctk.CTkFrame(main_col, fg_color="#24242c", corner_radius=8)
    tools_frame.pack(fill="x", padx=14, pady=(2, 6))

    self.peak_lbl = ctk.CTkLabel(
        tools_frame,
        text="Pico: 00.00V | 0.000A | 000.0W",
        font=("Consolas", 10, "bold"),
        text_color="#d8d8e4",
    )
    self.peak_lbl.pack(side="left", padx=(10, 4), pady=6)

    clear_peak_btn = ctk.CTkButton(
        tools_frame,
        text="↺",
        width=24,
        height=24,
        fg_color="#383844",
        hover_color="#4c4c5c",
        command=self._reset_peaks,
    )
    clear_peak_btn.pack(side="left", padx=(0, 6), pady=6)

    self.topmost_btn = ctk.CTkButton(
        tools_frame,
        text="Encima",
        width=56,
        height=24,
        fg_color="#383844",
        hover_color="#4c4c5c",
        command=self._toggle_topmost,
    )
    self.topmost_btn.pack(side="right", padx=(3, 10), pady=6)

    self.hold_btn = ctk.CTkButton(
        tools_frame,
        text="Hold",
        width=48,
        height=24,
        fg_color="#383844",
        hover_color="#4c4c5c",
        command=self._toggle_hold,
    )
    self.hold_btn.pack(side="right", padx=3, pady=6)

    self.ovp_btn = ctk.CTkButton(
        tools_frame,
        text="OVP",
        width=44,
        height=24,
        fg_color="#383844",
        hover_color="#4c4c5c",
        command=self._clear_ovp,
    )
    self.ovp_btn.pack(side="right", padx=3, pady=6)

    self.clp_btn = ctk.CTkButton(
        tools_frame,
        text="CLP",
        width=44,
        height=24,
        fg_color="#383844",
        hover_color="#4c4c5c",
        command=self._toggle_clp,
    )
    self.clp_btn.pack(side="right", padx=3, pady=6)

    # --- Osciloscopio inferior activable ---
    self.scope_frame = ctk.CTkFrame(main_col, fg_color="#24242c", corner_radius=8)
    self.scope_frame.pack(fill="both", expand=True, padx=14, pady=6)

    fig = Figure(figsize=(4.2, 1.85), dpi=100, facecolor="#24242c")
    self.ax_v = fig.add_subplot(111)
    self.ax_v.set_facecolor("#18181e")
    self.ax_v.tick_params(axis="x", colors="#808092", labelsize=7)
    self.ax_v.tick_params(axis="y", colors="#ff6600", labelsize=7)
    self.ax_v.set_ylabel("Voltaje", color="#ff6600", fontsize=8)
    self.ax_v.grid(
        True,
        which="major",
        linestyle=":",
        linewidth=0.65,
        color="#3b3b4a",
        alpha=0.9,
    )
    self.ax_v.set_axisbelow(True)
    for spine in self.ax_v.spines.values():
      spine.set_color("#383844")

    self.ax_i = self.ax_v.twinx()
    self.ax_i.tick_params(axis="y", colors="#00d8ff", labelsize=7)
    self.ax_i.set_ylabel("Amperaje", color="#00d8ff", fontsize=8)
    self.ax_i.spines["top"].set_visible(False)
    self.ax_i.spines["left"].set_color("#383844")
    self.ax_i.spines["right"].set_color("#383844")

    (self.line_v,) = self.ax_v.plot(
        [], [], color="#ff6600", linewidth=1.6
    )
    (self.line_i,) = self.ax_i.plot(
        [], [], color="#00d8ff", linewidth=1.4
    )

    fig.subplots_adjust(left=0.15, right=0.85, top=0.93, bottom=0.16)

    self.canvas = FigureCanvasTkAgg(fig, master=self.scope_frame)
    self.canvas.get_tk_widget().pack(fill="both", expand=True, padx=6, pady=6)

    # --- Barra de transparencia global (-alpha), ocultable junto al gráfico ---
    self.alpha_frame = ctk.CTkFrame(main_col, fg_color="#24242c", corner_radius=8)
    self.alpha_frame.pack(fill="x", padx=14, pady=(2, 4))

    self.alpha_lbl = ctk.CTkLabel(
        self.alpha_frame,
        text="Opacidad: 100%",
        font=("Segoe UI", 11),
        text_color="#d0d0dc",
        width=105,
        anchor="w",
    )
    self.alpha_lbl.pack(side="left", padx=(10, 6), pady=6)

    self.alpha_slider = ctk.CTkSlider(
        self.alpha_frame,
        from_=0.35,
        to=1.0,
        number_of_steps=65,
        progress_color="#ff6600",
        button_color="#ff6600",
        button_hover_color="#e05500",
        command=self._set_opacity,
    )
    self.alpha_slider.set(1.0)
    self.alpha_slider.pack(
        side="left", fill="x", expand=True, padx=(4, 12), pady=6
    )

    self.status_lbl = ctk.CTkLabel(
        main_col,
        text="Desconectado — Shunt 0.10 Ω (máx. ~3.2 A)",
        font=("Segoe UI", 12),
        text_color="#a0a0b0",
    )
    self.status_lbl.pack(pady=(2, 10))

  def _on_auto_ovp_toggle(self):
    self.auto_ovp_idle = self.auto_ovp_switch.get() == 1

  def _step_voltage_offset(self, delta: float):
    self.voltage_offset = round(self.voltage_offset + delta, 2)
    self.v_off_entry.delete(0, "end")
    self.v_off_entry.insert(0, f"{self.voltage_offset:+.2f}")

  def _step_current_offset(self, delta: float):
    self.current_offset = round(self.current_offset + delta, 3)
    self.i_off_entry.delete(0, "end")
    self.i_off_entry.insert(0, f"{self.current_offset:+.3f}")

  def _apply_clp_style(self):
    if self.clp_enabled:
      self.clp_btn.configure(
          fg_color="#d97706", hover_color="#b45309", text_color="#14161a"
      )
    else:
      self.clp_btn.configure(
          fg_color="#383844", hover_color="#4c4c5c", text_color="#ffffff"
      )

  def _apply_ovp_style(self):
    if self.ovp_triggered:
      self.ovp_btn.configure(
          fg_color="#c81e1e", hover_color="#991b1b", text_color="#ffffff"
      )
    else:
      self.ovp_btn.configure(
          fg_color="#383844", hover_color="#4c4c5c", text_color="#ffffff"
      )

  def _toggle_clp(self):
    self.clp_enabled = not self.clp_enabled
    if self.clp_enabled and self.ovp_triggered:
      self.ovp_triggered = False
      self._apply_ovp_style()
    self._apply_clp_style()
    self._refresh_status_text()

  def _clear_ovp(self):
    self.ovp_triggered = False
    self._apply_ovp_style()
    self._refresh_status_text()

  def _refresh_status_text(self, base: str | None = None):
    if base is None:
      base = (
          f"Leyendo {self.port_menu.get()} @ {DEFAULT_BAUD} bps"
          if self.running
          else "Desconectado"
      )
    flags = []
    if self.ovp_triggered:
      flags.append("AVISO OVP")
    if self.clp_enabled:
      flags.append("CLP ACTIVO")
    if self.hold_enabled:
      flags.append("HOLD")
    if flags:
      self.status_lbl.configure(
          text=f"{base} — {' | '.join(flags)}",
          text_color="#ff6b6b" if self.ovp_triggered else "#f59e0b",
      )
    else:
      self.status_lbl.configure(text=base, text_color="#a0a0b0")

  def _reset_peaks(self):
    self.peak_v = 0.0
    self.peak_i = 0.0
    self.peak_w = 0.0
    self.peak_lbl.configure(text="Pico: 00.00V | 0.000A | 000.0W")

  def _toggle_hold(self):
    self.hold_enabled = not self.hold_enabled
    if self.hold_enabled:
      self.hold_btn.configure(fg_color="#ff6600", hover_color="#e05500")
    else:
      self.hold_btn.configure(fg_color="#383844", hover_color="#4c4c5c")
    self._refresh_status_text()

  def _toggle_topmost(self):
    self.topmost_enabled = not self.topmost_enabled
    self.attributes("-topmost", self.topmost_enabled)
    if self.topmost_enabled:
      self.topmost_btn.configure(fg_color="#ff6600", hover_color="#e05500")
    else:
      self.topmost_btn.configure(fg_color="#383844", hover_color="#4c4c5c")

  def _set_opacity(self, value: float):
    alpha = round(float(value), 2)
    self.attributes("-alpha", alpha)
    self.alpha_lbl.configure(text=f"Opacidad: {int(round(alpha * 100))}%")

  @staticmethod
  def _nice_ceiling(value: float, step: float, minimum: float) -> float:
    target = max(minimum, value * 1.15)
    return math.ceil(target / step) * step

  def _toggle_graph(self):
    self.graph_enabled = self.graph_switch.get() == 1
    if self.graph_enabled:
      self.scope_frame.pack(
          fill="both", expand=True, padx=14, pady=6, before=self.status_lbl
      )
      self.alpha_frame.pack(
          fill="x", padx=14, pady=(2, 4), before=self.status_lbl
      )
      self._redraw_graph()
    else:
      self.scope_frame.pack_forget()
      self.alpha_frame.pack_forget()
    self._apply_window_size()

  def _refresh_ports(self):
    ports = [p.device for p in serial.tools.list_ports.comports()]
    if not ports:
      ports = ["COM3"]
    self.port_menu.configure(values=ports)
    self.port_menu.set(ports[0])

  def _toggle_shunt(self):
    if self.shunt_switch.get() == 1:
      self.shunt_factor = 2.0
      self._refresh_status_text("Shunt 0.05 Ω activo (x2 — máx. ~6.4 A)")
    else:
      self.shunt_factor = 1.0
      self._refresh_status_text("Shunt 0.10 Ω activo (x1 — máx. ~3.2 A)")

  def _toggle_connection(self):
    if not self.running:
      self.running = True
      self.connect_btn.configure(
          text="Desconectar", fg_color="#6e2700", hover_color="#8a3200"
      )
      self.serial_thread = threading.Thread(
          target=self._serial_loop, daemon=True
      )
      self.serial_thread.start()
    else:
      self.running = False
      self.connect_btn.configure(
          text="Conectar", fg_color="#ff6600", hover_color="#e05500"
      )
      self._refresh_status_text("Desconectado")

  def _write_obs(self, text: str):
    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
      f.write(text + "\n")

  def _is_clp_condition(self, v: float, i: float, extra_flags: str) -> bool:
    return ("CLP" in extra_flags or "CPL" in extra_flags) or (
        i >= self.clp_current and v < (self.set_voltage * 0.85)
    )

  def _is_ovp_condition(
      self, v: float, i: float, clp_now: bool, extra_flags: str
  ) -> bool:
    if clp_now:
      return False
    if "OVP" in extra_flags:
      return True
    if self.auto_ovp_idle and v > 0.10 and i <= IDLE_OVP_MAX_CURRENT_A:
      return True
    return False

  def _serial_loop(self):
    port = self.port_menu.get()
    try:
      with serial.Serial(port, DEFAULT_BAUD, timeout=1) as ser:
        time.sleep(1.5)
        ser.reset_input_buffer()
        self.after(
            0,
            lambda: self._refresh_status_text(
                f"Leyendo {port} @ {DEFAULT_BAUD} bps"
            ),
        )

        while self.running:
          raw = ser.readline().decode("utf-8", errors="ignore").strip()
          if not raw:
            continue
          parts = [p.strip() for p in raw.split(",")]
          if len(parts) < 2:
            continue

          try:
            v_raw = float(parts[0])
            v = max(0.0, v_raw + self.voltage_offset)
            i_raw = float(parts[1]) * self.shunt_factor * self.current_scale
            i = max(0.0, i_raw + self.current_offset)
            p = v * i
          except ValueError:
            continue

          extra_flags = " ".join(parts[3:]).upper()

          if not self.hold_enabled:
            clp_now = self._is_clp_condition(v, i, extra_flags)
            ovp_now = self._is_ovp_condition(v, i, clp_now, extra_flags)

            tags = []
            if ovp_now or (self.ovp_triggered and not clp_now):
              tags.append("OVP")
            if clp_now:
              tags.append("CLP")
            suffix = f" [{'/'.join(tags)}]" if tags else ""
            obs_line = f"{v:05.2f}V | {i:05.3f}A | {p:05.1f}W{suffix}"
            self._write_obs(obs_line)
            self.after(
                0,
                lambda v=v, i=i, p=p, ef=extra_flags: self._update_labels(
                    v, i, p, ef
                ),
            )

          time.sleep(0.12)

    except SerialException as exc:
      self.running = False
      self.after(0, lambda: self._on_error(f"Error en {port}: {exc}"))

  def _redraw_graph(self):
    x = list(range(len(self.hist_v)))
    self.line_v.set_data(x, list(self.hist_v))
    self.line_i.set_data(x, list(self.hist_i))

    max_v_hist = max(self.hist_v, default=0.0)
    max_i_hist = max(self.hist_i, default=0.0)

    v_top = self._nice_ceiling(max_v_hist, step=5.0, minimum=5.0)
    i_top = self._nice_ceiling(max_i_hist, step=0.5, minimum=0.5)

    self.ax_v.set_xlim(0, max(10, HISTORY_LEN - 1))
    self.ax_v.set_ylim(0, v_top)
    self.ax_i.set_ylim(0, i_top)
    self.canvas.draw_idle()

  def _update_labels(self, v: float, i: float, p: float, extra_flags: str = ""):
    status_changed = False

    clp_detected = self._is_clp_condition(v, i, extra_flags)

    if clp_detected:
      if not self.clp_enabled:
        self.clp_enabled = True
        self._apply_clp_style()
        status_changed = True
      if self.ovp_triggered:
        self.ovp_triggered = False
        self._apply_ovp_style()
        status_changed = True
    else:
      if self.clp_enabled:
        self.clp_enabled = False
        self._apply_clp_style()
        status_changed = True

      if self._is_ovp_condition(v, i, False, extra_flags):
        if not self.ovp_triggered:
          self.ovp_triggered = True
          self._apply_ovp_style()
          status_changed = True

    self.voltage_lbl.configure(text=f"{v:05.2f}V")
    self.current_lbl.configure(
        text=f"{i:05.3f}A",
        text_color=TEXT_WARN if i >= WARN_CURRENT_A else TEXT_DARK,
    )
    self.power_lbl.configure(text=f"{p:05.1f}W")

    if v > self.peak_v:
      self.peak_v = v
    if i > self.peak_i:
      self.peak_i = i
    if p > self.peak_w:
      self.peak_w = p
    self.peak_lbl.configure(
        text=(
            f"Pico: {self.peak_v:05.2f}V | {self.peak_i:05.3f}A |"
            f" {self.peak_w:05.1f}W"
        )
    )

    if status_changed:
      self._refresh_status_text()

    self.hist_v.append(v)
    self.hist_i.append(i)
    self._tick += 1

    if self.graph_enabled and self._tick % 2 == 0:
      self._redraw_graph()

  def _on_error(self, msg: str):
    self.connect_btn.configure(
        text="Conectar", fg_color="#ff6600", hover_color="#e05500"
    )
    self.status_lbl.configure(text=msg, text_color="#ff6b6b")
    self._write_obs("SIN SEÑAL")


if __name__ == "__main__":
  app = PsuTelemetryApp()
  app.mainloop()