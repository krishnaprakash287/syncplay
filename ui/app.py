import queue
import threading
import tkinter as tk
from tkinter import ttk

from audio.devices import AudioDevice, list_output_devices
from audio.engine import MusicEngine
from config import MAX_DELAY_MS
from services.ytmusic_service import Track, YTMusicService


def _fmt_time(seconds: float) -> str:
    sec = max(0, int(seconds))
    m, s = divmod(sec, 60)
    h, m = divmod(m, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


class MusicApp(tk.Tk):
    BG = "#121212"
    PANEL = "#1e1e1e"
    INPUT = "#2a2a2a"
    FG = "#eaeaea"
    MUTED = "#a0a0a0"
    ACCENT = "#1db954"

    def __init__(self) -> None:
        super().__init__()
        self.title("Multi-Sync YouTube Music Player")
        self.geometry("1080x680")
        self.minsize(900, 560)
        self.configure(bg=self.BG)

        self._ui_queue: queue.Queue = queue.Queue()
        self._yt = YTMusicService()
        self._engine = MusicEngine(
            on_status=lambda msg: self._ui_queue.put(("status", msg)),
            on_track_change=lambda t, i: self._ui_queue.put(("track", (t, i))),
            on_device_error=lambda idx, err: self._ui_queue.put(("dev_err", (idx, err))),
            on_progress=lambda pos, dur: self._ui_queue.put(("progress", (pos, dur))),
        )

        self._search_results: list[Track] = []
        self._devices: list[AudioDevice] = []
        self._device_vars: dict[int, tk.BooleanVar] = {}
        self._delay_labels: dict[int, tk.Label] = {}
        self._is_seeking = False
        self._current_duration = 0.0
        self._show_all_apis = tk.BooleanVar(value=False)

        self._configure_styles()
        self._build_layout()
        self._load_devices(refresh_portaudio=False)

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._poll_ui_queue)

    def _configure_styles(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TNotebook", background=self.PANEL, borderwidth=0)
        style.configure(
            "TNotebook.Tab", background=self.INPUT, foreground=self.FG, padding=(12, 6)
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", self.ACCENT)],
            foreground=[("selected", "#000000")],
        )
        style.configure(
            "Horizontal.TScale", background=self.PANEL, troughcolor=self.INPUT
        )

    def _build_layout(self) -> None:
        # --- Top Search Bar ---
        top = tk.Frame(self, bg=self.PANEL, pady=10, padx=14)
        top.pack(fill=tk.X)

        self._search_entry = tk.Entry(
            top,
            bg=self.INPUT,
            fg=self.FG,
            insertbackground=self.FG,
            font=("Segoe UI", 11),
            relief=tk.FLAT,
        )
        self._search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True, ipady=6, padx=(0, 8))
        self._search_entry.bind("<Return>", lambda _e: self._on_search())

        tk.Button(
            top,
            text="Search YTMusic",
            bg=self.ACCENT,
            fg="#000000",
            font=("Segoe UI", 10, "bold"),
            relief=tk.FLAT,
            padx=16,
            pady=6,
            command=self._on_search,
        ).pack(side=tk.LEFT)

        # --- Center Split ---
        center = tk.Frame(self, bg=self.BG, padx=10, pady=10)
        center.pack(fill=tk.BOTH, expand=True)
        center.columnconfigure(0, weight=5)
        center.columnconfigure(1, weight=6)
        center.rowconfigure(0, weight=1)

        # Left: Search Results / Queue Tabs
        left = tk.Frame(center, bg=self.PANEL)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 6))

        self._tabs = ttk.Notebook(left)
        self._tabs.pack(fill=tk.BOTH, expand=True)

        res_tab = tk.Frame(self._tabs, bg=self.PANEL)
        q_tab = tk.Frame(self._tabs, bg=self.PANEL)
        self._tabs.add(res_tab, text="Search Results")
        self._tabs.add(q_tab, text="Up Next Queue")

        self._results_list = tk.Listbox(
            res_tab,
            bg=self.PANEL,
            fg=self.FG,
            selectbackground=self.ACCENT,
            selectforeground="#000000",
            font=("Segoe UI", 10),
            borderwidth=0,
            highlightthickness=0,
            activestyle="none",
        )
        res_scroll = tk.Scrollbar(res_tab, command=self._results_list.yview)
        self._results_list.configure(yscrollcommand=res_scroll.set)
        self._results_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=6, pady=6)
        res_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self._results_list.bind("<Double-Button-1>", self._on_play_search_selection)

        self._queue_list = tk.Listbox(
            q_tab,
            bg=self.PANEL,
            fg=self.FG,
            selectbackground=self.ACCENT,
            selectforeground="#000000",
            font=("Segoe UI", 10),
            borderwidth=0,
            highlightthickness=0,
            activestyle="none",
        )
        q_scroll = tk.Scrollbar(q_tab, command=self._queue_list.yview)
        self._queue_list.configure(yscrollcommand=q_scroll.set)
        self._queue_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=6, pady=6)
        q_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self._queue_list.bind("<Double-Button-1>", self._on_play_queue_selection)

        # Right: Multi-Device Audio Mixer
        right = tk.Frame(center, bg=self.PANEL)
        right.grid(row=0, column=1, sticky="nsew", padx=(6, 0))

        hdr = tk.Frame(right, bg=self.PANEL, padx=10, pady=8)
        hdr.pack(fill=tk.X)

        tk.Label(
            hdr,
            text="Output Devices (Check multiple to play together)",
            bg=self.PANEL,
            fg=self.FG,
            font=("Segoe UI", 10, "bold"),
        ).pack(side=tk.LEFT)

        tk.Button(
            hdr,
            text="Resync All",
            bg=self.INPUT,
            fg=self.FG,
            relief=tk.FLAT,
            padx=8,
            command=self._engine.resync_all,
        ).pack(side=tk.RIGHT, padx=(6, 0))

        tk.Button(
            hdr,
            text="Refresh",
            bg=self.INPUT,
            fg=self.FG,
            relief=tk.FLAT,
            padx=8,
            command=lambda: self._load_devices(refresh_portaudio=True),
        ).pack(side=tk.RIGHT)

        sub_hdr = tk.Frame(right, bg=self.PANEL, padx=10, pady=(0, 6))
        sub_hdr.pack(fill=tk.X)
        tk.Checkbutton(
            sub_hdr,
            text="Show all audio APIs (MME/DirectSound/ALSA)",
            variable=self._show_all_apis,
            command=lambda: self._load_devices(refresh_portaudio=False),
            bg=self.PANEL,
            fg=self.MUTED,
            selectcolor=self.INPUT,
            activebackground=self.PANEL,
            activeforeground=self.FG,
        ).pack(side=tk.LEFT)

        tip = tk.Label(
            right,
            text="Sync Tip: Keep slowest device (Bluetooth) at 0 ms; raise delay on wired/speaker until echo vanishes.",
            bg=self.PANEL,
            fg=self.MUTED,
            font=("Segoe UI", 8),
            anchor="w",
            padx=10,
        )
        tip.pack(fill=tk.X, pady=(0, 6))

        # Scrollable container for device rows
        canvas_wrap = tk.Frame(right, bg=self.PANEL)
        canvas_wrap.pack(fill=tk.BOTH, expand=True, padx=6, pady=(0, 6))

        self._dev_canvas = tk.Canvas(canvas_wrap, bg=self.PANEL, highlightthickness=0)
        dev_scroll = tk.Scrollbar(canvas_wrap, command=self._dev_canvas.yview)
        self._dev_frame = tk.Frame(self._dev_canvas, bg=self.PANEL)
        self._dev_window = self._dev_canvas.create_window(
            (0, 0), window=self._dev_frame, anchor="nw"
        )
        self._dev_canvas.configure(yscrollcommand=dev_scroll.set)

        self._dev_frame.bind(
            "<Configure>",
            lambda _e: self._dev_canvas.configure(scrollregion=self._dev_canvas.bbox("all")),
        )
        self._dev_canvas.bind(
            "<Configure>",
            lambda e: self._dev_canvas.itemconfigure(self._dev_window, width=e.width),
        )
        self._dev_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        dev_scroll.pack(side=tk.RIGHT, fill=tk.Y)

        # --- Bottom Player Bar ---
        bottom = tk.Frame(self, bg=self.PANEL, padx=14, pady=10)
        bottom.pack(fill=tk.X)

        self._now_playing_lbl = tk.Label(
            bottom,
            text="No track selected",
            bg=self.PANEL,
            fg=self.FG,
            font=("Segoe UI", 11, "bold"),
            anchor="w",
        )
        self._now_playing_lbl.pack(fill=tk.X)

        self._status_lbl = tk.Label(
            bottom,
            text="Ready",
            bg=self.PANEL,
            fg=self.MUTED,
            font=("Segoe UI", 9),
            anchor="w",
        )
        self._status_lbl.pack(fill=tk.X, pady=(0, 6))

        seek_row = tk.Frame(bottom, bg=self.PANEL)
        seek_row.pack(fill=tk.X, pady=(0, 8))

        self._time_pos_lbl = tk.Label(
            seek_row, text="0:00", bg=self.PANEL, fg=self.MUTED, width=6
        )
        self._time_pos_lbl.pack(side=tk.LEFT)

        self._seek_var = tk.DoubleVar(value=0.0)
        self._seek_scale = ttk.Scale(
            seek_row, from_=0.0, to=100.0, orient=tk.HORIZONTAL, variable=self._seek_var
        )
        self._seek_scale.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)
        self._seek_scale.bind("<ButtonPress-1>", lambda _e: setattr(self, "_is_seeking", True))
        self._seek_scale.bind("<ButtonRelease-1>", self._on_seek_release)

        self._time_dur_lbl = tk.Label(
            seek_row, text="0:00", bg=self.PANEL, fg=self.MUTED, width=6
        )
        self._time_dur_lbl.pack(side=tk.RIGHT)

        ctrl_row = tk.Frame(bottom, bg=self.PANEL)
        ctrl_row.pack(fill=tk.X)

        btn_cfg = dict(bg=self.INPUT, fg=self.FG, relief=tk.FLAT, padx=14, pady=6)
        tk.Button(ctrl_row, text="Prev", command=self._engine.prev_track, **btn_cfg).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        self._play_btn = tk.Button(
            ctrl_row,
            text="Play / Pause",
            bg=self.ACCENT,
            fg="#000000",
            font=("Segoe UI", 9, "bold"),
            relief=tk.FLAT,
            padx=16,
            pady=6,
            command=self._on_toggle_pause,
        )
        self._play_btn.pack(side=tk.LEFT, padx=(0, 6))
        tk.Button(ctrl_row, text="Stop", command=self._engine.stop, **btn_cfg).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        tk.Button(ctrl_row, text="Next", command=self._engine.next_track, **btn_cfg).pack(
            side=tk.LEFT
        )

        # Master Volume
        vol_wrap = tk.Frame(ctrl_row, bg=self.PANEL)
        vol_wrap.pack(side=tk.RIGHT)
        tk.Label(vol_wrap, text="Master Vol", bg=self.PANEL, fg=self.MUTED).pack(
            side=tk.LEFT, padx=(0, 6)
        )
        self._master_vol = tk.DoubleVar(value=85.0)
        ttk.Scale(
            vol_wrap,
            from_=0.0,
            to=120.0,
            length=130,
            variable=self._master_vol,
            command=lambda v: self._engine.set_master_volume(float(v) / 100.0),
        ).pack(side=tk.LEFT)

    # ---------- Device Management ----------

    def _load_devices(self, refresh_portaudio: bool) -> None:
        if refresh_portaudio:
            self._status_lbl.configure(text="Refreshing devices (playback stopped)...")
            self._engine.refresh_devices()

        for child in self._dev_frame.winfo_children():
            child.destroy()
        self._device_vars.clear()
        self._delay_labels.clear()

        self._devices = list_output_devices(prefer_best_hostapi=not self._show_all_apis.get())
        if not self._devices:
            tk.Label(
                self._dev_frame,
                text="No output audio devices detected.",
                bg=self.PANEL,
                fg=self.MUTED,
                pady=12,
            ).pack()
            return

        for dev in self._devices:
            card = tk.Frame(self._dev_frame, bg=self.INPUT, padx=8, pady=6)
            card.pack(fill=tk.X, pady=3)

            var = tk.BooleanVar(value=dev.is_default and not dev.is_handsfree)
            self._device_vars[dev.index] = var

            tags = []
            if dev.is_default:
                tags.append("Default")
            if dev.is_handsfree:
                tags.append("Low-Quality HFP")
            tags.append(dev.hostapi)
            label_text = f"{dev.name}  [{' · '.join(tags)}]"

            cb = tk.Checkbutton(
                card,
                text=label_text,
                variable=var,
                bg=self.INPUT,
                fg=self.FG,
                selectcolor=self.PANEL,
                activebackground=self.INPUT,
                activeforeground=self.FG,
                anchor="w",
                command=lambda d=dev, v=var: self._engine.set_device_enabled(d, v.get()),
            )
            cb.pack(fill=tk.X)

            if var.get():
                self._engine.set_device_enabled(dev, True)

            sliders = tk.Frame(card, bg=self.INPUT)
            sliders.pack(fill=tk.X, pady=(4, 0))

            tk.Label(sliders, text="Vol", bg=self.INPUT, fg=self.MUTED, width=4).pack(
                side=tk.LEFT
            )
            vol_scale = ttk.Scale(
                sliders,
                from_=0.0,
                to=150.0,
                length=110,
                command=lambda val, idx=dev.index: self._engine.set_device_volume(
                    idx, float(val) / 100.0
                ),
            )
            vol_scale.set(100.0)
            vol_scale.pack(side=tk.LEFT, padx=(0, 12))

            tk.Label(sliders, text="Delay", bg=self.INPUT, fg=self.MUTED).pack(side=tk.LEFT)
            delay_lbl = tk.Label(
                sliders, text="0 ms", bg=self.INPUT, fg=self.ACCENT, width=6, anchor="e"
            )
            delay_lbl.pack(side=tk.RIGHT)
            self._delay_labels[dev.index] = delay_lbl

            delay_scale = ttk.Scale(
                sliders,
                from_=0.0,
                to=float(MAX_DELAY_MS),
                command=lambda val, idx=dev.index: self._on_delay_change(idx, float(val)),
            )
            delay_scale.set(0.0)
            delay_scale.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=6)

        if refresh_portaudio:
            self._status_lbl.configure(text=f"Found {len(self._devices)} output device(s)")

    def _on_delay_change(self, device_index: int, ms: float) -> None:
        self._engine.set_device_delay_ms(device_index, ms)
        lbl = self._delay_labels.get(device_index)
        if lbl:
            lbl.configure(text=f"{int(round(ms))} ms")

    # ---------- Search & Playback Actions ----------

    def _on_search(self) -> None:
        query = self._search_entry.get().strip()
        if not query:
            return
        self._status_lbl.configure(text=f"Searching '{query}'...")

        def worker() -> None:
            try:
                tracks = self._yt.search_songs(query)
                self._ui_queue.put(("search_done", tracks))
            except Exception as exc:  # noqa: BLE001
                self._ui_queue.put(("status", f"Search failed: {exc}"))

        threading.Thread(target=worker, daemon=True).start()

    def _on_play_search_selection(self, _event=None) -> None:
        sel = self._results_list.curselection()
        if not sel:
            return
        idx = sel[0]
        if not (0 <= idx < len(self._search_results)):
            return
        chosen = self._search_results[idx]
        self._engine.set_queue_and_play([chosen], start_index=0)
        self._tabs.select(1)

        # Fetch up-next radio recommendations in background
        def fetch_radio() -> None:
            try:
                related = self._yt.get_radio_queue(chosen.video_id)
                self._ui_queue.put(("radio_done", related))
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=fetch_radio, daemon=True).start()

    def _on_play_queue_selection(self, _event=None) -> None:
        sel = self._queue_list.curselection()
        if not sel:
            return
        idx = sel[0]
        queue_tracks, _ = self._engine.get_queue()
        if 0 <= idx < len(queue_tracks):
            self._engine.set_queue_and_play(queue_tracks, start_index=idx)

    def _on_toggle_pause(self) -> None:
        playing = self._engine.toggle_pause()
        self._play_btn.configure(text="Pause" if playing else "Play")

    def _on_seek_release(self, _event=None) -> None:
        target = self._seek_var.get()
        self._is_seeking = False
        self._engine.seek(target)

    # ---------- Thread-Safe UI Event Pump ----------

    def _refresh_queue_listbox(self) -> None:
        queue_tracks, current_idx = self._engine.get_queue()
        self._queue_list.delete(0, tk.END)
        for i, t in enumerate(queue_tracks):
            prefix = "▶ " if i == current_idx else "   "
            self._queue_list.insert(tk.END, f"{prefix}{t.title} — {t.artists}  ({t.duration})")

    def _poll_ui_queue(self) -> None:
        try:
            while True:
                kind, payload = self._ui_queue.get_nowait()
                if kind == "status":
                    self._status_lbl.configure(text=str(payload))
                elif kind == "search_done":
                    self._search_results = payload
                    self._results_list.delete(0, tk.END)
                    for t in payload:
                        self._results_list.insert(
                            tk.END, f"{t.title} — {t.artists}  ({t.duration})"
                        )
                    self._tabs.select(0)
                    self._status_lbl.configure(text=f"Found {len(payload)} song(s)")
                elif kind == "radio_done":
                    self._engine.append_to_queue(payload)
                    self._refresh_queue_listbox()
                elif kind == "track":
                    track, _idx = payload
                    if track:
                        self._now_playing_lbl.configure(text=f"{track.title} — {track.artists}")
                        self._play_btn.configure(text="Pause")
                        self._current_duration = float(track.duration_seconds or 0)
                        self._seek_scale.configure(to=max(1.0, self._current_duration))
                        self._time_dur_lbl.configure(text=_fmt_time(self._current_duration))
                    self._refresh_queue_listbox()
                elif kind == "progress":
                    pos, dur = payload
                    if dur > 0 and dur != self._current_duration:
                        self._current_duration = dur
                        self._seek_scale.configure(to=dur)
                        self._time_dur_lbl.configure(text=_fmt_time(dur))
                    if not self._is_seeking:
                        self._seek_var.set(pos)
                        self._time_pos_lbl.configure(text=_fmt_time(pos))
                elif kind == "dev_err":
                    dev_idx, err_msg = payload
                    var = self._device_vars.get(dev_idx)
                    if var:
                        var.set(False)
                    self._status_lbl.configure(text=f"Output #{dev_idx} disconnected: {err_msg}")
        except queue.Empty:
            pass
        self.after(100, self._poll_ui_queue)

    def _on_close(self) -> None:
        self._engine.stop()
        self.destroy()