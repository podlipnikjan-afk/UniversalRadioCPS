"""Domače namizno okno za CHIRP, datoteke in skladišče."""
import argparse
import copy
import csv
import logging
import logging.handlers
import os
import platform
import queue
import re
import sys
import tempfile
import threading
import tkinter as tk
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import (APP_NAME, VERSION, abbree, abbree_ui, baofeng_firmware, catalog, chirp_bridge as radio, dm1701_firmware, dm1701_migration, dm32_ui, dmr, dmr_ui, dmr_usb,
               kabel, kanali_pdf, library, paths, posodobitev, programs, razlike, theme, uvk5_firmware, vse, warehouse)
from .channel_table import ChannelTable
from .gonilniki import dm32uv
from .jobs import JobManager

RADIO_WORDS = ("postaj", "zapis", "firmwar", "opengd77 v", "branje abbree", "branje kopije dm")
RADIO_WARNING = "Ne izklapljaj postaje in ne izvleci kabla, dokler se to ne konča."

UPLOAD_STEPS = ("Izklopi postajo.", "Kabel vtakni v postajo do konca (vtičnica za slušalko).",
                "Prižgi postajo in izberi kanal, na katerem nihče ne govori.")

RADIO_FILES = [("Nastavitve postaj", "*.img *.csv *.rdt *.data *.dat *.g77 *.yaml *.dm1701 *.dm32 *.abbree abbree_*.json"),
               ("Vse datoteke", "*.*")]


def controls(parent, *buttons):
    row = ttk.Frame(parent)
    row.pack(fill="x", pady=(0, 12))
    for label, fn in buttons:
        ttk.Button(row, text=label, command=fn).pack(side="left", padx=(0, 7))
    return row


def table(parent, columns):
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True)
    grid = ttk.Treeview(frame, columns=[key for key, *_ in columns], show="headings", selectmode="browse")
    for key, label, width in columns:
        grid.heading(key, text=label)
        grid.column(key, width=width, minwidth=min(65, width), stretch=(width >= 180))
    scroll = ttk.Scrollbar(frame, orient="vertical", command=grid.yview)
    grid.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right", fill="y")
    grid.pack(side="left", fill="both", expand=True)
    return grid


def matches(query, *values):
    combined = " ".join(str(value).casefold() for value in values)
    return all(word in combined for word in query.casefold().split())


def mhz(hz):
    return f"{hz / 1_000_000:.6f}".rstrip("0").rstrip(".")


def hz(text):
    try:
        value = Decimal(text.strip().replace(",", ".")) * 1_000_000
    except InvalidOperation as error:
        raise ValueError("Vnesi frekvenco v MHz, na primer 145,500.") from error
    if not value.is_finite() or not 0 <= value <= 100_000_000_000 or value != value.to_integral_value():
        raise ValueError("Vnesi frekvenco v MHz z največ šestimi decimalkami.")
    return int(value)


def tx_hz(mem):
    offset = mem["offset"]
    return {"off": None, "split": offset, "+": mem["freq"] + offset,
            "-": mem["freq"] - offset}.get(mem["duplex"], mem["freq"])


def tx_frequency(mem):
    tx = tx_hz(mem)
    return "Izklopljena" if tx is None else mhz(tx)


def tone_text(mem):
    """Berljiv opis tonov: »TX 88.5 / RX D023N« namesto golega »Cross«."""
    pol = mem.get("dtcs_polarity") or "NN"

    def part(kind, side):
        if kind == "Tone":
            return f'{mem["rtone"] if side == "tx" else mem["ctone"]:.1f}'
        if kind == "DTCS":
            code = mem["dtcs"] if side == "tx" else mem.get("rx_dtcs", mem["dtcs"])
            return f'D{code:03d}{pol[0 if side == "tx" else 1]}'
        return ""

    mode = mem.get("tmode") or ""
    if mode == "Tone":
        return f'TX {mem["rtone"]:.1f}'
    if mode == "TSQL":
        return f'{mem["ctone"]:.1f}'
    if mode == "DTCS":
        return f'D{mem["dtcs"]:03d}{pol[0]}'
    if mode == "Cross":
        tx_kind, _, rx_kind = (mem.get("cross_mode") or "->").partition("->")
        tx, rx = part(tx_kind, "tx"), part(rx_kind, "rx")
        return " / ".join(text for text in (tx and "TX " + tx, rx and "RX " + rx) if text)
    return mode


CHANNEL_COLUMNS = (("number", "Št.", 55), ("name", "Ime", 186), ("freq", "Sprejem (MHz)", 147),
                   ("tx", "Oddaja (MHz)", 137), ("shift", "Zamik (MHz)", 122),
                   ("tone", "Ton (CTCSS/DCS)", 184), ("mode", "Način", 82))


def channel_values(mem):
    rx = mem["freq"]
    tx = tx_hz(mem)
    shift = "" if tx is None else mhz(tx - rx)
    return mem["number"], mem["name"], mhz(rx), tx_frequency(mem), shift, tone_text(mem), mem["mode"]


def analog_comparison(memories):
    fields = ("name", "mode", "power", "skip", "tuning_step", "comment")
    return {mem["number"]: {key: mem[key] for key in fields} |
            {"rx": mem["freq"] / 1e6, "tx": None if tx_hz(mem) is None else tx_hz(mem) / 1e6,
             "tmode": tone_text(mem), "bandwidth": {"FM": "Wide", "NFM": "Narrow"}.get(mem["mode"])}
            for mem in memories if not mem["empty"] and not mem.get("broken")}


def dmr_comparison(codeplug):
    channels = {}
    for number, channel in enumerate(codeplug.channels(), 1):
        kind, name, rx, tx, slot, color = dmr.channel_summary(channel)
        body = channel[1]
        channels[number] = {"name": name, "mode": kind, "rx": rx, "tx": tx, "timeSlot": slot, "colorCode": color,
                            "rx_tone": dmr.tone_text(body.get("rxTone")), "tx_tone": dmr.tone_text(body.get("txTone")),
                            "bandwidth": body.get("bandwidth"), "rxOnly": body.get("rxOnly")}
    return channels


def abbree_comparison(profile):
    return {(channel["id"], channel["zone"]): {
        key: channel[key] for key in ("name", "kind", "rx", "tx", "rx_tone", "tx_tone")}
        for channel in profile["channels"]}


def dm32_comparison(blocks):
    return {number: {key: channel[key] for key in
                     ("name", "rx", "tx", "power", "color_code", "slot", "rx_tone", "tx_tone")}
            for number, channel in enumerate(dm32uv.channels(blocks), 1)}


def tone_fields(text, features):
    """Pretvori prikazane tone, npr. 88,5, TX 88,5 ali TX 88,5 / RX D023N."""
    tones = {"TX": ("", None, None), "RX": ("", None, None)}
    for part in filter(None, (part.strip() for part in text.upper().split("/"))):
        prefix, _, value = part.partition(" ")
        sides = (prefix,) if prefix in tones else tuple(tones)
        code = value.strip() if prefix in tones else part
        digital = re.fullmatch(r"D([0-7]{3})([NIR])", code)
        try:
            if digital:
                number = int(digital[1])
                if number not in features["dtcs_codes"]:
                    raise ValueError
                tone = ("DTCS", number, "N" if digital[2] == "N" else "R")
            else:
                number = float(code.replace(",", "."))
                if number not in features["tones"]:
                    raise ValueError
                tone = ("Tone", number, None)
        except ValueError as error:
            raise ValueError("Ton ni veljaven. Vnesi na primer 88,5, TX 88,5 ali D023N.") from error
        for side in sides:
            tones[side] = tone
    memory = radio.chirp_common.Memory()
    radio.chirp_common.split_tone_decode(memory, tones["TX"], tones["RX"])
    return {key: getattr(memory, key) for key in
            ("tmode", "rtone", "ctone", "dtcs", "rx_dtcs", "dtcs_polarity", "cross_mode")}


def usb_radio_rows(models, devices):
    """Vrstice priljubljenih DMR postaj, katerih USB je priklopljen (VID:PID, brez komunikacije s postajo)."""
    keys = set(dmr.likely_radios(devices))
    abbree = ("%s:%s" % kabel.ABBREE_USB).lower() in devices
    return [row for row in models if row["mine"] and (
        (row["kind"] == "dmr" and row.get("dmr") in keys) or (row["kind"] == "abbree" and abbree))]


def options_window(parent, title, size):
    window = tk.Toplevel(parent)
    window.title(title)
    width, height = theme.place_window(window, parent, size, 1.22)
    window.minsize(width, height)
    window.configure(background=theme.PAGE)
    window.transient(parent)
    theme.dark_title_bar(window)
    window.grab_set()
    window.bind("<Escape>", lambda _event: window.destroy())
    return window


class Desktop:
    def __init__(self, root, initial_path=None, updates=False, startup_ready=None):
        self.root = root
        self._startup_ready = startup_ready
        self._toast = None
        self._toast_timer = None
        self.update_ready = None  # nameščena novejša različica: {"verzija", "exe"}
        self.restart_into = None
        self.closed = False
        self._update_results = queue.SimpleQueue()
        self._update_message = tk.StringVar()
        self._port_results = queue.SimpleQueue()
        self._checking_ports = False
        self.jobs = JobManager()
        self.sid = None
        self.dmr_plug = None
        self.dmr_radio = None
        self.dmr_write_blocked = False
        self.session = None
        self.models = []
        self._last_reads = {}
        self._read_summary = queue.SimpleQueue()
        self._reading_summary = False
        self.dfu_present = False
        self.driverless = []  # USB naprave, ki potrebujejo gonilnik
        self.usb_radios = []  # vrstice modelov DMR postaj, prepoznanih po USB VID:PID
        self._driver_check = 0
        self._checking_drivers = False
        self._driver_results = queue.SimpleQueue()
        self.ports = None  # None = še ni bilo pregleda (kabel, priklopljen ob zagonu, ni »nov«)
        self.entries = warehouse.entries()
        self.job = None
        self.busy = None
        self._busy_after = None
        self.page = None
        self.status = tk.StringVar(value="Pripravljeno")
        self.cable = tk.StringVar(value="Preverjam kabel …")
        self.open_file_after_start = initial_path
        root.title(f"{APP_NAME} {VERSION}")
        icon = Path(__file__).with_name("radio.ico")
        if icon.is_file():
            root.iconbitmap(str(icon))
        root.geometry("1280x820")
        root.minsize(1080, 680)
        if startup_ready is None and root.winfo_screenwidth() <= 1680:
            root.state("zoomed")  # manjši zaslon: celo okno, da je vse vidno brez drsenja
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.build_ui()
        for sequence, action in (("<Control-o>", self.open_dialog), ("<Control-s>", self.save)):
            self.root.bind(sequence, lambda _e, call=action: self.invoke(call))
        if startup_ready is None:
            self.show("home")
        self.run("Nalaganje podprtih postaj", lambda _job: radio.list_models(), self.models_loaded,
                 failed=self.startup_failed)
        self.root.after(500, self.poll_ports)
        if updates:
            self.root.after(500, lambda: threading.Thread(target=self._update_check, daemon=True).start())

    def build_ui(self):
        """Zgradi okno v izbrani temi (ob preklopu teme znova, stanje ostane)."""
        self.hide_toast()
        config = paths.load_config()
        large = config.get("vecja_pisava", False)
        theme.apply(self.root, theme.resolve_mode(config.get("tema", "sistem")), large=large)
        for child in self.root.winfo_children():
            child.destroy()
        self.busy = None

        nav = tk.Frame(self.root, background=theme.WINDOW, width=262)
        nav.pack(side="left", fill="y", padx=(8, 0))
        nav.pack_propagate(False)
        brand = tk.Frame(nav, background=theme.WINDOW)
        brand.pack(fill="x", pady=(22, 18), padx=12)
        self.logo = theme.logo(40, master=self.root)
        if self.logo:
            tk.Label(brand, image=self.logo, background=theme.WINDOW).pack(side="left")
        else:
            theme.icon_label(brand, "radio", background=theme.WINDOW).pack(side="left")
        tk.Label(brand, text="Universal Radio CPS", font=theme.FONTS["brand"], background=theme.WINDOW,
                 foreground=theme.TEXT).pack(side="left", padx=(10, 0))
        self.links = {}
        for key, icon, label in (("home", "home", "Domov"), ("connect", "list", "Vse postaje"),
                                 ("channels", "edit", "Kanali"), ("files", "folder", "Moje datoteke"),
                                 ("packages", "box", "Skladišče"), ("dmr", "chip", "Firmware in DMR")):
            item = theme.NavItem(nav, icon, label, lambda page=key: self.show(page))
            item.pack(fill="x", padx=4, pady=1)
            self.links[key] = item
        self.diagnostics_button = ttk.Button(nav, text="Diagnostični dnevnik",
                                             command=lambda: self.invoke(self.open_diagnostics))
        self.diagnostics_button.pack(side="bottom", fill="x", padx=8, pady=(0, 6))
        self.update_box = tk.Frame(nav, background=theme.ACCENT_SOFT, padx=12, pady=10)
        tk.Label(self.update_box, textvariable=self._update_message, background=theme.ACCENT_SOFT,
                 foreground=theme.TEXT, font=theme.FONTS["body_bold"], wraplength=210,
                 justify="left").pack(anchor="w")
        ttk.Button(self.update_box, text="Znova zaženi", style="Accent.TButton",
                   command=lambda: self.invoke(self.restart_new_version)).pack(anchor="w", pady=(8, 0))
        if self.update_ready:
            self._show_update_notice()
        tk.Label(nav, text=f"Različica {VERSION}", font=theme.FONTS["small"], background=theme.WINDOW,
                 foreground=theme.MUTED).pack(side="bottom", anchor="w", padx=18, pady=(0, 6))
        theme.NavItem(nav, "settings", "Običajna pisava" if large else "Večja pisava",
                      lambda: self.invoke(self.toggle_font)).pack(side="bottom", fill="x", padx=4, pady=(0, 4))
        dark = theme.MODE == "dark"
        theme.NavItem(nav, "sun" if dark else "moon", "Svetla tema" if dark else "Temna tema",
                      lambda: self.invoke(self.toggle_theme)).pack(side="bottom", fill="x", padx=4, pady=(0, 4))
        cable_row = tk.Frame(nav, background=theme.WINDOW)
        cable_row.pack(side="bottom", fill="x", padx=14, pady=(0, 10))
        self.cable_icon = tk.Label(cable_row, text=theme.ICONS["plug"], font=theme.FONTS["icon"],
                                   background=theme.WINDOW, foreground=theme.MUTED)
        self.cable_icon.pack(side="left", anchor="n")
        tk.Label(cable_row, textvariable=self.cable, wraplength=196, justify="left", background=theme.WINDOW,
                 foreground=theme.MUTED, font=theme.FONTS["small"]).pack(side="left", padx=(8, 0))
        content = tk.Frame(self.root, background=theme.BORDER)
        content.pack(side="left", fill="both", expand=True, pady=(8, 0))
        right = ttk.Frame(content, padding=(36, 26, 36, 12), style="Page.TFrame")
        self.right = right
        right.pack(fill="both", expand=True, padx=(1, 0), pady=(1, 0))
        footer = ttk.Frame(right, style="Page.TFrame")
        footer.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Label(footer, textvariable=self.status, style="PageMuted.TLabel", wraplength=900).pack(side="left")
        self.area = ttk.Frame(right, style="Page.TFrame")
        self.area.pack(fill="both", expand=True)

    def toggle_theme(self):
        paths.update_config(tema="light" if theme.MODE == "dark" else "dark")
        self.rebuild_ui()

    def toggle_font(self):
        paths.update_config(vecja_pisava=not paths.load_config().get("vecja_pisava", False))
        self.rebuild_ui()

    def rebuild_ui(self):
        page = self.page or "home"
        self.build_ui()
        self.page = None
        self.show(page, True)

    def invoke(self, action):
        if self.job:
            logging.getLogger(__name__).debug("UI action blocked by active job=%s", self.job.id)
            self.root.bell()
            return
        logging.getLogger(__name__).debug("UI action=%s", getattr(action, "__qualname__", type(action).__name__))
        try:
            action()
        except Exception as error:
            logging.exception("Dejanje ni uspelo")
            messagebox.showerror(APP_NAME, str(error), parent=self.root)

    def run(self, title, operation, done, warning=None, failed=None, ring=False, *, cancel_read=False):
        if self.job:
            return
        self.status.set(title + " …")
        self.job = self.jobs.start("desktop-read" if cancel_read else "desktop", title, operation)
        if warning is None:
            warning = RADIO_WARNING if any(word in title.casefold() for word in RADIO_WORDS) else ""
        # kratka opravila (pod 0,25 s) ne utripnejo z nalagalnikom
        self._busy_after = self.root.after(250, self._show_busy, self.job, title, warning)
        self.root.after(100, self.poll_job, done, failed, ring)

    def _show_busy(self, job, title, warning):
        self._busy_after = None
        if self.job is job and self.busy is None:
            self.busy = theme.BusyOverlay(self.right, title, warning)
            self.busy.update_state(job.message, job.progress)
            if job.cancellable:
                def cancel():
                    if self.job is job and job.cancel():
                        button.configure(state="disabled", text="Prekinjam …")
                button = ttk.Button(self.busy.message.master, text="Prekliči branje", command=cancel)
                button.pack(pady=(16, 0))

    def _hide_busy(self):
        if self._busy_after:
            self.root.after_cancel(self._busy_after)
            self._busy_after = None
        if self.busy is not None:
            self.busy.destroy()
            self.busy = None

    def poll_job(self, done, failed=None, ring=False):
        job = self.job
        if job.state == "running":
            self.status.set(f"{job.title} · {job.message}")
            if self.busy is not None:
                self.busy.update_state(job.message, job.progress)
            self.root.after(100, self.poll_job, done, failed, ring)
            return
        self.job = None
        self.jobs.forget(job.id)
        self._hide_busy()
        if ring:
            self.root.bell()
        if job.state == "cancelled":
            self.status.set(job.message)
            return
        if job.state != "done":
            self.status.set("Opravilo ni bilo zaključeno")
            if failed is None:
                messagebox.showerror(job.title, job.error, parent=self.root)
            else:
                self.invoke(lambda: failed(job.error))
        else:
            self.status.set("Končano")
            self.invoke(lambda: done(job.result))

    def show(self, page, force=False):
        if (self.job and not force) or (self.page == page and not force):
            return
        if page == "home" and self.page != page:
            self.refresh_last_reads()
        logging.getLogger(__name__).debug("UI page=%s force=%s", page, force)
        self.page = page
        for key, item in self.links.items():
            item.select(key == page)
        for child in self.area.winfo_children():
            child.destroy()
        getattr(self, page)()

    def success(self, title, text, status=None):
        """Veliko zeleno sporočilo o uspehu (namesto drobne vrstice spodaj)."""
        self.status.set(status or title)
        window = options_window(self.root, title, "520x300")
        box = tk.Frame(window, background=theme.SURFACE, padx=30, pady=26)
        box.pack(fill="both", expand=True)
        circle = tk.Canvas(box, width=72, height=72, background=theme.SURFACE, highlightthickness=0)
        circle.create_oval(2, 2, 70, 70, fill=theme.SUCCESS, outline="")
        circle.create_text(36, 37, text=theme.ICONS["check"], fill="white", font=theme.FONTS["icon_big"])
        circle.pack()
        tk.Label(box, text=title, font=theme.FONTS["hero"], background=theme.SURFACE).pack(pady=(12, 6))
        tk.Label(box, text=text, font=theme.FONTS["body"], background=theme.SURFACE, foreground=theme.MUTED,
                 wraplength=540, justify="center").pack()
        ok = ttk.Button(box, text="V redu", style="Accent.TButton", command=window.destroy)
        ok.pack(pady=(18, 0))
        ok.focus_set()
        window.bind("<Return>", lambda _e: window.destroy())
        return window

    def hide_toast(self):
        if self._toast_timer is not None:
            self.root.after_cancel(self._toast_timer)
            self._toast_timer = None
        if self._toast is not None:
            self._toast.destroy()
            self._toast = None

    def notify(self, title, detail="", *, accent=theme.SUCCESS, action=None):
        self.hide_toast()
        self.status.set(f"{title} · {detail}" if detail else title)
        notice = self._toast = tk.Frame(self.right, background=theme.SURFACE, padx=14, pady=10,
                                        highlightthickness=1, highlightbackground=theme.BORDER)
        notice.place(relx=1, rely=1, x=-10, y=-38, anchor="se")
        row = tk.Frame(notice, background=theme.SURFACE)
        row.pack(fill="x")
        tk.Label(row, text=title, font=theme.FONTS["body_bold"], background=theme.SURFACE,
                 foreground=accent).pack(side="left", anchor="w")
        ttk.Button(row, text="Zapri", command=self.hide_toast).pack(side="right", padx=(12, 0))
        if detail:
            tk.Label(notice, text=detail, wraplength=410, justify="left", background=theme.SURFACE,
                     foreground=theme.TEXT, font=theme.FONTS["small"]).pack(anchor="w", pady=(4, 0))
        if action:
            label, call = action
            ttk.Button(notice, text=label, command=lambda: self.invoke(call)).pack(anchor="w", pady=(5, 0))
        self._toast_timer = self.root.after(8500, self.hide_toast)

    def empty_page(self, title, text, buttons):
        """Prijazna prazna stran: kaj manjka in gumba, kako naprej."""
        outer, box = theme.card(self.area, padding=36)
        outer.pack(pady=(40, 0))
        theme.icon_label(box, "info", big=True).pack()
        tk.Label(box, text=title, font=theme.FONTS["hero"], background=theme.SURFACE).pack(pady=(12, 6))
        tk.Label(box, text=text, font=theme.FONTS["body"], foreground=theme.MUTED, background=theme.SURFACE,
                 wraplength=520).pack(pady=(0, 18))
        row = tk.Frame(box, background=theme.SURFACE)
        row.pack()
        for index, (label, call) in enumerate(buttons):
            ttk.Button(row, text=label, style="Accent.TButton" if index == 0 else "TButton",
                       command=call).pack(side="left", padx=6)

    def heading(self, title, description):
        ttk.Label(self.area, text=title, style="Heading.TLabel").pack(anchor="w")
        subtitle = ttk.Label(self.area, text=description, style="Muted.TLabel", wraplength=830, justify="left")
        subtitle.pack(anchor="w", pady=(3, 18))
        return subtitle

    def find(self, parent, placeholder, on_change):
        row = ttk.Frame(parent)
        row.pack(fill="x", pady=(0, 10))
        ttk.Label(row, text=placeholder).pack(side="left", padx=(0, 8))
        var = tk.StringVar()
        ttk.Entry(row, textvariable=var).pack(side="left", fill="x", expand=True)
        var.trace_add("write", lambda *_args: on_change(var.get()))
        return var

    def models_loaded(self, models):
        self.models = catalog.model_rows(models, paths.load_config().get("last_model"))
        self.refresh_last_reads()
        self.show(self.page or "home", True)
        self.status.set(f"{len(models)} gonilnikov CHIRP")
        self.finish_startup()
        if self.open_file_after_start:
            self.open_radio(self.open_file_after_start)

    def finish_startup(self):
        if self._startup_ready is not None:
            ready, self._startup_ready = self._startup_ready, None
            ready()

    def startup_failed(self, error):
        self.show(self.page or "home")
        self.finish_startup()
        messagebox.showerror("Nalaganje postaj", error, parent=self.root)

    def _mirror_backups(self):
        try:
            paths.mirror_backups()
        except OSError:
            logging.debug("Knjižnica kopij trenutno ni dosegljiva.", exc_info=True)

    def _update_check(self):
        try:
            result = posodobitev.check()
        except Exception as error:  # noqa: BLE001 – posodobitev ni nujna za delo
            logging.exception("Posodobitev ni uspela")
            result = {"stanje": "napaka", "napaka": str(error)}
        self._update_results.put(result)
        self._mirror_backups()

    def _update_checked(self, result):
        logging.info("Posodobitev: %s", result)
        if result.get("stanje") == "posodobljeno":
            self.update_ready = result
            self._show_update_notice()
        elif result.get("stanje") == "namesceno":
            self.status.set("Universal Radio CPS je nameščen na ta računalnik. Bližnjica je na namizju.")
        elif result.get("stanje") in ("napaka", "ni-vira"):
            if not self.job:
                self.status.set("Posodobitev trenutno ni dosegljiva. Poskusim znova čez eno minuto.")
        if result.get("stanje") == "posodobljeno":
            self.root.after(60000, self._schedule_backup_mirror)
        else:
            self.root.after(60000, lambda: threading.Thread(target=self._update_check, daemon=True).start())

    def _schedule_backup_mirror(self):
        threading.Thread(target=self._mirror_backups, daemon=True).start()
        self.root.after(60000, self._schedule_backup_mirror)

    def _show_update_notice(self):
        self._update_message.set(f"Nova različica {self.update_ready['verzija']} je pripravljena.")
        if not self.update_box.winfo_manager():
            self.update_box.pack(side="bottom", fill="x", padx=8, pady=(0, 10), after=self.diagnostics_button)

    def restart_new_version(self):
        self.restart_into = self.update_ready["exe"]
        self.close()
        if not self.closed:  # zapiranje preklicano (npr. neshranjene spremembe)
            self.restart_into = None

    def poll_ports(self):
        if not self._read_summary.empty():
            last_reads = self._read_summary.get_nowait()
            self._reading_summary = False
            if last_reads != self._last_reads:
                self._last_reads = last_reads
                if self.page == "home":
                    self.update_home_read_labels()
        if not self._update_results.empty():
            self._update_checked(self._update_results.get_nowait())
        if not self._driver_results.empty():
            self._drivers_checked(self._driver_results.get_nowait())
        if not self._checking_ports:
            self._checking_ports = True
            threading.Thread(target=self._check_serial_ports, daemon=True).start()
            self.root.after(50, self._collect_serial_ports)
        self._driver_check += 1
        if self._driver_check % 5 == 1 and not self.job:
            self.scan_drivers()
        self.root.after(1600, self.poll_ports)

    def _check_serial_ports(self):
        ports = None
        try:
            ports = radio.list_ports()
        except Exception:
            logging.exception("Pregled serijskih vrat ni uspel")
        finally:
            self._port_results.put(ports)

    def _collect_serial_ports(self):
        try:
            ports = self._port_results.get_nowait()
        except queue.Empty:
            self.root.after(50, self._collect_serial_ports)
            return
        self._checking_ports = False
        if ports is None:
            return
        likely = [port["device"] for port in ports if port["likely"]]
        had_cable = self.ports is None or any(port["likely"] for port in self.ports)
        if ports != self.ports:
            logging.getLogger(__name__).debug("Serial ports changed: %s", [(p["device"], p["likely"]) for p in ports])
            self.ports = ports
            if self.page == "connect":
                self.update_port_box()
            elif self.page == "home":
                self.update_home_connection()
        if self.driverless:
            status = "USB · potreben gonilnik"
        elif likely:
            status = "USB kabel · " + ", ".join(likely)
            if self.usb_radios:
                status += " · DMR USB"
        else:
            status = "DMR USB · zaznan" if self.usb_radios else "Čakam na USB kabel"
        if status != self.cable.get():
            self.cable.set(status)
        if likely and not had_cable:
            self.cable_plugged(likely)

    def scan_drivers(self):
        if not self._checking_drivers:
            self._checking_drivers = True
            threading.Thread(target=self._check_drivers, daemon=True).start()

    def _check_drivers(self):
        try:
            result = kabel.usb_inventory()
        except Exception:  # noqa: BLE001
            logging.exception("Pregled gonilnikov kabla")
            result = None
        self._driver_results.put(result)

    def _drivers_checked(self, result):
        self._checking_drivers = False
        if result is None:
            return
        found, devices = result if isinstance(result, tuple) else (result, set())
        usb = usb_radio_rows(self.models, devices)
        dfu_present = ":".join(kabel.DM1701_DFU).lower() in devices
        changed = found != self.driverless or usb != self.usb_radios or dfu_present != self.dfu_present
        self.dfu_present = dfu_present
        if changed:
            logging.info("USB models=%s driverless_count=%d", [row.get("dmr") for row in usb], len(found))
        self.driverless = found
        self.usb_radios = usb
        if changed and self.page == "home":
            self.update_home_connection()
        elif changed and self.page == "connect":
            self.update_usb_status()
        if changed and usb and not self.job:
            name = usb[0]["label"] if len(usb) == 1 else "kandidati DMR"
            self.notify("USB postaja zaznana", name, accent=theme.ACCENT_TEXT)

    def read_dm1701_usb(self):
        if self.can_leave():
            self._read_dm1701()

    def _read_dm1701(self, interfaces=None):
        def read(job):
            devices = dmr.usb_devices()  # Never trust a stale cached USB interface list.
            logging.info("DM1701 read interfaces=%s requested=%s", sorted(devices & dmr.DM1701_USB.keys()), sorted(interfaces or []))
            if devices & dmr.DM1701_USB.keys() == {"1fc9:0094"}:
                path = dm1701_migration.read_channels(progress=job.set_progress)
                return path, "openuv380", None
            if devices & dmr.DM1701_USB.keys() == {"0483:df11"}:
                path, report = dmr_usb.backup_with_active_driver(job)
                # The native backup is not assumed to be a YAML codeplug.
                # Decode only the saved file; do not reopen the USB device.
                try:
                    decoded = dmr.decode_file(path, "dm1701")
                    dmr.Codeplug(decoded).channels()
                    dmr.verify(decoded, "dm1701")
                except (dmr.DMRError, dmr.YAMLError, OSError, ValueError):
                    logging.exception("Pretvorba kopije DM-1701 v YAML ni uspela")
                    return path, "native-dm1701", report
                return decoded, "dm1701", None
            key, port = dmr.identify_dm1701(devices)
            warnings = []
            path = dmr.read_radio(key, port, progress=lambda value: job.set_progress(value, "Berem DM-1701 …"),
                                  cleanup_warning=warnings.append if key == "dm1701" else None)
            return path, key, warnings[0] if warnings else None

        def complete(result):
            path, key, report = result
            if key == "native-dm1701":
                self.status.set(f"USB kopija je shranjena: {path}. Urejanje te oblike ni potrjeno.")
                self.display_dmr_report(report, str(path))
            else:
                self.open_dmr(path, key, f"Kopija: {path}", report)

        self.run("Prepoznavam in berem DM-1701", read, complete, ring=True)

    def install_cable_driver(self, cable):
        if "pid" in cable:
            self.with_winusb((cable["vid"], cable["pid"]), self.winusb_installed)
            return
        if not messagebox.askokcancel(
                "Gonilnik za kabel", f"Kabel {cable['chip']} je priklopljen, a nima gonilnika.\n\n"
                "Gonilnik je v skladišču (preverjen, z Microsoftovim podpisom). Windows bo vprašal za "
                "dovoljenje: klikni Da. Nato kabel izklopi in znova priklopi.", parent=self.root):
            return
        self.run("Nameščanje gonilnika za kabel", lambda _job: kabel.install(cable["vid"]),
                 lambda _inf: (self.status.set("Gonilnik nameščen. Kabel izklopi in znova priklopi."),
                               setattr(self, "driverless", []), self.show("home", True)))

    def winusb_installed(self):
        self.status.set("Windows je potrdil gonilnik WinUSB.")
        # Discard stale driver scan results; immediately refresh the view.
        self.driverless = [item for item in self.driverless if "pid" not in item]
        if self.page == "home":
            self.show("home", True)
        self.scan_drivers()

    def install_winusb(self, device, done):
        replacing = ("Proizvajalčev DfuSe ali CPS lahko za delo prek DFU potrebuje prejšnji gonilnik.\n\n"
                     if device["service"].casefold() == "sttub30" else "")
        if messagebox.askyesno("Namesti WinUSB", f"Je priklopljena samo postaja {device['chip']}?\n\n"
                               f"{replacing}Namestim WinUSB iz overjenega skladišča. Windows bo zahteval "
                               "skrbniško dovoljenje.", default="no", parent=self.root):
            self.run("Namestitev WinUSB", lambda _job: kabel.install_winusb(device["vid"], device["pid"], device["id"]),
                     lambda _result: done())

    def with_winusb(self, usb, action):
        if usb == kabel.DM1701_DFU:
            self.run("Preverjam povezavo DM-1701", lambda _job: kabel.dm1701_preflight(),
                     lambda _device: action())
            return

        def checked(device):
            if device is None:
                action()
            else:
                self.install_winusb(device, action)

        self.run("Preverjam gonilnik WinUSB", lambda _job: kabel.missing_winusb(*usb), checked)

    def cable_plugged(self, likely):
        """Pokaže nov kabel, pri tem ohrani fokus v trenutnem urejevalniku."""
        if not self.job:
            self.notify("Kabel je priklopljen", f"{likely[0]} · Prižgi postajo in klikni Preberi.",
                        accent=theme.ACCENT_TEXT)

    def update_port_box(self):
        prior = self.port_box.get()
        choices = [f'{item["device"]} | {item["description"]}' for item in self.ports or []]
        self.port_box.configure(values=choices)
        if prior in choices:
            self.port_box.set(prior)
        else:
            likely = [choice for item, choice in zip(self.ports or [], choices) if item["likely"]]
            self.port_box.set(likely[0] if len(likely) == 1 else "")

    def refresh_last_reads(self):
        if self._reading_summary or not self.models:
            return
        self._reading_summary = True
        models = [row for row in self.models if row["mine"]]
        results = self._read_summary

        def scan():
            try:
                result = library.last_radio_reads(models)
            except OSError:
                logging.exception("Pregled zadnjih branj ni uspel")
                result = {}
            results.put(result)

        threading.Thread(target=scan, daemon=True).start()

    def home(self):
        page = theme.ScrollFrame(self.area)
        page.pack(fill="both", expand=True)
        area = page.inner
        top = tk.Frame(area, background=theme.PAGE)
        top.pack(fill="x")
        tk.Label(top, text=theme.greeting(datetime.now().hour), font=theme.FONTS["title"], background=theme.PAGE,
                 foreground=theme.TEXT).pack(side="left")
        ttk.Button(top, text="Odpri datoteko …", command=lambda: self.invoke(self.open_dialog)).pack(side="right")
        ttk.Button(top, text="Preberi DM-1701 (USB)", command=lambda: self.invoke(self.read_dm1701_usb)).pack(
            side="right", padx=8)
        last = paths.load_config().get("last_model")
        tk.Label(area, text="Kanali tvojih postaj, varnostne kopije in zapis – vse na enem mestu.",
                 font=theme.FONTS["body"], foreground=theme.MUTED, background=theme.PAGE).pack(anchor="w", pady=(2, 18))
        self.home_connection = tk.Frame(area, background=theme.PAGE)
        self.home_connection.pack(fill="x")
        self.update_home_connection()
        if self.sid or self.dmr_plug is not None:
            name = (self.session or {}).get("name") or (self.session or {}).get("model") or "postaja DMR"
            outer, row = theme.card(area, padding=14)
            outer.pack(fill="x", pady=(0, 14))
            theme.icon_label(row, "edit").pack(side="left")
            tk.Label(row, text=f"Odprto: {name}", font=theme.FONTS["card_title"], background=theme.SURFACE,
                     anchor="w").pack(side="left", padx=14)
            ttk.Button(row, text="Nadaljuj s kanali", style="Card.Accent.TButton",
                       command=lambda: self.show("channels")).pack(side="right")
        tk.Label(area, text="Moje postaje", font=theme.FONTS["subtitle"], background=theme.PAGE,
                 foreground=theme.TEXT).pack(anchor="w", pady=(22, 4))
        tk.Label(area, text="Klikni svojo postajo – prebere jo in shrani varnostno kopijo.",
                 font=theme.FONTS["body"], foreground=theme.MUTED, background=theme.PAGE).pack(anchor="w", pady=(0, 12))
        grid = tk.Frame(area, background=theme.PAGE)
        grid.pack(fill="x")
        self.home_read_labels = {}
        mine = [row for row in self.models if row["mine"]]
        if not mine:
            tk.Label(grid, text="Nalagam seznam postaj …", font=theme.FONTS["body"], foreground=theme.MUTED,
                     background=theme.PAGE).pack(anchor="w")
        columns = 3
        for index in range(columns):
            grid.columnconfigure(index, weight=1, uniform="card")
        badges = {"chirp": ("Analogna", theme.ACCENT_SOFT), "dmr": ("DMR", theme.ACCENT_SOFT),
                  "abbree": ("DMR", theme.ACCENT_SOFT),
                  "cps": ("V pripravi", theme.WARNING_SOFT)}
        for index, row in enumerate(mine):
            read = (lambda model=row["id"]: self.invoke(lambda: self.read_radio(model)))
            outer, body = theme.clickable_card(grid, read, padding=14)
            outer.grid(row=index // columns, column=index % columns, sticky="nsew", padx=(0, 10), pady=(0, 10))
            theme.icon_label(body, "chip" if row["kind"] in ("dmr", "abbree") else "radio",
                             big=True).pack(side="left", padx=(2, 14))
            texts = tk.Frame(body, background=theme.SURFACE)
            texts.pack(side="left", fill="x", expand=True)
            tk.Label(texts, text=row["label"], font=theme.FONTS["card_title"], background=theme.SURFACE,
                     anchor="w", justify="left", wraplength=195).pack(fill="x")
            self.home_read_labels[row["id"]] = tk.Label(
                texts, font=theme.FONTS["small"], background=theme.SURFACE, foreground=theme.MUTED,
                anchor="w", justify="left", wraplength=195)
            badge, color = badges[row["kind"]]
            if row["id"] == last:
                badge += " · nazadnje"
            tk.Label(texts, text=badge, font=theme.FONTS["small"], background=color, padx=8,
                     pady=2).pack(anchor="w", pady=(5, 0))
            outer.bind_card()
        self.update_home_read_labels()
        more = tk.Frame(area, background=theme.PAGE)
        more.pack(fill="x", pady=(8, 10))
        ttk.Button(more, text="Moje postaje ni na seznamu – izberi med vsemi modeli",
                   command=lambda: self.show("connect")).pack(side="left")

    def update_home_connection(self):
        area = self.home_connection
        likely = [port["device"] for port in self.ports or [] if port["likely"]]
        last = paths.load_config().get("last_model")
        last_row = next((row for row in self.models if row["id"] == last), None)
        # Compare what the card actually displays, not the raw enumeration.
        # The first asynchronous scan often changes None to an empty list.
        # That must not destroy an unchanged card during resize or editing.
        signature = (
            tuple(likely),
            self.dfu_present,
            tuple((row.get("id"), row.get("label"), row.get("dmr")) for row in self.usb_radios),
            tuple(tuple(sorted(device.items())) for device in self.driverless),
            (last_row.get("id"), last_row.get("kind"), last_row.get("label")) if last_row and likely else None,
        )
        if getattr(area, "_connection_signature", None) == signature:
            return
        for child in area.winfo_children():
            child.destroy()
        for device in self.driverless:
            outer, warn = theme.card(area, padding=16)
            outer.pack(fill="x", pady=(0, 14))
            warn.configure(background=theme.WARNING_SOFT)
            theme.icon_label(warn, "warning", background=theme.WARNING_SOFT, foreground=theme.TEXT,
                             big=True).pack(side="left")
            label = (f"{device['chip']} potrebuje gonilnik WinUSB." if "pid" in device
                     else f"Kabel {device['chip']} je priklopljen, a nima gonilnika.")
            tk.Label(warn, text=label, font=theme.FONTS["card_title"], background=theme.WARNING_SOFT,
                     wraplength=560, justify="left").pack(side="left", padx=16)
            ttk.Button(warn, text="Namesti gonilnik", style="Warn.Accent.TButton",
                       command=lambda device=device: self.invoke(lambda: self.install_cable_driver(device))).pack(side="right")
        self.home_hero(area, likely, last_row)
        area._connection_signature = signature

    def update_home_read_labels(self):
        for model, label in self.home_read_labels.items():
            item = self._last_reads.get(model)
            if item is None:
                label.pack_forget()
                continue
            stamp, count = item
            date = datetime.fromtimestamp(stamp).strftime("%d.%m.%Y")
            label.configure(text=f"Zadnjič prebrana: {date}\nŠtevilo kanalov: {count}")
            if not label.winfo_manager():
                label.pack(fill="x", pady=(3, 0), before=label.master.winfo_children()[-1])

    def home_hero(self, area, likely, last_row):
        """Pokaže stanji DMR USB in programskega kabla tudi po odklopu."""
        def connection_card(title, status):
            outer, card = theme.card(area, padding=14)
            outer.pack(fill="x", pady=(0, 8))
            tk.Label(card, text=title, font=theme.FONTS["card_title"],
                     background=theme.SURFACE, anchor="w").pack(fill="x")
            tk.Label(card, text=status, font=theme.FONTS["body"],
                     foreground=theme.MUTED, background=theme.SURFACE, anchor="w",
                     justify="left", wraplength=480).pack(fill="x", pady=(4, 0))
            return card

        cable_status = "Kabel ni zaznan."
        if likely:
            cable_status = f"Zaznana vrata: {', '.join(likely)}. Model postaje še ni potrjen."
            if last_row and last_row["kind"] == "chirp":
                cable_status += f"\nZadnji izbrani model: {last_row['label']}."
        cable = connection_card("Programski kabel", cable_status)
        if likely:
            ttk.Button(cable, text="Preberi postajo prek kabla",
                       command=lambda: self.invoke(self.read_auto)).pack(anchor="w", pady=(8, 0))

        names = " ali ".join(row["label"].partition(" (")[0] for row in self.usb_radios[:2])
        dmr_status = (f"Možna postaja: {names}. Model se preveri pred branjem."
                      if names else "DMR postaja prek USB ni zaznana.")
        if self.dfu_present:
            dfu_hint = "Zaznan STM DFU. Model postaje še ni potrjen."
            dmr_status = f"{dmr_status}\n{dfu_hint}" if names else dfu_hint
        dmr = connection_card("DMR USB", dmr_status)
        for row in self.usb_radios[:2]:
            action_label = ("Potrdi in preberi DM-1701" if row.get("dmr") == "dm1701"
                            else f"Potrdi in preberi {row['label'].partition(' (')[0]}")
            ttk.Button(dmr, text=action_label, style="Card.Accent.TButton",
                       command=lambda row=row: self.invoke(self.read_dm1701_usb if row.get("dmr") in
                           {"dm1701", "openuv380"} else lambda: self.read_radio(row["id"]))).pack(
                anchor="w", pady=(8, 0))
        if any(row.get("dmr") in {"dm1701", "openuv380"} for row in self.usb_radios):
            ttk.Button(dmr, text="Firmware update …",
                       command=lambda: self.invoke(self.flash_dm1701)).pack(anchor="w", pady=(8, 0))
        if self.usb_radios or likely:
            ttk.Button(area, text="Preberi vse priklopljene",
                       command=lambda: self.invoke(self.read_all)).pack(anchor="w", pady=(4, 0))

    def connect(self):
        self.heading("Vse postaje", "Izberi točen model z nalepke. Priljubljene postaje (★) so na vrhu, nato vseh 500+ modelov.")
        ttk.Label(self.area, text="Vrata kabla").pack(anchor="w", pady=(0, 4))
        self.port_box = ttk.Combobox(self.area, state="readonly")
        self.port_box.pack(fill="x", pady=(0, 15))
        self.update_port_box()
        self.usb_status = ttk.Label(self.area, style="Muted.TLabel", wraplength=800)
        self.usb_status.pack(anchor="w", pady=(0, 12))
        self.update_usb_status()
        buttons = controls(self.area, ("Preberi postajo in shrani kopijo", lambda: self.invoke(self.read_radio)),
                           ("Preberi vse priklopljene", lambda: self.invoke(self.read_all)),
                           ("Odpri datoteko …", lambda: self.invoke(self.open_dialog)))
        buttons.winfo_children()[0].configure(style="Accent.TButton")
        self.find(self.area, "Poišči model", self.filter_models)
        self.model_table = table(self.area, (("model", "Model", 330), ("work", "Kaj naredim", 330)))
        self.model_table.tag_configure("mine", font=theme.FONTS["body_bold"])
        self.model_table.bind("<Double-1>", lambda _event: self.invoke(self.read_radio))
        self.filter_models("")

    def update_usb_status(self):
        if not hasattr(self, "usb_status") or not self.usb_status.winfo_exists():
            return
        if self.usb_radios:
            names = ", ".join(row["label"] for row in self.usb_radios)
            text = (f"Možna USB postaja: {names}. Model še ni potrjen; USB VID/PID sam ne določi modela. "
                    "Izberi model in preveri povezavo pred branjem.")
        else:
            text = ""
        self.usb_status.configure(text=text)

    def filter_models(self, query):
        self.model_table.delete(*self.model_table.get_children())
        last = paths.load_config().get("last_model")
        for model in self.models:
            if not matches(query, model["label"], model["id"]):
                continue
            if model["kind"] == "cps":
                work = "V pripravi · zaenkrat uradni program"
            elif model.get("dmr") == "dm32uv":
                work = "DMR · branje kanalov in kopija (zapisa še ni)"
            elif model["kind"] == "dmr":
                work = "DMR · kanali, cone, kontakti · zapis"
            elif model["kind"] == "abbree":
                work = "DMR · branje · urejanje · zapis"
            else:
                work = "Branje · kanali · zapis"
            label = ("★ " if model["mine"] else "") + model["label"]
            if model["id"] == last:
                work += " · nazadnje"
            self.model_table.insert("", "end", iid=model["id"], values=(label, work),
                                    tags=("mine",) if model["mine"] else ())
        theme.stripe(self.model_table)
        theme.empty_hint(self.model_table, None if self.model_table.get_children() else
                         "Ni takega modela. Poskusi samo številko, npr. »82« ali »UV-5R«.")
        if last and self.model_table.exists(last) and not query:
            self.model_table.selection_set(last)
            self.model_table.see(last)

    def current_port(self):
        ports = radio.list_ports()
        box = getattr(self, "port_box", None)
        chosen = box.get().partition(" | ")[0] if box is not None and box.winfo_exists() else ""
        if not chosen:
            likely = [port["device"] for port in ports if port["likely"]]
            if len(likely) == 1:
                return likely[0]
            if len(likely) > 1:
                raise ValueError("Priklopljenih je več kablov. V »Vse postaje« izberi prava vrata.")
        if not chosen or chosen not in {port["device"] for port in ports}:
            raise ValueError("Priklopi programski kabel v računalnik in v postajo.")
        return chosen

    def read_radio(self, model=None):
        if model is None:
            selected = self.model_table.selection()
            if not selected:
                raise ValueError("Izberi točen model postaje.")
            model = selected[0]
        row = next(item for item in self.models if item["id"] == model)
        if row["kind"] == "cps":
            paths.update_config(last_model=model)
            note = f'\n\n{row["note"]}' if row["note"] else ""
            if messagebox.askokcancel(row["label"], "Te DMR postaje CHIRP ne zna brati. Odprem njen uradni "
                                      f"program, ki je že pripravljen v skladišču.{note}", parent=self.root):
                self.launch_cps(row["programs"][0])
            return
        if row["kind"] == "dmr":
            self.read_dmr(row)
            return
        if row["kind"] == "abbree":
            self.read_abbree(row)
            return
        port = self.current_port()
        paths.update_config(last_model=model)
        # Angleška opozorila CHIRP (»experimental«, »Turn radio off …«) so lahko nejasna; pokaži prevedeno opombo.
        if row["note"] and not messagebox.askokcancel("Branje postaje", row["note"], parent=self.root):
            return
        if self.can_leave():
            self.run("Branje postaje in varnostna kopija",
                     lambda job: radio.job_download(job, model, port),
                     lambda result: self.after_read(result, model), ring=True, cancel_read=True)

    def read_auto(self):
        """Prepozna in prebere postajo na USB ali programskem kablu."""
        if self.usb_radios and not any(port["likely"] and port.get("usb_id") != "1fc9:0094"
                                       for port in self.ports or []):
            if any(row.get("dmr") in {"dm1701", "openuv380"} for row in self.usb_radios):
                self.read_dm1701_usb()
                return
        port = self.current_port()
        config = paths.load_config()
        location = next((item.get("location") for item in self.ports or [] if item["device"] == port), None)
        last = config.get("modeli_usb", {}).get(location, config.get("last_model"))
        last = last if last and ":" not in last else None
        if self.can_leave():
            self.run("Prepoznavam in berem postajo", lambda job: vse.detect(job, port, last, fast=True), self.after_detect,
                     ring=True)

    def after_detect(self, result):
        if result.get("kind") == "dm32":  # DM-32UV ima lasten protokol (CHIRP je ne pozna)
            paths.update_config(last_model="dmr:dm32uv")
            self.refresh_last_reads()
            self.show_dm32(result)
            self.status.set(f'DM-32UV prebrana · Kopija: {result["backup"]}')
            return
        model = result["model_id"]
        paths.update_config(last_model=model)
        siblings = set(radio.SIBLINGS) | set(radio.SIBLINGS.values())  # te loči namig modela (moči)
        family = [drv for drv in result["family"] if drv != model and drv not in siblings]
        if not family:
            self.after_read(result, model)
            return

        def chosen(choice):
            if choice == model:
                self.after_read(result, model)
                return
            paths.update_config(last_model=choice)
            radio.close_session(result["session"])
            self.root.after(300, lambda: self.invoke(lambda: self.read_radio(choice)))

        self.choose_exact_model(result["model"], [model] + family, chosen)

    def choose_exact_model(self, found, candidates, done):
        """Postaje z enakim protokolom: uporabnik izbere, kar piše na nalepki (zapreti okno = prvi predlog)."""
        labels = {row["id"]: row["label"] for row in self.models}
        window = options_window(self.root, "Katera postaja je to?", "480x360")
        box = ttk.Frame(window, padding=24)
        box.pack(fill="both", expand=True)
        ttk.Label(box, text="Katera postaja je to?", style="Sub.TLabel").pack(anchor="w")
        ttk.Label(box, text=f"Postaja odgovarja kot {found}. Enako se pogovarja več modelov – izberi, "
                  "kar piše na nalepki postaje.", wraplength=520).pack(anchor="w", pady=(6, 14))
        state = {"done": False}

        def pick(drv):
            if not state["done"]:
                state["done"] = True
                window.destroy()
                self.invoke(lambda: done(drv))

        for drv in candidates:
            ttk.Button(box, text=labels.get(drv, drv), style="Accent.TButton" if drv == candidates[0] else "TButton",
                       command=lambda drv=drv: pick(drv)).pack(fill="x", pady=4)
        window.protocol("WM_DELETE_WINDOW", lambda: pick(candidates[0]))
        window.bind("<Escape>", lambda _e: pick(candidates[0]))
        return window

    def after_read(self, result, model):
        self.load_session(result["session"], f'Kopija: {result["backup"]}')
        better = result.get("hint")
        label = next((row["label"] for row in self.models if row["id"] == better), better)
        if better and messagebox.askyesno(
                "Pravi model", f"Postaja ima nastavitve, ki jih model {result['model']} ne pozna "
                f"(npr. tri stopnje moči). Najverjetneje je to {label}.\n\nPreberem jo znova kot {label}? "
                "Tako bo zapis ohranil vse nastavitve.", parent=self.root):
            paths.update_config(last_model=better)
            self.root.after(200, lambda: self.invoke(lambda: self.read_radio(better)))

    # ------------------------------------------------------------------ vse priklopljene hkrati
    def read_all(self):
        """Čarovnik: pokaže, kaj je priklopljeno (osvežuje se sam), nato prebere vse naenkrat."""
        window, body, footer = theme.sheet(
            self.root, "Preberi vse postaje", "Priklopi vse postaje in jih prižgi. Seznam se osvežuje sam.",
            "560x470")
        for number, text in enumerate(("Vsak programski kabel v svojo vtičnico USB.",
                                       "Kabel do konca v postajo, postaja prižgana.",
                                       "Med branjem ničesar ne izklapljaj."), 1):
            theme.StepRow(body, number, text, background=theme.PAGE).pack(fill="x", pady=4)
        found = tk.StringVar(value="Iščem …")
        ttk.Label(body, textvariable=found, style="Sub.TLabel", wraplength=600).pack(anchor="w", pady=(16, 0))
        start = ttk.Button(footer, text="Preberi", style="Accent.TButton",
                           command=lambda: (window.destroy(), self.invoke(self.start_read_all)))
        start.pack(side="right")

        def refresh():
            if not window.winfo_exists():
                return
            here = vse.places()
            names = paths.load_config().get("oznake", {})
            found.set("\n".join(f"{port} · vtičnica {place} {names.get(place, '')}" for port, place in here)
                      or "Nič ni priklopljeno.")
            start.state(["!disabled"] if here else ["disabled"])
            window.after(1500, refresh)

        refresh()

    def start_read_all(self):
        last = paths.load_config().get("last_model")
        last = last if last and ":" not in last else None
        self.run("Branje vseh priklopljenih postaj", lambda job: vse.job_read_all(job, last), self.show_all, ring=True)

    def show_all(self, rows):
        self.refresh_last_reads()
        window = options_window(self.root, "Prebrane postaje", "940x480")
        area = ttk.Frame(window, padding=16)
        area.pack(fill="both", expand=True)
        ttk.Label(area, text="Postaje ločiš po vratih in vtičnici USB. Enaka koda vsebine pomeni enako "
                  "programiranje. Dvoklik odpre kanale.", wraplength=900).pack(anchor="w", pady=(0, 8))
        bar = ttk.Frame(area)
        bar.pack(side="bottom", fill="x", pady=(10, 0))
        grid = table(area, (("label", "Oznaka", 130), ("port", "Vrata", 100), ("place", "Vtičnica USB", 90), ("model", "Postaja", 170),
                            ("code", "Koda vsebine", 110), ("count", "Kanali", 60), ("note", "Opomba", 380)))
        for index, row in enumerate(rows):
            names = row.get("names", [])
            note = row.get("error", "").replace("\n", " ") or ", ".join(names[:4])
            if row.get("same_as"):
                note = f'Enaka vsebina kot v {rows[row["same_as"] - 1]["port"]} · {note}'
            identifiers = " · ".join(item for item in (row.get("color"), row.get("owner")) if item)
            if identifiers:
                note = f"{identifiers} · {note}" if note else identifiers
            count = row.get("channel_count", len(row.get("channels") or row.get("result", {}).get("channels") or names))
            grid.insert("", "end", iid=str(index), values=(
                row.get("label", ""), row["port"], row["location"], row.get("model", "?"), row.get("fingerprint", ""),
                "" if "error" in row else count, note))

        def open_row():
            if not grid.selection():
                return
            row = rows[int(grid.selection()[0])]
            if row.get("kind") == "chirp":
                if not self.can_leave():
                    return
                session = radio.open_file(row["backup"])
                session.path, session.origin = None, "radio"  # shranjevanje ne sme prepisati kopije
                window.destroy()
                self.load_session(session.id, f'{row["port"]} · Kopija: {row["backup"]}')
            elif row.get("kind") == "abbree":
                window.destroy()
                self.show_abbree(row["result"])
            elif row.get("kind") == "dm32":
                window.destroy()
                self.show_dm32(row, lambda: self.show_all(rows))
            elif row.get("kind") == "dmr" and self.can_leave():
                window.destroy()
                self.open_dmr(Path(row["backup"]), row["dmr"])

        grid.bind("<Double-1>", lambda _event: self.invoke(open_row))
        def selected():
            if not grid.selection():
                raise ValueError("Najprej izberi postajo v seznamu.")
            return int(grid.selection()[0])

        def name_row():
            index = selected()
            row = rows[index]
            if not row["location"] or not row.get("fingerprint"):
                raise ValueError("Najprej izberi uspešno prebrano postajo z znano vtičnico USB.")
            form, body, footer = theme.sheet(window, "Poimenuj postajo", f'Vtičnica USB {row["location"]}. '
                                             "Ime, barva in lastnik pomagajo ločiti enake modele.", "440x325")
            value = tk.StringVar(value=row.get("label", ""))
            owner = tk.StringVar(value=row.get("owner", ""))
            color = tk.StringVar(value=row.get("color", "Brez oznake"))
            ttk.Label(body, text="Ime postaje").pack(anchor="w")
            entry = ttk.Entry(body, textvariable=value)
            entry.pack(fill="x")
            entry.focus_set()
            ttk.Label(body, text="Barva").pack(anchor="w", pady=(8, 0))
            ttk.Combobox(body, state="readonly", textvariable=color,
                         values=("Brez oznake", "Črna", "Bela", "Rumena", "Rdeča", "Modra", "Zelena",
                                 "Oranžna", "Siva")).pack(fill="x")
            ttk.Label(body, text="Lastnik").pack(anchor="w", pady=(8, 0))
            ttk.Entry(body, textvariable=owner).pack(fill="x")

            def apply(_event=None):
                device = vse.save_device(row, value.get(), color.get(), owner.get())
                row.update(device_id=device["id"], label=device["ime"], color=device["barva"], owner=device["lastnik"])
                grid.set(str(index), "label", row["label"])
                grid.set(str(index), "note", " · ".join(part for part in (row["color"], row["owner"]) if part))
                form.destroy()
                window.grab_set()

            ttk.Button(footer, text="Shrani", style="Accent.TButton",
                       command=lambda: self.invoke(apply)).pack(side="right")
            form.bind("<Return>", lambda event: self.invoke(lambda: apply(event)))

        def which():
            """Katera postaja je katera: izvleci njen kabel in vrstica se označi."""
            before = set(vse.places())
            form, body, _footer = theme.sheet(window, "Katera je to?", "Izvleci kabel USB postaje, ki te zanima. "
                                              "Njena vrstica se bo označila.", "460x260")
            message = tk.StringVar(value="Čakam, da izvlečeš kabel …")
            ttk.Label(body, textvariable=message, style="Sub.TLabel", wraplength=500).pack(anchor="w")

            def watch():
                if not form.winfo_exists():
                    return
                gone = {place for _port, place in before} - {place for _port, place in vse.places()}
                hit = [i for i, row in enumerate(rows) if row["location"] in gone]
                if not hit:
                    form.after(1000, watch)
                    return
                grid.selection_set(str(hit[0]))
                grid.see(str(hit[0]))
                row = rows[hit[0]]
                message.set(f'To je {row.get("model", "postaja")} na {row["port"]}. Kabel lahko vtakneš nazaj.')

            watch()
            form.bind("<Destroy>", lambda event: window.grab_set()
                      if event.widget is form and window.winfo_exists() else None)

        ttk.Button(bar, text="Odpri kanale", style="Accent.TButton",
                   command=lambda: self.invoke(open_row)).pack(side="right")
        ttk.Button(bar, text="Katera je to?", command=lambda: self.invoke(which)).pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="Poimenuj …", command=lambda: self.invoke(name_row)).pack(side="left")

    def show_dm32(self, row, back=None):
        title = f'DM-32UV · {row["port"]}' if row.get("port") else "DM-32UV · Shranjena kopija"
        window = options_window(self.root, title, "940x580")
        window.controller = dm32_ui.DM32Window(self, window, row, table, back)

    # ------------------------------------------------------------------ Abbree 880 (lasten protokol)
    def read_abbree(self, row):
        paths.update_config(last_model=row["id"])
        if not messagebox.askokcancel(
                row["label"], "Prižgi Abbree in jo priklopi s kablom USB.\n\nPrebral bom kanale in tone ter "
                "shranil varnostno kopijo. Nato lahko urejaš in zapišeš nazaj.", parent=self.root):
            return
        self.with_winusb(kabel.ABBREE_USB, lambda: self.run(
            "Branje Abbree in varnostna kopija",
            lambda job: abbree.read_radio(progress=lambda v: job.set_progress(v, "Berem postajo …")),
            self.show_abbree, ring=True))

    def show_abbree(self, result):
        self.refresh_last_reads()
        window = options_window(self.root, f'Abbree · {result["model"]}', "940x620")
        window.controller = abbree_ui.AbbreeWindow(self, result, window, table)

    # ------------------------------------------------------------------ DMR (vgrajeni dmrconf)
    def read_dmr(self, row):
        key = row["dmr"]
        paths.update_config(last_model=row["id"])
        if key == "dm32uv":
            port = self.current_port()
            if self.can_leave():
                self.run("Branje DM-32UV in varnostna kopija",
                         lambda job: vse.detect(job, port, None, dm32_only=True), self.after_detect, ring=True)
            return
        hint = {"dm1701": "Prižgi postajo DM-1701 in jo priklopi s kablom USB.",
                "openuv380": "Prižgi postajo z OpenGD77 in jo priklopi s kablom USB.",
                "d878uv2": "Prižgi Anytone in jo priklopi s kablom USB.",
                "d168uv": "Prižgi Anytone in jo priklopi s kablom USB."}.get(key, "Priklopi postajo.")
        if not messagebox.askokcancel(row["label"], f"{hint}\n\nPrebral bom vse kanale, cone in kontakte ter "
                                      "shranil varnostno kopijo.", parent=self.root):
            return
        if self.can_leave():
            def read():
                warnings = []

                def complete(path):
                    notice = warnings[0] if warnings else None
                    self.open_dmr(path, key, f"Kopija: {path}", notice)

                self.run("Branje DMR postaje in varnostna kopija",
                         lambda job: dmr.read_radio(key, dmr.serial_port(key),
                                                    progress=lambda v: job.set_progress(v, "Berem postajo …"),
                                                    cleanup_warning=warnings.append if key == "dm1701" else None),
                         complete, ring=True)

            if key in {"dm1701", "openuv380"}:
                self._read_dm1701()
            else:
                read()

    def open_dmr(self, path, key, detail="Datoteka je odprta", cleanup_warning=None):
        plug = dmr.Codeplug(path)
        if self.sid:
            radio.close_session(self.sid)
            self.sid, self.session = None, None
        self.dmr_plug, self.dmr_radio = plug, key
        self.dmr_write_blocked = cleanup_warning is not None
        self.show("channels", True)
        self.status.set(detail)
        if cleanup_warning:
            messagebox.showwarning("Postaja ostala v načinu DFU", cleanup_warning, parent=self.root)

    def choose_dmr_radio(self, title="Za katero postajo je ta datoteka?"):
        window = options_window(self.root, title, "460x420")
        area = ttk.Frame(window, padding=16)
        area.pack(fill="both", expand=True)
        ttk.Label(area, text=title).pack(anchor="w", pady=(0, 8))
        box = tk.Listbox(area, height=12, exportselection=False)
        keys = list(dmr.RADIOS)
        for key in keys:
            box.insert("end", dmr.RADIOS[key][0])
        box.pack(fill="both", expand=True)
        choice = {}

        def ok(_event=None):
            if box.curselection():
                choice["key"] = keys[box.curselection()[0]]
                window.destroy()

        box.bind("<Double-1>", ok)
        ttk.Button(area, text="Izberi", command=ok).pack(anchor="e", pady=(10, 0))
        window.wait_window()
        return choice.get("key")

    def open_dmr_file(self, file, key=None):
        stem = Path(file).name
        key = key or next((k for k in sorted(dmr.RADIOS, key=len, reverse=True) if stem.startswith(k + "_")), None)
        key = key or self.choose_dmr_radio()
        if not key:
            return
        if Path(file).suffix.casefold() == ".yaml":
            self.run("Preverjanje datoteke DMR", lambda _job: dmr.verify(Path(file), key),
                     lambda _result: self.open_dmr(Path(file), key))
        else:
            self.run("Branje datoteke DMR", lambda _job: dmr.decode_file(Path(file), key),
                     lambda path: self.open_dmr(path, key, f"Odprto iz {Path(file).name}"))

    def dmr_channels(self):
        label = dmr.RADIOS.get(self.dmr_radio, (self.dmr_radio,))[0]
        self.dmr_heading = self.heading("Kanali", f"{label}  ·  {self.dmr_plug.path.name}")
        footer = ttk.Frame(self.area)
        footer.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Button(footer, text="Natisni", command=lambda: self.invoke(self.print_dmr_channels)).pack(side="left")
        if self.dmr_write_blocked:
            ttk.Label(footer, text="Zapis onemogočen, dokler postaje ne zaženeš znova.").pack(side="right")
        else:
            ttk.Button(footer, text="Zapiši v postajo …", style="Accent.TButton",
                       command=lambda: self.invoke(self.dmr_upload)).pack(side="right")
        actions = [("Shrani", lambda: self.invoke(self.save)),
                   ("Shrani kot …", lambda: self.invoke(lambda: self.save(True))),
                   ("Dodaj analogne kanale iz datoteke …", lambda: self.invoke(self.dmr_import_analog))]
        if self.dmr_radio == "dm1701":
            actions.append(("Izvozi za sprejem …", lambda: self.invoke(self.dmr_export_receive_only)))
        controls(self.area, *actions)
        self.dmr_editor = dmr_ui.DMREditor(self, self.area, self.dmr_plug, self.dmr_radio)

    def dmr_import_analog(self):
        source = filedialog.askopenfilename(parent=self.root, filetypes=[("Kanali CHIRP", "*.img *.csv")])
        if not source:
            return
        session = radio.open_file(source)
        try:
            added, skipped = dmr_ui.import_analog(self.dmr_plug, session, self.dmr_radio)
        finally:
            radio.close_session(session.id)
        self.dmr_editor.fill_channels()
        self.notify("Uvoz končan", f"Dodanih analognih kanalov: {added}. Spremembe še niso shranjene.")
        if skipped:
            messagebox.showinfo("Uvoz kanalov", f"Dodanih: {added}\nPreskočeni (postaja te frekvence ne zna): "
                                f"{len(skipped)}\n\n" + "\n".join(skipped[:12]), parent=self.root)

    def dmr_save(self, choose=False):
        target = self.dmr_plug.path
        if choose or target.parent == dmr.backup_dir():
            chosen = filedialog.asksaveasfilename(
                parent=self.root, defaultextension=".yaml", filetypes=[("DMR kodni načrt", "*.yaml")],
                initialdir=str(paths.library_dir()), initialfile=f"{self.dmr_radio}_{target.stem.split('_')[-1]}.yaml")
            if not chosen:
                return False
            target = Path(chosen)
        # Validation must not change the live editor's path or dirty state,
        # nor overwrite an existing file used by a previous operation.
        with tempfile.TemporaryDirectory(dir=target.parent) as folder:
            check = Path(folder) / "preveri.yaml"
            dmr.verify(copy.deepcopy(self.dmr_plug).save(check), self.dmr_radio)
        self.dmr_plug.save(target)
        self.notify("Kanali shranjeni", target.name)
        if self.page == "channels":
            self.dmr_heading.configure(text=f"{dmr.RADIOS[self.dmr_radio][0]}  ·  {target.name}")
        return True

    def dmr_export_receive_only(self):
        if self.dmr_radio != "dm1701" or self.dmr_plug is None:
            raise ValueError("Najprej odpri kodni načrt DM-1701.")
        if not messagebox.askokcancel("Izvoz za sprejem",
                "V novi datoteki bo oddaja na vseh shranjenih kanalih onemogočena. "
                "Izvirnik ostane nespremenjen. Izvoz .dfu je kodni načrt, ne firmware; "
                "v postajo ne bo nič zapisano.", parent=self.root):
            return
        chosen = filedialog.asksaveasfilename(
            parent=self.root, defaultextension=".dfu",
            filetypes=[("DMR sprejemni kodni načrt", "*.dfu")],
            initialdir=str(paths.library_dir()), initialfile="DM-1701-sprejem.dfu")
        if not chosen:
            return
        desired = copy.deepcopy(self.dmr_plug)
        self.run("Pripravljam in preverjam sprejemni kodni načrt",
                 lambda _job: dmr.export_receive_only(desired, Path(chosen), "dm1701"),
                 lambda result: self.success("Sprejemna datoteka pripravljena",
                     f'Preverjenih kanalov: {result["channels"]}. Datoteka: {result["path"]}'))

    def dmr_upload(self):
        if self.dmr_write_blocked:
            raise ValueError("Zapis je onemogočen. Najprej izklopi postajo in jo prižgi običajno, nato jo znova preberi.")
        key = self.dmr_radio
        label = dmr.RADIOS[key][0]
        if key == "dm32uv":
            raise ValueError("Za zapis v DM-32UV uporabi uradni DMR CPS in njegovo kopijo .data.")
        desired = copy.deepcopy(self.dmr_plug)
        device = dmr.serial_port(key)
        capture = dm1701_migration.read_channels if key == "openuv380" else None

        def preview_ready(path):
            current = dmr.Codeplug(path)
            snapshot = copy.deepcopy(current.data)
            changes = list(razlike.channels(dmr_comparison(current), dmr_comparison(desired)))
            sections = {"zones": "Cone", "contacts": "Kontakti", "groupLists": "Skupine za sprejem",
                        "scanLists": "Seznami za skeniranje", "radioIDs": "Identifikacijske številke postaje",
                        "settings": "Nastavitve postaje"}
            differing = set(dmr.diagnostic_yaml_differences(current.data, desired.data))
            for section, title in sections.items():
                if section in differing:
                    changes.append(("change", "", title, "Vsebina se bo spremenila."))
            if differing and not changes:
                changes.append(("change", "", "", "Razlikujejo se razdelki: " + ", ".join(sorted(differing))))

            def write(job):
                with tempfile.TemporaryDirectory() as folder:
                    source = desired.save(Path(folder) / "za-zapis.yaml")
                    return dmr.write_radio(source, key, device, preview=snapshot, capture=capture,
                                           progress=lambda v: job.set_progress(v, "Delam s postajo …"))

            self.review_write(label, changes, write, backup_progress=30,
                              warnings=list(razlike.warnings(dmr_comparison(desired))),
                              on_success=lambda result: self.success(
                                  "Zapisano in preverjeno",
                                  f'Preverjenih kanalov: {result["channels"]}.\nKopija: {Path(result["backup"]).name}'))

        def read():
            def preview(job):
                if capture is not None:
                    return capture("pred-ogledom", progress=job.set_progress)
                return dmr.read_radio(key, device, "pred-ogledom", progress=job.set_progress)

            self.run("Branje postaje za pregled razlik",
                     preview, preview_ready)

        if key == "dm1701":
            def checked(device_info):
                if str(device_info.get("service", "")).casefold() == "sttub30":
                    self.status.set("STM branje je podprto; zapis kanalov še ni potrjen.")
                    if messagebox.askyesno("Zapis kanalov DM-1701",
                            "Branje prek STM deluje, neposreden zapis kanalov pa še ni podprt. "
                            "Postaja ni bila spremenjena. Želiš shraniti preverjeno datoteko YAML?",
                            default="yes", parent=self.root):
                        self.dmr_save(choose=True)
                else:
                    read()
            self.run("Preverjam povezavo za zapis kanalov",
                     lambda _job: kabel.dm1701_preflight(allow_stm_read=True), checked)
        else:
            read()

    def can_leave(self):
        if getattr(self, "dmr_plug", None) is not None and self.dmr_plug.dirty:
            answer = messagebox.askyesnocancel("Neshranjene spremembe", "Shranim spremembe DMR kanalov?",
                                              parent=self.root)
            if answer is None:
                return False
            if answer and not self.dmr_save():
                return False
            self.dmr_plug.dirty = False
        if self.sid and radio.get_session(self.sid).dirty:
            answer = messagebox.askyesnocancel("Neshranjene spremembe", "Shranim spremembe kanalov?",
                                              parent=self.root)
            if answer is None:
                return False
            if answer and not self.save():
                return False
        return True

    def open_dialog(self):
        file = filedialog.askopenfilename(parent=self.root, filetypes=RADIO_FILES)
        if file:
            self.open_radio(file)

    def open_radio(self, file):
        file = str(Path(file).resolve(strict=True))
        if Path(file).suffix.casefold() == ".dm1701":
            self.display_dmr_report("Surova USB kopija postaje. Ohrani jo skupaj s kopijo RDT iz CPS-a.", file)
            return
        info = library.classify(Path(file))
        key = "dm1701" if info["kind"] == "tyt-rdt" else info.get("dmr")
        if info["kind"] == "abbree":
            if self.can_leave():
                self.run("Odpiranje kopije Abbree", lambda _job: abbree.open_profile(Path(file)), self.show_abbree)
        elif info["kind"] == "dm32-backup" or (info["kind"] == "dm32" and info["editable"]):
            if self.can_leave():
                def load(_job):
                    if info["kind"] == "dm32-backup":
                        metadata, blocks, regions = dm32uv.load_backup(file)
                        return {"info": metadata, "blocks": blocks, "regions": regions, "backup": file,
                                "channels": dm32uv.channels(blocks)}
                    raw = Path(file).read_bytes()
                    blocks = dm32uv.cps_blocks(raw)
                    return {"cps": raw, "blocks": blocks, "backup": file, "channels": dm32uv.channels(blocks)}

                self.run("Odpiranje kopije DM-32UV", load, self.show_dm32)
        elif key or Path(file).suffix.casefold() == ".yaml":
            if self.can_leave():
                self.open_dmr_file(file, key)
        elif info["editable"]:
            if self.can_leave():
                self.run("Odpiranje datoteke", lambda _job: radio.open_file(file).id, self.load_session)
        elif Path(file).suffix.casefold() == ".csv":
            self.preview_csv(file)
        elif info["program"]:
            self.launch_cps(info["program"], file)
        else:
            raise ValueError("Datoteke ni mogoče prepoznati. Za DMR preveri model in njegov CPS.")

    def load_session(self, sid, detail="Datoteka je odprta"):
        self.dmr_plug = self.dmr_radio = None
        self.dmr_write_blocked = False
        previous = self.sid
        self.session = radio.session_dict(radio.get_session(sid))
        self.mark_channel_baseline()
        self._channel_undo = []
        self._channel_invalid = {}
        self.sid = sid
        if previous:
            radio.close_session(previous)
        if any(row["id"] == self.session["model_id"] for row in self.models):
            paths.update_config(last_model=self.session["model_id"])
        self.show("channels", True)
        self.status.set(detail)

    def channels(self):
        if self.dmr_plug is not None:
            self.dmr_channels()
            return
        if not self.sid:
            self.heading("Kanali", "Tu urejaš kanale postaje.")
            self.empty_page("Ni odprte postaje",
                            "Najprej preberi postajo (Domov) ali odpri shranjeno datoteko.",
                            (("Na Domov", lambda: self.show("home")),
                             ("Odpri datoteko …", lambda: self.invoke(self.open_dialog))))
            return
        self.heading("Kanali", f'{self.session["model"]}  ·  {self.session["name"] or "Prebrano iz postaje"}')
        footer = ttk.Frame(self.area)
        footer.pack(side="bottom", fill="x", pady=(12, 0))
        ttk.Button(footer, text="Natisni", command=lambda: self.invoke(self.print_channels)).pack(side="left")
        ttk.Button(footer, text="Zapiši v postajo …", style="Accent.TButton",
                   command=lambda: self.invoke(self.upload)).pack(side="right")
        bar = ttk.Frame(self.area)
        bar.pack(fill="x", pady=(0, 12))
        for label, call in (("Uredi kanal", self.edit_selected), ("Dodaj kanal", self.add_channel),
                            ("Izbriši kanal", self.delete_channel)):
            ttk.Button(bar, text=label, command=lambda call=call: self.invoke(call)).pack(side="left", padx=(0, 8))
        ttk.Button(bar, text="Shrani", command=lambda: self.invoke(self.save)).pack(side="right", padx=(0, 8))
        more = ttk.Menubutton(bar, text="Več …")
        menu = tk.Menu(more, tearoff=False)
        for label, call in (("Shrani kot …", lambda: self.save(True)), ("Uvozi kanale iz druge datoteke …",
                                                                         self.import_channels),
                            ("Izvozi v CSV (Excel) …", self.export_channels), ("Nastavitve postaje …", self.settings),
                            ("Uporabi kot skupni seznam …", self.save_common_channels),
                            ("Pošlji skupni seznam v postaje …", self.send_common_channels),
                            ("Kloniraj na drugo postajo …", self.clone_channel_profile)):
            menu.add_command(label=label, command=lambda call=call: self.invoke(call))
        more["menu"] = menu
        more.pack(side="right", padx=(0, 8))
        self.channel_query = self.find(self.area, "Poišči kanal", self.filter_channels)
        self.channel_grid = ChannelTable(self.area, CHANNEL_COLUMNS, self.edit_channel_cell)
        self.channel_grid.pack(fill="both", expand=True)
        self.channel_table = self.channel_grid.values
        for tree in self.channel_grid.parts:
            tree.bind("<Return>", lambda _event: self.invoke(self.edit_selected))
            tree.bind("<Delete>", lambda _event: self.invoke(self.delete_channel))
            tree.bind("<Control-z>", lambda _event: self.invoke(self.undo_channel_cell))
        self.filter_channels("")

    def filter_channels(self, query):
        rows, marks = [], {}
        for mem in self.session["memories"]:
            if mem.get("empty") or mem.get("broken"):
                continue
            values = channel_values(mem)
            if matches(query, *values):
                item = str(mem["number"])
                rows.append((item, values))
                original = self._channel_baseline.get(item, (None,) * len(CHANNEL_COLUMNS))
                for (column, *_), old, new in zip(CHANNEL_COLUMNS[1:], original[1:], values[1:]):
                    invalid = self._channel_invalid.get((item, column))
                    if invalid is not None or new != old:
                        marks[item, column] = (new if invalid is None else invalid, invalid is not None)
        self.channel_grid.fill(rows, marks)
        theme.empty_hint(self.channel_table, None if self.channel_table.get_children() else
                         ("Noben kanal ne ustreza iskanju." if query.strip() else "Postaja nima kanalov. Klikni »Dodaj kanal«."))

    def mark_channel_baseline(self):
        self._channel_baseline = {str(mem["number"]): channel_values(mem)
                                  for mem in self.session["memories"] if not mem["empty"] and not mem.get("broken")}

    def edit_channel_cell(self, item, column):
        mem = next(mem for mem in self.session["memories"] if str(mem["number"]) == item)
        features = self.session["features"]
        keys = [key for key, *_ in CHANNEL_COLUMNS]
        editable = [key for key in ("name", "freq", "tx", "tone", "mode")
                    if key not in mem["immutable"]]
        if not features["has_name"] and "name" in editable:
            editable.remove("name")
        if not features["tmodes"] and "tone" in editable:
            editable.remove("tone")
        if column not in editable:
            return
        grid = self.channel_grid
        tree, bounds = grid.location(item, column)
        if not bounds:
            return
        initial = self._channel_invalid.get((item, column), str(channel_values(mem)[keys.index(column)]))
        value = tk.StringVar(value=initial)
        editor = ttk.Entry(tree, textvariable=value, font=theme.FONTS["body"])
        x, y, width, height = bounds
        editor.place(x=max(0, x), y=y, width=width + min(0, x), height=height)
        editor.focus_set()
        editor.selection_range(0, "end")

        def finish(_event, move=0):
            text = value.get().strip()
            editor.destroy()
            if text != initial or (item, column) in self._channel_invalid:
                try:
                    fields = self.channel_cell_fields(mem, column, text)
                    result = radio.set_memory(self.sid, mem["number"], fields)
                    self._channel_undo.append((mem["number"], {key: mem[key] for key in fields}))
                    self._channel_invalid.pop((item, column), None)
                    self.refresh_channels()
                    if result["warnings"]:
                        self.status.set(" ".join(result["warnings"]))
                except ValueError as error:
                    self._channel_invalid[item, column] = text
                    self.filter_channels(self.channel_query.get())
                    messagebox.showerror("Popravi vrednost", str(error), parent=self.root)
                    tree.focus_set()
                    return "break"
            tree.focus_set()
            children = list(tree.get_children())
            if move and item in children:
                next_cell = children.index(item) * len(editable) + editable.index(column) + move
                row, index = divmod(next_cell, len(editable))
                if 0 <= row < len(children):
                    self.edit_channel_cell(children[row], editable[index])
            return "break"

        def cancel(_event):
            editor.destroy()
            tree.focus_set()
            return "break"

        editor.bind("<Return>", finish)
        editor.bind("<Tab>", lambda event: finish(event, 1))
        editor.bind("<Shift-Tab>", lambda event: finish(event, -1))
        editor.bind("<Escape>", cancel)
        editor.bind("<FocusOut>", lambda _event: editor.destroy())

    def channel_cell_fields(self, mem, column, text):
        features = self.session["features"]

        def frequency():
            value = hz(text)
            bands = features["bands"]
            if bands and not any(low <= value < high for low, high in bands):
                raise ValueError("Frekvenca je izven območja postaje. Vnesi frekvenco v podprtem pasu.")
            return value

        if column == "freq":
            return {"freq": frequency()}
        if column == "tx":
            if text.casefold() == "izklopljena":
                if "off" not in features["duplexes"]:
                    raise ValueError("Ta postaja ne podpira izklopa oddaje po kanalu.")
                return {"duplex": "off", "offset": 0}
            tx = frequency()
            offset = tx - mem["freq"]
            if not offset:
                return {"duplex": "", "offset": 0}
            duplex = "+" if offset > 0 else "-"
            if duplex in features["duplexes"]:
                return {"duplex": duplex, "offset": abs(offset)}
            if "split" in features["duplexes"]:
                return {"duplex": "split", "offset": tx}
            raise ValueError("Ta postaja ne podpira izbrane oddajne frekvence.")
        if column == "tone":
            return tone_fields(text, features)
        if column == "mode":
            text = text.upper()
            if text not in features["modes"]:
                raise ValueError("Izberi enega od načinov: " + ", ".join(features["modes"]) + ".")
        return {column: text}

    def undo_channel_cell(self):
        if self._channel_undo:
            number, values = self._channel_undo[-1]
            radio.set_memory(self.sid, number, values)
            self._channel_undo.pop()
            self.refresh_channels()
            self.status.set("Zadnja sprememba celice je razveljavljena.")
        return "break"

    def print_channels(self):
        if self._channel_invalid:
            raise ValueError("Popravi označene celice in nato znova klikni Natisni.")
        rows = [channel_values(mem)[:4] + (tone_text(mem),)
                for mem in self.session["memories"] if not mem.get("empty") and not mem.get("broken")]
        self.print_channel_rows(self.session["model"], rows)

    def print_dmr_channels(self):
        model = dmr.RADIOS[self.dmr_radio][0]
        rows = [(number, channel["name"], channel["rx"] or "", channel["tx"] or "",
                 kanali_pdf.printable_tones(channel["rx_tone"], channel["tx_tone"]))
                for number, channel in dmr_comparison(self.dmr_plug).items()]
        self.print_channel_rows(model, rows)

    def print_channel_rows(self, model, rows, parent=None):
        folder = Path.home() / "Documents" / "Radio-Postaje" / "Natisnjeno"
        name = radio.safe_filename(model)
        target = folder / f"{datetime.now():%Y-%m-%d %H%M%S-%f} {name}.pdf"

        def save_pdf(_job):
            folder.mkdir(parents=True, exist_ok=True)
            kanali_pdf.save(target, model, rows)

        def ready(_result):
            anchor = parent if parent and parent.winfo_exists() else self.root
            window, body, bar = theme.sheet(anchor, "Kanali so pripravljeni za tisk", size="520x185")
            ttk.Label(body, text=target.name, wraplength=480).pack(anchor="w")
            ttk.Button(bar, text="Odpri PDF", style="Accent.TButton",
                       command=lambda: self.invoke(lambda: os.startfile(target))).pack(side="right")
            if anchor is not self.root:
                window.bind("<Destroy>", lambda event: anchor.grab_set()
                            if event.widget is window and anchor.winfo_exists() else None)

        self.run("Pripravljam PDF za tisk", save_pdf, ready)

    def refresh_channels(self):
        self.session = radio.session_dict(radio.get_session(self.sid))
        self.filter_channels(self.channel_query.get())

    def selected_memory(self):
        selection = self.channel_table.selection()
        if not selection:
            raise ValueError("Najprej izberi kanal.")
        return next(mem for mem in self.session["memories"] if str(mem["number"]) == selection[0])

    def edit_selected(self):
        self.memory_dialog(self.selected_memory())

    def add_channel(self):
        feature = self.session["features"]
        mem = next((mem for mem in self.session["memories"] if mem.get("empty")
                    and feature["memory_min"] <= mem["number"] <= feature["memory_max"]), None)
        if mem is None:
            raise ValueError("V postaji ni prostega mesta za nov kanal.")
        self.memory_dialog(mem)

    def delete_channel(self):
        selected = self.selected_memory()
        if messagebox.askyesno("Izbris kanala", f'Izbrišem kanal {selected["number"]}?',
                               default="no", parent=self.root):
            radio.erase_memory(self.sid, selected["number"])
            for key in [key for key in self._channel_invalid if key[0] == str(selected["number"])]:
                del self._channel_invalid[key]
            self._channel_undo = [item for item in self._channel_undo if item[0] != selected["number"]]
            self.refresh_channels()

    def memory_dialog(self, mem):
        feature = self.session["features"]
        window = options_window(self.root, f'Kanal {mem["number"]}', "560x610")
        area = ttk.Frame(window, padding=18)
        area.pack(fill="both", expand=True)
        fields = {}

        def field(label, key, initial, choices=None, convert=str):
            if key in mem.get("immutable", []):
                return
            index = len(fields)
            ttk.Label(area, text=label).grid(row=index, column=0, sticky="w", padx=(0, 10), pady=2)
            value = tk.StringVar(value=initial)
            widget = (ttk.Combobox(area, textvariable=value, state="readonly", values=choices)
                      if choices else ttk.Entry(area, textvariable=value))
            widget.grid(row=index, column=1, sticky="ew", pady=2)
            fields[key] = value, convert, str(initial)

        if feature["has_name"]:
            field("Ime", "name", mem["name"])
        field("Sprejem v MHz", "freq", mhz(mem["freq"]) if mem["freq"] else "", convert=hz)
        duplex_labels = {"": "Ista kot sprejem", "off": "Oddaja izklopljena", "+": "Pozitivni odmik",
                         "-": "Negativni odmik", "split": "Posebna oddajna frekvenca"}
        pairs = {duplex_labels.get(value, value): value for value in feature["duplexes"]}
        if pairs:
            default_duplex = "off" if mem["empty"] and "off" in feature["duplexes"] else mem["duplex"]
            field("Oddaja", "duplex", duplex_labels.get(default_duplex, default_duplex),
                  list(pairs), pairs.__getitem__)
        if feature["has_offset"]:
            field("Odmik ali oddajna frekvenca (MHz)", "offset", mhz(mem["offset"]), convert=hz)
        if feature["modes"]:
            field("Način", "mode", mem["mode"] if mem["mode"] in feature["modes"] else feature["modes"][0],
                  feature["modes"])
        if feature["tmodes"]:
            modes = {"Brez tona": "", **{name: name for name in feature["tmodes"] if name}}
            field("Vrsta tona", "tmode", mem["tmode"] or "Brez tona", list(modes), modes.__getitem__)
            field("Oddajni CTCSS", "rtone", str(mem["rtone"]), feature["tones"], float)
        if feature["has_ctone"]:
            field("Sprejemni CTCSS", "ctone", str(mem["ctone"]), feature["tones"], float)
        if feature["has_dtcs"]:
            field("Oddajni DCS", "dtcs", str(mem["dtcs"]), feature["dtcs_codes"], int)
        if feature["has_rx_dtcs"]:
            field("Sprejemni DCS", "rx_dtcs", str(mem["rx_dtcs"]), feature["dtcs_codes"], int)
        if feature["has_dtcs_polarity"]:
            field("Polariteta DCS", "dtcs_polarity", mem["dtcs_polarity"], ["NN", "NR", "RN", "RR"])
        if feature["has_cross"] and feature["cross_modes"]:
            field("Kombinacija tonov", "cross_mode", mem["cross_mode"], feature["cross_modes"])
        if feature["power_levels"]:
            field("Moč", "power", mem["power"] or feature["power_levels"][0], feature["power_levels"])
        if feature["skips"]:
            field("Preskok pri iskanju", "skip", mem["skip"], feature["skips"])
        if feature["has_tuning_step"] and feature["tuning_steps"]:
            field("Korak (kHz)", "tuning_step", str(mem["tuning_step"]), feature["tuning_steps"], float)
        if feature["has_comment"]:
            field("Opomba", "comment", mem["comment"])

        def apply():
            try:
                changed = {key: convert(value.get()) for key, (value, convert, initial) in fields.items()
                           if value.get() != initial or (mem["empty"] and key in ("freq", "duplex"))}
                if changed:
                    result = radio.set_memory(self.sid, mem["number"], changed)
                    self.refresh_channels()
                    if result["warnings"]:
                        messagebox.showwarning("Opozorila gonilnika", "\n".join(result["warnings"]), parent=window)
                window.destroy()
            except Exception as error:
                messagebox.showerror("Kanala ni mogoče shraniti", str(error), parent=window)

        area.columnconfigure(1, weight=1)
        ttk.Button(area, text="Uporabi", style="Accent.TButton", command=apply).grid(
            row=len(fields), column=1, sticky="e", pady=(14, 0))
        window.bind("<Return>", lambda _event: apply())

    def save(self, choose=False):
        if self.dmr_plug is not None:
            return self.dmr_save(choose)
        if not self.sid:
            return False
        path = self.session["path"]
        if choose or not path:
            suffix = ".csv" if self.session["model_id"] == "Generic_CSV" or path.endswith(".csv") else ".img"
            path = filedialog.asksaveasfilename(
                parent=self.root, defaultextension=suffix,
                filetypes=[("Datoteka postaje", "*" + suffix)],
                initialfile=self.session["name"] or radio.safe_filename(self.session["model"]))
        if not path:
            return False
        result = radio.save(self.sid, path)
        if self.page == "channels":
            self.session = radio.session_dict(radio.get_session(self.sid))
            self.show("channels", True)
        else:
            self.session.update(path=result["path"], name=result["name"], dirty=False)
        self.status.set(f'Shranjeno: {result["path"]}')
        return True

    def export_channels(self):
        target = filedialog.asksaveasfilename(parent=self.root, defaultextension=".csv",
                                              filetypes=[("CHIRP CSV", "*.csv")])
        if target:
            self.run("Izvoz kanalov", lambda _job: radio.export_csv(self.sid, target),
                     lambda result: self.status.set(f'Izvoženih kanalov: {result["count"]}'))

    def import_channels(self):
        source = filedialog.askopenfilename(parent=self.root, filetypes=[("Kanali CHIRP", "*.img *.csv")])
        if not source:
            return

        def finish(result):
            self.refresh_channels()
            skipped = result["skipped"]
            detail = "\n".join(f'{item["number"]}: {item["reason"]}' for item in skipped[:10])
            messagebox.showinfo("Uvoz kanalov", f'Uvoženo: {len(result["added"])}\n'
                                f'Preskočeno: {len(skipped)}\n{detail}', parent=self.root)

        self.run("Uvoz v prosta mesta", lambda _job: radio.import_channels(self.sid, source), finish)

    def save_common_channels(self):
        source = paths.app_data_dir() / "Skupni kanali.csv"
        if source.exists() and not messagebox.askyesno(
                "Skupni seznam kanalov", "Sedanji skupni seznam zamenjam z odprtimi kanali?",
                default="no", parent=self.root):
            return
        sid = self.sid

        def save(_job):
            with tempfile.TemporaryDirectory(dir=source.parent) as folder:
                draft = Path(folder) / source.name
                result = radio.export_csv(sid, str(draft))
                if not result["count"]:
                    raise ValueError("Odprta postaja nima kanalov. Izberi datoteko s kanali.")
                draft.replace(source)
                return result["count"]

        self.run("Shranjujem skupni seznam", save, lambda count: self.status.set(f"Skupni seznam: {count} kanalov"))

    def send_common_channels(self):
        source = paths.app_data_dir() / "Skupni kanali.csv"
        if not source.is_file():
            raise ValueError("Najprej izberi »Uporabi kot skupni seznam« pri odprtih analognih kanalih.")
        if not messagebox.askokcancel("Pošlji skupni seznam", "Priklopi in prižgi ciljne postaje. Preberem jih in "
                                     "za vsako pokažem, katere kanale lahko dodaš.", parent=self.root):
            return
        last = paths.load_config().get("last_model", "")
        last = last if ":" not in last else None

        def read(job):
            plans = vse.job_read_all(job, last)
            for row in plans:
                if row.get("kind") != "chirp":
                    continue
                session = radio.open_file(row["backup"])
                try:
                    old_image = radio._raw_image(session.radio)
                    result = radio.import_channels(session.id, str(source), keep_exact=True)
                    row.update(result, old_image=old_image, new_image=radio._raw_image(session.radio))
                finally:
                    radio.close_session(session.id)
            return plans

        def ready(plans):
            window, body, bar = theme.sheet(self.root, "Skupni seznam kanalov", "Izberi postajo in odpri njen čarovnik. "
                                            "Kanali se dodajo na prosta mesta.", size="800x550")
            grid = table(body, (("target", "Postaja", 240), ("add", "Pripravljenih", 105),
                                ("skipped", "Preskočenih", 110), ("status", "Opomba", 270)))
            for index, row in enumerate(plans):
                detail = row.get("error", "") or ("" if "added" in row else "Uvoz v ta model še ni podprt.")
                grid.insert("", "end", iid=str(index), values=(
                    f'{row.get("label") or row.get("model", "Postaja")} · {row["port"]}',
                    len(row.get("added", [])), len(row.get("skipped", [])), detail))
            theme.stripe(grid)

            def choose():
                if not grid.selection():
                    raise ValueError("Izberi ciljno postajo.")
                row = plans[int(grid.selection()[0])]
                if "added" not in row:
                    raise ValueError("Za to postajo še ni pripravljenih kanalov.")
                dialog, content, footer = theme.sheet(window, "Predogled uvoza", row.get("model", "Postaja"))
                skipped = [("delete", item["number"], item["name"], item["reason"]) for item in row["skipped"]]
                self.show_differences(content, skipped, "Vse kanale je mogoče dodati.")

                def continue_to_write():
                    dialog.destroy()
                    window.destroy()
                    self.write_common_channels(row, source, plans, ready)

                button = ttk.Button(footer, text="Odpri čarovnik zapisa", style="Accent.TButton",
                                    command=lambda: self.invoke(continue_to_write))
                button.pack(side="right")
                if not row["added"] or row.get("sent"):
                    button.state(["disabled"])

            ttk.Button(bar, text="Preglej izbrano postajo", style="Accent.TButton",
                       command=lambda: self.invoke(choose)).pack(side="right")

        self.run("Branje ciljnih postaj", read, ready, ring=True)

    def write_common_channels(self, row, source, plans, reopen):
        def prepare(job):
            session = radio.open_file(row["backup"])
            try:
                result = radio.import_channels(session.id, str(source), keep_exact=True)
                check = radio.job_preview_upload(job, session.id, row["port"])
                if (check["old_image"] != row["old_image"] or check["new_image"] != row["new_image"] or
                        result["added"] != row["added"]):
                    raise ValueError("Postaja ali skupni seznam se je spremenil. Ponovi pregled.")
                return session.id, check
            except BaseException:
                radio.close_session(session.id)
                raise

        def confirm(result):
            sid, preview = result
            before, after = map(analog_comparison, (preview["before"], preview["after"]))
            def operation(job):
                try:
                    return radio.job_upload(job, sid, row["port"], True, verify_after=True, preview=preview)
                finally:
                    radio.close_session(sid)

            def done(result):
                row["sent"] = True
                row["error"] = "Zapisano in preverjeno"
                dialog = self.success("Zapisano in preverjeno", f'Kopija: {Path(result["backup"]).name}')
                dialog.bind("<Destroy>", lambda event: self.root.after_idle(lambda: reopen(plans))
                            if event.widget is dialog else None)

            def cancel():
                radio.close_session(sid)
                self.root.after_idle(lambda: reopen(plans))

            self.review_write(row["model"], list(razlike.channels(before, after)), operation,
                              backup_progress=46, on_success=done, warnings=list(razlike.warnings(after)),
                              on_cancel=cancel)

        self.run("Preverjam ciljno postajo", prepare, confirm)

    def settings(self):
        self.run("Branje nastavitev", lambda _job: radio.get_settings(self.sid), self.settings_dialog)

    def settings_dialog(self, groups):
        if not groups:
            messagebox.showinfo(APP_NAME, "Gonilnik te postaje nima ločenih nastavitev.", parent=self.root)
            return
        window = options_window(self.root, "Nastavitve postaje", "670x610")
        body = ttk.Frame(window, padding=14)
        body.pack(fill="both", expand=True)
        scroll = ttk.Scrollbar(body)
        tree = ttk.Treeview(body, columns=("value",), yscrollcommand=scroll.set)
        scroll.configure(command=tree.yview)
        scroll.pack(side="right", fill="y")
        tree.heading("#0", text="Nastavitev")
        tree.heading("value", text="Vrednost")
        tree.column("#0", width=365)
        tree.column("value", width=205)
        tree.pack(fill="both", expand=True)
        values = {}

        def add_nodes(parent, nodes):
            for node in nodes:
                if node["type"] == "group":
                    add_nodes(tree.insert(parent, "end", text=node["name"], open=not parent), node["children"])
                    continue
                for index, value in enumerate(node["values"]):
                    label = node["name"] if len(node["values"]) == 1 else f'{node["name"]} [{index + 1}]'
                    key = tree.insert(parent, "end", text=label, values=(value["value"],))
                    values[key] = (node, index, value)

        def edit(_event=None):
            selected = tree.focus()
            if selected not in values:
                return
            node, index, value = values[selected]
            if not value["mutable"] or not value["initialized"] or value["kind"] == "other":
                return
            editor = options_window(window, node["name"], "460x245")
            panel = ttk.Frame(editor, padding=15)
            panel.pack(fill="both", expand=True)
            text = node.get("warning") or node.get("doc") or node["name"]
            ttk.Label(panel, text=text, wraplength=415).pack(anchor="w", pady=(0, 10))
            state = tk.StringVar(value=value["value"])
            kind = value["kind"]
            if kind in ("list", "bool"):
                allowed = value.get("options", ["Da", "Ne"])
                if kind == "bool":
                    state.set("Da" if value["value"] else "Ne")
                widget = ttk.Combobox(panel, values=allowed, state="readonly", textvariable=state)
            else:
                widget = ttk.Entry(panel, textvariable=state)
            widget.pack(fill="x")
            widget.focus_set()

            def apply():
                try:
                    replacement = state.get()
                    if kind == "bool":
                        replacement = replacement == "Da"
                    elif kind == "int":
                        replacement = int(replacement)
                    elif kind == "float":
                        replacement = float(replacement.replace(",", "."))
                    radio.set_settings(self.sid, [{"path": node["path"], "index": index, "value": replacement}])
                    value["value"] = replacement
                    tree.set(selected, "value", replacement)
                    editor.destroy()
                    window.grab_set()
                    self.status.set("Nastavitev je pripravljena za shranjevanje")
                except Exception as error:
                    messagebox.showerror("Nastavitve", str(error), parent=editor)

            editor.bind("<Destroy>", lambda event: window.grab_set() if event.widget is editor
                        and window.winfo_exists() else None)
            ttk.Button(panel, text="Uporabi", command=apply).pack(anchor="e", pady=(12, 0))

        add_nodes("", groups)
        tree.bind("<Double-1>", edit)
        tree.bind("<Return>", edit)

    def clone_channel_profile(self):
        if not self.session or self.session["origin"] != "radio":
            raise ValueError("Najprej preberi izvorno postajo in nato izberi Kloniraj.")
        name = self.session["model"]
        if messagebox.askokcancel("Kloniraj na drugo postajo",
                                  f"Odklopi izvorno postajo. Priklopi in prižgi drugo postajo istega modela ({name}). "
                                  "Klikni V redu, ko je druga postaja pripravljena.", parent=self.root):
            self.upload()

    def upload(self):
        if self._channel_invalid:
            raise ValueError("Popravi označene celice in nato znova klikni Zapiši v postajo.")
        if not any(model["id"] == self.session["model_id"] for model in self.models):
            raise ValueError("To je datoteka za uvoz. Najprej preberi konkretno postajo in uvozi kanale vanjo.")
        ports = [port["device"] for port in radio.list_ports() if port["likely"]]
        if not ports:
            raise ValueError("Priklopi programski USB kabel.")
        model = self.session["model"]
        sid = self.sid
        window = options_window(self.root, "Zapis v postajo", "575x470")
        area = ttk.Frame(window, padding=20)
        area.pack(fill="both", expand=True)
        ttk.Label(area, text=f"Zapis v postajo {model}", style="Sub.TLabel").pack(anchor="w")
        ttk.Label(area, text="Zapis prepiše kanale v postaji. Prej jih preberem in shranim kot varnostno kopijo.",
                  wraplength=640).pack(anchor="w", pady=(8, 12))
        prompt = radio.model_prompts(self.session["model_id"])["pre_upload"]
        steps = UPLOAD_STEPS if not prompt or "turn radio off" in prompt.casefold() else None
        for number, text in enumerate(steps or (), 1):
            theme.StepRow(area, number, text, background=theme.PAGE).pack(fill="x", pady=3)
        if prompt and not steps:  # posebno navodilo gonilnika (angl.), ki ga ne poznamo vnaprej
            ttk.Label(area, text=prompt, wraplength=640, style="Muted.TLabel").pack(anchor="w", pady=(0, 9))
        ttk.Label(area, text="Kabel:").pack(anchor="w", pady=(12, 2))
        port = ttk.Combobox(area, values=ports, state="readonly")
        port.pack(fill="x")
        if len(ports) == 1:
            port.set(ports[0])
        checked = tk.BooleanVar()
        ttk.Checkbutton(area, variable=checked, text=f"Preveril sem: postaja je {model}.").pack(
            anchor="w", pady=(8, 8))

        def start():
            chosen = port.get()
            if not checked.get() or chosen not in {item["device"] for item in radio.list_ports()}:
                messagebox.showwarning(APP_NAME, "Izberi priklopljen kabel in potrdi točen model.", parent=window)
                return
            window.destroy()

            def preview_ready(preview):
                old = analog_comparison(preview["before"])
                new = analog_comparison(preview["after"])
                changes = list(razlike.channels(old, new))
                if preview["old_image"] != preview["new_image"] and not changes:
                    changes.append(("change", "", "", "Razlikujejo se druge nastavitve postaje."))
                self.review_write(model, changes, lambda job: radio.job_upload(
                    job, sid, chosen, True, verify_after=True, preview=preview),
                    backup_progress=46, on_success=self.channel_write_done,
                    warnings=list(razlike.warnings(new)))

            self.run("Branje postaje za pregled razlik",
                     lambda job: radio.job_preview_upload(job, sid, chosen), preview_ready, cancel_read=True)

        ttk.Button(area, text="Preberi in primerjaj", command=start, style="Accent.TButton").pack(anchor="e")

    def show_differences(self, parent, changes, empty):
        area = ttk.Frame(parent)
        area.pack(fill="both", expand=True)
        scroll = ttk.Scrollbar(area)
        scroll.pack(side="right", fill="y")
        notes = tk.Text(area, wrap="word", height=5, padx=10, pady=10, font=theme.FONTS["body"],
                        yscrollcommand=scroll.set)
        notes.tag_configure("add", background=theme.SUCCESS_SOFT)
        notes.tag_configure("delete", foreground=theme.DANGER)
        notes.tag_configure("change", background=theme.WARNING_SOFT)
        scroll.configure(command=notes.yview)
        notes.pack(fill="both", expand=True)
        for kind, number, name, text in changes:
            if isinstance(number, tuple):
                number = f"{number[0]} (cona {number[1]})"
            title = f"Kanal {number} {name}".strip() if number != "" else name
            notes.insert("end", (f"{title}: " if title else "") + text + "\n", kind)
        if not changes:
            notes.insert("end", empty)
        notes.configure(state="disabled")

    def review_write(self, model, changes, operation, *, backup_progress, on_success, warnings=(), on_cancel=None):
        window, body, bar = theme.sheet(self.root, "Zapis v postajo", model)
        accepted = False
        if on_cancel:
            window.bind("<Destroy>", lambda event: on_cancel() if event.widget is window and not accepted else None)
        theme.StepRow(body, 1, "To se bo spremenilo", background=theme.PAGE).pack(fill="x", pady=(0, 8))
        items = [*changes, *(("change", "", title, text) for title, text in warnings)]
        if warnings:
            items.insert(len(changes), ("change", "", "Preveri pred zapisom", f"Opozorila ({len(warnings)})"))
        self.show_differences(body, items, "Kanali in prebrane nastavitve se ujemajo.")
        theme.StepRow(body, 2, "Kopija trenutne postaje", background=theme.PAGE).pack(fill="x", pady=(8, 0))
        theme.StepRow(body, 3, "Zapisujem in preverjam", background=theme.PAGE).pack(fill="x")

        def start():
            nonlocal accepted
            accepted = True
            window.destroy()
            progress_window, content, _bar = theme.sheet(
                self.root, "Zapis v postajo", RADIO_WARNING, size="560x310", cancellable=False)
            theme.StepRow(content, 1, "To se bo spremenilo", done=True, background=theme.PAGE).pack(fill="x")
            checks = ttk.Frame(content)
            checks.pack(fill="x")
            theme.StepRow(checks, 2, "Kopija trenutne postaje", background=theme.PAGE).pack(fill="x")
            theme.StepRow(content, 3, "Zapisujem in preverjam", background=theme.PAGE).pack(fill="x")
            message = tk.StringVar()
            meter = ttk.Progressbar(content, maximum=100, mode="determinate")
            meter.pack(fill="x", pady=(10, 4))
            ttk.Label(content, textvariable=message, wraplength=560).pack(anchor="w")
            checked = False
            timer = None

            def update():
                nonlocal checked, timer
                timer = None
                job = self.job
                if job:
                    meter["value"] = job.progress
                    message.set(job.message)
                    if not checked and job.progress >= backup_progress:
                        checked = True
                        checks.winfo_children()[0].destroy()
                        theme.StepRow(checks, 2, "Kopija trenutne postaje", done=True,
                                      background=theme.PAGE).pack(fill="x")
                    timer = progress_window.after(80, update)

            def close_progress():
                if timer is not None:
                    progress_window.after_cancel(timer)
                progress_window.destroy()

            def finished(result):
                close_progress()
                on_success(result)

            def failed(error):
                close_progress()
                error_window, content, bar = theme.sheet(self.root, "Zapis ni uspel", cancellable=False)
                details = ttk.Frame(content)
                details.pack(fill="both", expand=True)
                scrollbar = ttk.Scrollbar(details)
                scrollbar.pack(side="right", fill="y")
                report = tk.Text(details, wrap="word", height=10, padx=10, pady=10,
                                 font=theme.FONTS["body"], yscrollcommand=scrollbar.set)
                scrollbar.configure(command=report.yview)
                report.insert("1.0", str(error))
                report.configure(state="disabled")
                report.pack(side="left", fill="both", expand=True)

                def copy_error():
                    self.root.clipboard_clear()
                    self.root.clipboard_append(str(error))
                    self.status.set("Podrobnosti napake kopirane")

                ttk.Button(bar, text="V redu", command=error_window.destroy).pack(side="right")
                ttk.Button(bar, text="Kopiraj napako", command=copy_error).pack(side="right", padx=(0, 8))
                error_window.protocol("WM_DELETE_WINDOW", error_window.destroy)
                error_window.bind("<Escape>", lambda _event: error_window.destroy())

            self.run("Varnostna kopija in zapis", operation, finished, failed=failed, ring=True)
            update()

        confirm = ttk.Button(bar, text="Da, zapiši", style="Danger.TButton", command=start)
        confirm.pack(side="right")
        if not changes:
            confirm.state(["disabled"])
        return window

    def channel_write_done(self, result):
        if self.sid:
            self.mark_channel_baseline()
            if self.page == "channels":
                self.filter_channels(self.channel_query.get())
        self.success("Zapisano in preverjeno", f'Kopija prejšnje vsebine:\n{Path(result["backup"]).name}',
                     f'Zapis preverjen · Kopija: {result["backup"]}')

    def files(self):
        self.heading("Moje datoteke", "Poišči shranjeno postajo po imenu, osebi ali modelu.")
        footer = ttk.Frame(self.area)
        footer.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Button(footer, text="Primerjaj z zdajšnjo …",
                   command=lambda: self.invoke(self.compare_selected_file)).pack(side="left")
        ttk.Button(footer, text="Vrni v postajo …",
                   command=lambda: self.invoke(self.restore_selected_file)).pack(side="left", padx=8)
        ttk.Button(footer, text="Odpri", style="Accent.TButton",
                   command=lambda: self.invoke(self.open_selected_file)).pack(side="right")
        controls(self.area,
                 ("Izberi mapo …", lambda: self.invoke(self.choose_folder)),
                 ("Odpri datoteko …", lambda: self.invoke(self.open_dialog)),
                 ("Varnostne kopije", lambda: self.invoke(self.reload_files)))
        self.file_query = self.find(self.area, "Poišči datoteko", self.filter_files)
        filter_row = ttk.Frame(self.area)
        filter_row.pack(fill="x", pady=(0, 10))
        ttk.Label(filter_row, text="Model postaje").pack(side="left", padx=(0, 8))
        self.file_model = ttk.Combobox(filter_row, state="readonly", values=("Vse postaje",))
        self.file_model.current(0)
        self.file_model.pack(side="left", fill="x", expand=True)
        self.file_model.bind("<<ComboboxSelected>>", lambda _event: self.filter_files(self.file_query.get()))
        self.file_table = table(self.area, (("name", "Datoteka", 345), ("model", "Model", 210),
                                            ("ext", "Vrsta", 95)))
        self.file_table.bind("<Double-1>", lambda _event: self.invoke(self.open_selected_file))
        self.files_index = {}
        self.reload_files(backups=False)

    def choose_folder(self):
        folder = filedialog.askdirectory(parent=self.root)
        if folder:
            paths.update_config(library_dir=folder)
            self.reload_files(backups=False)

    def reload_files(self, backups=True):
        def scan(_job):
            if backups:
                return library.list_backups()
            data = library.scan()
            if data["exists"]:
                return data["items"]
            return []

        def show_rows(items):
            self.files_index = {str(n): item for n, item in enumerate(items)}
            models = tuple(sorted({item["model"] for item in items if item["model"]}))
            selected = self.file_model.get()
            self.file_model.configure(values=("Vse postaje", *models))
            self.file_model.set(selected if selected in models else "Vse postaje")
            self.filter_files(self.file_query.get())
            self.status.set(f"Datotek: {len(items)}")

        self.run("Pregled varnostnih kopij" if backups else "Pregled mape postaj", scan, show_rows)

    def filter_files(self, query):
        self.file_table.delete(*self.file_table.get_children())
        model = self.file_model.get()
        for key, item in self.files_index.items():
            if model != "Vse postaje" and item["model"] != model:
                continue
            if matches(query, item["name"], item["model"], item.get("person", ""), item.get("ext", "")):
                self.file_table.insert("", "end", iid=key, values=(
                    item["name"], item["model"], Path(item["path"]).suffix))
        theme.stripe(self.file_table)
        theme.empty_hint(self.file_table, None if self.file_table.get_children() else (
            "Nobena datoteka ne ustreza iskanju." if query.strip() else
            "V tej mapi ni shranjenih postaj.\nKlikni »Izberi mapo …« ali »Varnostne kopije«."))

    def open_selected_file(self):
        self.open_radio(self.selected_file()["path"])

    def selected_file(self):
        if not self.file_table.selection():
            raise ValueError("Izberi datoteko iz tabele.")
        return self.files_index[self.file_table.selection()[0]]

    def file_channels(self, path):
        info = library.classify(path)
        if info["kind"] == "chirp":
            session = radio.open_file(str(path))
            try:
                model = radio.session_dict(session, with_memories=False)["model_id"]
                return model, analog_comparison(radio.list_memories(session.radio))
            finally:
                radio.close_session(session.id)
        if info["kind"] == "abbree":
            return "abbree:abbree880", abbree_comparison(abbree.open_profile(path))
        if info["kind"] in ("dm32-backup", "dm32"):
            blocks = (dm32uv.load_backup(path)[1] if info["kind"] == "dm32-backup"
                      else dm32uv.cps_blocks(path.read_bytes()))
            return "dmr:dm32uv", dm32_comparison(blocks)
        if info["kind"] == "qdmr":
            model = next((key for key in dmr.RADIOS if path.stem.startswith(key + "_")), None)
            return "dmr:" + (model or ""), dmr_comparison(dmr.Codeplug(path))
        raise ValueError("Ta datoteka ni podprta za primerjavo kanalov. Izberi kopijo postaje.")

    def compare_selected_file(self):
        path = Path(self.selected_file()["path"])
        window, body, bar = theme.sheet(self.root, "Primerjaj kanale", path.name, size="560x255")
        ttk.Label(body, text="Izberi, s čim naj primerjam označeno kopijo.").pack(anchor="w")

        def display(current_name, before, after, *, different_models=False):
            dialog, contents, _footer = theme.sheet(self.root, "Razlike v kanalih", f"{current_name} → {path.name}")
            if different_models:
                self.show_differences(contents, list(razlike.fm_pairs(before, after)),
                                      "V kopijah ni parov FM z ujemanjem frekvenc v obe smeri.")
            else:
                self.show_differences(contents, list(razlike.channels(before, after)), "Kanali se ujemajo.")
            return dialog

        def other_file():
            chosen = filedialog.askopenfilename(parent=window, filetypes=RADIO_FILES)
            if not chosen:
                return
            window.destroy()

            def compare(_job):
                target, before = self.file_channels(Path(chosen))
                model, after = self.file_channels(path)
                return before, after, target != model

            self.run("Primerjam datoteki", compare, lambda result: display(
                Path(chosen).name, *result[:2], different_models=result[2]))

        def current():
            window.destroy()

            def loaded(result):
                model, after = result
                if model == "dmr:dm32uv":
                    port = self.current_port()
                    self.run("Branje DM-32UV za primerjavo", lambda job: vse.detect(job, port, None, dm32_only=True),
                             lambda row: display("Priklopljena DM-32UV", dm32_comparison(row["blocks"]), after))
                elif model.startswith("dmr:"):
                    key = model[4:] or self.choose_dmr_radio()
                    if not key:
                        return
                    if key == "dm32uv":
                        raise ValueError("Izberi datoteko .dm32 ali .data za DM-32UV.")
                    def read_dmr(job):
                        if key == "dm1701":
                            raw, _report = dmr_usb.backup_with_active_driver(job)
                            file = dmr.decode_file(raw, key)
                            dmr.verify(file, key)
                            return file
                        return dmr.read_radio(key, dmr.serial_port(key))
                    self.run("Branje postaje za primerjavo", read_dmr,
                             lambda file: display(dmr.RADIOS[key][0], dmr_comparison(dmr.Codeplug(file)), after))
                elif model == "abbree:abbree880":
                    self.with_winusb(kabel.ABBREE_USB, lambda: self.run(
                        "Branje Abbree za primerjavo", lambda job: abbree.read_radio(),
                        lambda profile: display("Priklopljena Abbree", abbree_comparison(profile), after)))
                else:
                    port = self.current_port()

                    def read(job):
                        session = radio.open_file(str(path))
                        try:
                            return radio.job_preview_upload(job, session.id, port)
                        finally:
                            radio.close_session(session.id)

                    self.run("Branje postaje za primerjavo", read,
                             lambda saved: display("Priklopljena postaja", analog_comparison(saved["before"]), after))

            self.run("Odpiranje kopije za primerjavo", lambda _job: self.file_channels(path), loaded)

        ttk.Button(bar, text="Druga kopija …", command=lambda: self.invoke(other_file)).pack(side="right")
        ttk.Button(bar, text="Priklopljena postaja", style="Accent.TButton",
                   command=lambda: self.invoke(current)).pack(side="right", padx=8)

    def restore_selected_file(self):
        selected = self.selected_file()
        if selected["kind"] in ("dm32", "dm32-backup", "dm1701-backup"):
            raise ValueError("Za vrnitev te kopije uporabi uradni program postaje po postopku v predaji.")
        if not self.can_leave():
            return
        path = Path(selected["path"])
        if selected["kind"] == "chirp":
            def restore(session):
                session.path = None
                self.load_session(session.id, f"Kopija za vrnitev: {path.name}")
                self.upload()

            self.run("Odpiranje kopije za vrnitev", lambda _job: radio.open_file(str(path)), restore)
        elif selected["kind"] == "qdmr":
            key = next((key for key in dmr.RADIOS if path.stem.startswith(key + "_")), None)
            key = key or self.choose_dmr_radio()
            if key:
                self.open_dmr(path, key)
                self.dmr_upload()
        elif selected["kind"] == "abbree":
            def preview(job):
                desired = abbree.open_profile(path)
                current = abbree.read_radio(progress=lambda value: job.set_progress(value, "Berem Abbree …"))
                return current, desired

            def ready(result):
                current, desired = result
                old, new = abbree_comparison(current), abbree_comparison(desired)
                changes = list(razlike.channels(old, new))
                before, after = abbree._records(current), abbree._records(desired)
                if any(before.get(kind) != after.get(kind)
                       for kind in (before.keys() | after.keys()) - {abbree.RECORD_CHANNEL}):
                    changes.append(("change", "", "", "Razlikujejo se tudi druge nastavitve postaje."))
                self.review_write("Abbree PD880UV", changes, lambda job: abbree.write_channels(
                    current, {}, desired_profile=desired, restore_on_failure=True,
                    progress=lambda value: job.set_progress(value, "Zapisujem v Abbree …")),
                    backup_progress=5, on_success=lambda saved: self.success(
                        "Zapisano in preverjeno", f'Kopija: {Path(saved["previous_backup"]).name}'))

            self.with_winusb(kabel.ABBREE_USB, lambda: self.run("Preverjam Abbree pred vrnitvijo", preview, ready))
        else:
            raise ValueError("Za vrnitev izberi varnostno kopijo .img, .yaml ali .abbree.")

    def preview_csv(self, file):
        with open(file, encoding="utf-8-sig", errors="replace", newline="") as stream:
            reader = csv.reader(stream)
            header = next(reader, [])[:35]
            if not header:
                raise ValueError("Datoteka CSV je prazna.")
            from itertools import islice
            rows = list(islice(reader, 1000))
        window = options_window(self.root, f"Predogled · {Path(file).name}", "910x575")
        area = ttk.Frame(window, padding=12)
        area.pack(fill="both", expand=True)
        ttk.Label(area, text=f"Prikazane vrstice: {len(rows)} (do 1000)").pack(anchor="w", pady=(0, 8))
        horizontal = ttk.Scrollbar(area, orient="horizontal")
        horizontal.pack(side="bottom", fill="x")
        grid = table(area, tuple((str(i), label, 124) for i, label in enumerate(header)))
        horizontal.configure(command=grid.xview)
        grid.configure(xscrollcommand=horizontal.set)
        for row in rows:
            grid.insert("", "end", values=row[:len(header)])

    def packages(self):
        self.heading("Skladišče", "Poišči paket po modelu. Datoteka se preveri s SHA-256, preden jo shraniš.")
        controls(self.area, ("Shrani preverjen paket …", lambda: self.invoke(self.save_package)))
        self.find(self.area, "Poišči model ali paket", self.filter_packages)
        self.package_table = table(self.area, (("title", "Paket", 500), ("kind", "Vrsta", 108),
                                               ("version", "Različica", 120)))
        self.package_table.bind("<Double-1>", lambda _event: self.invoke(self.save_package))
        self.filter_packages("")

    def filter_packages(self, query):
        self.package_table.delete(*self.package_table.get_children())
        labels = {"prirocnik": "Priročnik", "gonilnik": "Gonilnik", "firmware": "Firmware",
                  "program": "Program", "orodje": "Orodje"}
        for item in self.entries:
            if matches(query, item["naslov"], item["id"], item["verzija"], *item["postaje"]):
                self.package_table.insert("", "end", iid=item["id"],
                                          values=(item["naslov"], labels.get(item["vrsta"], item["vrsta"]),
                                                  item["verzija"]))
        theme.stripe(self.package_table)

    def save_package(self):
        selected = self.package_table.selection()
        if not selected:
            raise ValueError("Izberi paket iz tabele.")
        item = next(candidate for candidate in self.entries if candidate["id"] == selected[0])
        name = Path(item["datoteka"]).name
        ext = Path(name).suffix
        target = filedialog.asksaveasfilename(parent=self.root, defaultextension=ext, initialfile=name,
                                              filetypes=[(ext.upper().lstrip("."), "*" + ext)])
        if target:
            if Path(target).suffix.lower() != ext.lower():
                raise ValueError(f"Ohrani končnico datoteke {ext}.")
            destination = Path(target)
            self.run("Pridobivanje in preverjanje paketa",
                     lambda _job: warehouse.acquire(item, destination),
                     lambda _result: self.status.set(f"Preverjeno in shranjeno: {target}"))

    def dmr(self):
        self.heading("Firmware in DMR", "Nalaganje firmwara in orodja za DMR postaje.")
        page = theme.ScrollFrame(self.area)
        page.pack(fill="both", expand=True)
        body = page.inner
        self.firmware_card(body, "Quansheng UV-K5 / K5(8) / K6",
                           "Izberi model in preverjeno različico iz skladišča.", self.flash_uvk5, "Izberi firmware …")
        self.firmware_card(body, "Baofeng DM-1701 · posodobitev",
                           "Vgrajena priprava in preverjanje; zapis zahteva podprto USB povezavo in potrjeno kopijo.",
                           self.flash_dm1701, "Izberi firmware …")
        self.firmware_card(body, "DM-1701 · uradna možnost",
                           "Ločen uradni OpenGD77 CPS (ročno, brez zamenjave gonilnika).",
                           self.open_official_dm1701, "Odpri uradni nalagalnik …")
        self.firmware_card(body, "Baofeng · tovarniški firmware",
                           "DM-32UV, UV-25 Plus z GPS in DM-1701 Radioddity.",
                           self.prepare_baofeng_firmware, "Izberi postajo …")
        controls(body, ("Preveri USB / DFU", lambda: self.invoke(self.scan_dmr_usb)),
                 ("Preberi kopijo DM-1701 …", lambda: self.invoke(self.backup_dmr_usb)),
                 ("Servisna kopija DM-1701 …", lambda: self.invoke(self.prepare_dm1701_service)))
        controls(body, ("Polna kopija OpenGD77", lambda: self.invoke(self.backup_opengd77)),
                 ("Prenesi kanale v OpenGD77 …", lambda: self.invoke(self.migrate_dm1701_channels)),
                 ("Odpri izbrani CPS", lambda: self.invoke(self.open_selected_cps)))
        self.dmr_table = table(body, (("name", "Uradni programi (samo rezerva v sili)", 380), ("state", "Stanje", 205)))
        self.dmr_table.bind("<Double-1>", lambda _event: self.invoke(self.open_selected_cps))

        def fill(rows):
            for row in rows:
                if row["id"] == "chirp":
                    continue
                if row["installed"]:
                    state = "Nameščen" + (f' · {row["version"]}' if row["version"] else "")
                elif row["can_install"]:
                    state = "Namestim iz skladišča"
                else:
                    state = "Ni nameščen"
                self.dmr_table.insert("", "end", iid=row["id"], values=(row["name"], state))

        self.run("Iskanje nameščenih CPS", lambda _job: programs.list_programs(True), fill)

    def firmware_card(self, parent, title, description, action, button="Naloži firmware …"):
        outer, card = theme.card(parent, padding=14)
        outer.pack(fill="x", pady=(0, 14))
        theme.icon_label(card, "download", big=True).pack(side="left")
        text = tk.Frame(card, background=theme.SURFACE)
        text.pack(side="left", padx=14, fill="x", expand=True)
        tk.Label(text, text=title, font=theme.FONTS["card_title"],
                 background=theme.SURFACE, anchor="w").pack(fill="x")
        tk.Label(text, text=description,
                 font=theme.FONTS["small"], foreground=theme.MUTED, background=theme.SURFACE,
                 anchor="w").pack(fill="x")
        ttk.Button(card, text=button, style="Accent.TButton",
                   command=lambda: self.invoke(action)).pack(side="right")

    def prepare_baofeng_firmware(self, initial_model=""):
        window, body, footer = theme.sheet(self.root, "Tovarniški firmware Baofeng",
                                         "Izberi točen model z nalepke na postaji.", "580x370")
        model = tk.StringVar(value=initial_model)
        picker = ttk.Combobox(body, textvariable=model, values=tuple(baofeng_firmware.PACKAGES), state="readonly")
        picker.pack(fill="x")
        instructions = tk.StringVar()
        ttk.Label(body, textvariable=instructions, wraplength=500, justify="left").pack(anchor="w", pady=12)

        def ready(folder):
            dialog, area, buttons = theme.sheet(self.root, "Paket je pripravljen",
                                                baofeng_firmware.INSTRUCTIONS[selected], "580x365")
            for path in sorted(folder.iterdir()):
                ttk.Label(area, text=path.name, wraplength=500).pack(anchor="w")
            guide = next((path for path in folder.iterdir() if path.suffix.casefold() in {".pdf", ".docx"}), None)
            tool = next(path for path in folder.iterdir() if path.suffix.casefold() == ".exe")
            actions = ttk.Frame(area)
            actions.pack(fill="x", pady=(12, 0))
            if guide is not None:
                ttk.Button(actions, text="Odpri navodila",
                           command=lambda: self.invoke(lambda: os.startfile(guide))).pack(side="left")
            ttk.Button(actions, text="Odpri mapo",
                       command=lambda: self.invoke(lambda: os.startfile(folder))).pack(side="left", padx=8)
            tool_label = {
                "DM-32UV": "Odpri namestitev CPS 1.60 …",
                baofeng_firmware.DM1701_STOCK_MODEL: "Odpri namestitev nalagalnika v3.06 …",
            }.get(selected, "Zaženi uradno orodje …")
            ttk.Button(buttons, text=tool_label, style="Accent.TButton",
                       command=lambda: self.invoke(lambda: os.startfile(tool))).pack(side="right")

        def prepare():
            nonlocal selected
            selected = model.get()
            window.destroy()
            self.run("Preverjam in pripravljam paket Baofeng",
                     lambda _job: baofeng_firmware.prepare(selected), ready)

        selected = ""
        button = ttk.Button(footer, text="Pripravi preverjen paket", style="Accent.TButton", command=prepare)
        button.pack(side="right")
        button.state(["disabled"])

        def chosen(_event):
            instructions.set(baofeng_firmware.INSTRUCTIONS[model.get()])
            button.state(["!disabled"])

        picker.bind("<<ComboboxSelected>>", chosen)
        if initial_model:
            chosen(None)

    def flash_uvk5(self):
        items = [item for item in self.entries if item["vrsta"] == "firmware" and "uvk5" in item["postaje"]
                 and Path(item["datoteka"]).suffix.casefold() == ".bin"]
        if not items:
            raise ValueError("V skladišču ni potrjenega firmwara za UV-K5.")
        port = self.current_port()
        window, body, buttons = theme.sheet(self.root, "Firmware Quansheng",
                                            "Izberi točen model z nalepke in različico firmwara.", "660x365")
        ttk.Label(body, text="Model na nalepki").pack(anchor="w")
        models = {key: uvk5_firmware.BOOTLOADERS[key] for key in (2, 3)}
        model = ttk.Combobox(body, state="readonly", values=tuple(models.values()))
        model.pack(fill="x", pady=(3, 10))
        ttk.Label(body, text="Preverjeni paket").pack(anchor="w")
        packages = ttk.Combobox(body, state="readonly", values=[item["naslov"] for item in items])
        packages.pack(fill="x", pady=(3, 10))
        packages.current(0)

        def prepare(local=False):
            selected = model.current()
            if selected < 0:
                raise ValueError("Najprej izberi model postaje.")
            model_id = tuple(models)[selected]
            item = items[packages.current()]
            if local:
                chosen = filedialog.askopenfilename(parent=window, title="Izberi lokalno kopijo izbranega paketa",
                                                    filetypes=[("Firmware Quansheng", "*.bin")])
                if not chosen:
                    return
                target = Path(chosen)
            else:
                target = paths.app_data_dir() / "Firmware" / Path(item["datoteka"]).name
            window.destroy()

            def work(_job):
                if not local:
                    warehouse.acquire(item, target)
                data = uvk5_firmware.package_bytes(target, item)
                _, version = uvk5_firmware.unpack(data)
                return data, uvk5_firmware.version_text(version)

            self.run("Preverjam paket firmwara Quansheng", work,
                     lambda result: self.confirm_uvk5_flash(port, model_id, *result))

        ttk.Button(buttons, text="Preveri lokalno kopijo …",
                   command=lambda: self.invoke(lambda: prepare(local=True))).pack(side="right", padx=(0, 8))
        ttk.Button(buttons, text="Pripravi iz skladišča", style="Accent.TButton",
                   command=lambda: self.invoke(prepare)).pack(side="right", padx=(0, 8))

    def confirm_uvk5_flash(self, port, model, data, version):
        if not messagebox.askokcancel(
                "Firmware Quansheng",
                f"Naložim {version} v {uvk5_firmware.BOOTLOADERS[model]} na {port}?\n\n"
                "1. Izklopi postajo in jo priklopi s programskim kablom.\n"
                "2. Drži tipko PTT in prižgi postajo (zaslon ostane prazen, lučka sveti).\n"
                "3. Spusti PTT in klikni V redu.", default="cancel", parent=self.root):
            return

        def work(job):
            return uvk5_firmware.flash_file(port, data, expected_bootloader=model,
                                            progress=lambda v: job.set_progress(v, "Nalagam firmware …"))

        self.run("Nalaganje firmwara Quansheng", work, lambda result: messagebox.showinfo(
            "Firmware Quansheng", f'Nalagalnik je potrdil prenos {result["version"]} ({result["model"]}). '
            "Postajo izklopi in prižgi.", parent=self.root))

    def open_official_dm1701(self):
        if not messagebox.askokcancel("DM-1701 · uradni OpenGD77 CPS",
                "Uporabi uradni Firmware Loader v meniju Extras. "
                "Universal Radio CPS ne bo nameščal ali zamenjal USB gonilnika. "
                "Pred prehodom shrani obstoječe kanale in ohrani ustrezen tovarniški firmware; "
                "po uradnih navodilih shrani tudi celotno kopijo postaje pred zapisovanjem novih kanalov. "
                "Če postaja že deluje z uradnim programom, ne spreminjaj gonilnika.",
                parent=self.root):
            return
        self.launch_cps("opengd77_cps")

    def prepare_dm1701_service(self):
        from . import dm1701_service
        destination = filedialog.askdirectory(
            parent=self.root, title="Kam shranim servisno kopijo DM-1701?",
            initialdir=str(paths.backup_dir()), mustexist=True)
        if not destination:
            return

        def done(result):
            self.status.set("Servisna kopija je pripravljena; zapis ni bil izveden.")
            messagebox.showinfo("Servisna kopija DM-1701",
                f'Preverjenih kanalov: {result["channels"]}.\nMapa: {result["path"]}\n\n'
                "To je kopija kodnega načrta, ne celotnega firmwara ali kalibracije. "
                "Nadaljnji servis naj opravi pooblaščena oseba z združljivim uradnim orodjem.",
                parent=self.root)

        self.run("Priprava preverjene servisne kopije DM-1701",
                 lambda job: dm1701_service.prepare(job, destination), done)

    def flash_dm1701(self):
        items = dm1701_firmware.firmware_items(self.entries)
        items.append(dm1701_firmware.DISPLAY_TEST)
        window = options_window(self.root, "Posodobitev firmwara · Baofeng DM-1701", "680x535")
        panel = ttk.Frame(window, padding=20)
        panel.pack(fill="both", expand=True)
        ttk.Label(panel, text="Preveri oznako DM-1701 na nalepki. Priklopi samo to postajo, jo običajno prižgi "
                  "in izberi firmware, ki je zdaj na njej. Najprej bo aplikacija prebrala in shranila kanale.",
                  wraplength=560, justify="left").pack(anchor="w", pady=(0, 12))
        ttk.Label(panel, text="Ciljni firmware", font=theme.FONTS["card_title"]).pack(anchor="w")
        packages = ttk.Combobox(panel, state="readonly", values=[item["naslov"] for item in items])
        packages.pack(fill="x")
        packages.current(0)
        ttk.Label(panel, text="Za tovarniški Baofeng DM-1701 manjka potrjen paket.").pack(anchor="w")
        ttk.Label(panel, text="Trenutni firmware v postaji", font=theme.FONTS["card_title"]).pack(anchor="w", pady=(12, 0))
        radio_type = tk.StringVar(window, "dm1701")
        for key, label in (("dm1701", "Tovarniški firmware"), ("openuv380", "OpenGD77")):
            ttk.Radiobutton(panel, text=label, variable=radio_type, value=key).pack(anchor="w")
        slovenian = tk.BooleanVar(window, True)
        language = ttk.Checkbutton(panel, text="Dodaj slovenski jezik", variable=slovenian)
        language.pack(anchor="w", pady=(10, 0))

        def select_package(_event=None):
            test = items[packages.current()]["id"] == dm1701_firmware.DISPLAY_TEST["id"]
            language.state(["disabled"] if test else ["!disabled"])
            package_hint.set("Preizkusni prikaz zahteva cono z dvema kanaloma in lokalni ZIP."
                             if test else "")

        package_hint = tk.StringVar(window)
        ttk.Label(panel, textvariable=package_hint, wraplength=560).pack(anchor="w")
        packages.bind("<<ComboboxSelected>>", select_package)
        select_package()
        ttk.Label(panel, text="Kopija se izdela samodejno. Obstoječega gonilnika ne spreminjam. "
                  "Datoteka samo za Radioddity ni potrjena za Baofeng. "
                  "Podprta gonilnika v načinu za posodobitev sta STTub30 in WinUSB.",
                  wraplength=600, justify="left").pack(anchor="w", pady=(10, 4))

        def start(local=False):
            package_id = items[packages.current()]["id"]
            key, use_slovenian = radio_type.get(), slovenian.get()
            package = None
            if local or package_id == dm1701_firmware.DISPLAY_TEST["id"]:
                package = filedialog.askopenfilename(parent=window, title="Izberi lokalno kopijo izbranega paketa",
                                                     filetypes=[("OpenGD77", "*.zip")])
                if not package:
                    return
            window.destroy()

            self.run("Priprava OpenGD77 za DM-1701",
                     lambda job: dm1701_firmware.prepare_update(key, use_slovenian, package_id, job,
                                                               local_package=package),
                     lambda result: self.confirm_dm1701_flash(*result, from_stock=key == "dm1701"))

        ttk.Button(panel, text="Naprej · samodejna kopija", style="Accent.TButton",
                   command=lambda: self.invoke(start)).pack(side="right")
        ttk.Button(panel, text="Lokalni paket …",
                   command=lambda: self.invoke(lambda: start(local=True))).pack(side="right", padx=8)
        ttk.Button(panel, text="Prekliči", command=window.destroy).pack(side="right", padx=8)

    def confirm_dm1701_flash(self, image, channels, *, from_stock):
        if not messagebox.askyesno(
                "Naloži OpenGD77 v DM-1701",
                f"Kopija kanalov je shranjena v {channels}.\n"
                "Pri prehodu s tovarniškega firmwara najprej preverim še obnovitveni paket Baofeng.\n\n"
                "1. Izklopi isto postajo. Med vklopom drži PTT in zgornjo stransko tipko za način DFU.\n"
                "2. Preveri, da je baterija napolnjena, zaslon prazen in lučka sveti ali utripa. "
                "Med zapisom pusti postajo prižgano in kabel priklopljen.\n"
                f"3. Izberi Da za zapis OpenGD77 {image.version}. Po zapisu bo aplikacija prebrala in primerjala firmware.",
                default="no", parent=self.root):
            self.status.set(f"Varnostna kopija kanalov: {channels}")
            return

        def verify_prompt(_result):
            if messagebox.askokcancel("Preveri zapis OpenGD77", "Prenos je končan. Izklopi in običajno znova prižgi isto "
                                      "postajo, nato klikni V redu za branje in primerjavo firmwara.", parent=self.root):
                self.verify_dm1701_flash(image, channels, from_stock=from_stock)
            else:
                self.status.set("Prenos firmwara je končan. Preverjanje zapisa je bilo prekinjeno.")

        self.run("Nalaganje OpenGD77 v DM-1701",
                 lambda job: dm1701_firmware.flash(image, channels, job, from_stock=from_stock), verify_prompt)

    def verify_dm1701_flash(self, image, channels, *, from_stock=False):
        def work(job):
            try:
                dm1701_firmware.verify(image, job)
            except dm1701_firmware.FirmwareError as error:
                return str(error)
            return None

        def done(error):
            if error is None:
                self.notify("Firmware je zapisan in preverjen", f"DM-1701 · OpenGD77 {image.version}")
                if from_stock:
                    self.migrate_dm1701_channels(channels)
                return
            self.status.set("Zapis firmwara ni potrjen.")
            if messagebox.askretrycancel("Zapis firmwara ni potrjen", f"{error}\n\n"
                                         "Za ponovni poskus bo aplikacija samo brala.", parent=self.root):
                self.verify_dm1701_flash(image, channels, from_stock=from_stock)

        self.run("Preverjanje zapisa OpenGD77", work, done)

    def backup_opengd77(self):
        self.run("Varnostna kopija OpenGD77", dm1701_migration.backup_running_radio,
                 lambda folder: self.notify("Polna kopija OpenGD77 je shranjena", folder.name,
                                            action=("Odpri mapo", lambda: os.startfile(folder))))

    def migrate_dm1701_channels(self, source=None):
        if not self.can_leave():
            return
        if source is None:
            source = filedialog.askopenfilename(parent=self.root, title="Izberi izvirno kopijo kanalov DM-1701",
                                                filetypes=[("Kopije DM-1701", "*.dfu *.dm1701 *.rdt *.yaml")],
                                                initialdir=str(paths.backup_dir()))
            if not source:
                return

        def ready(result):
            target, count, contacts, zones = result
            if not messagebox.askyesno("Prenos kanalov v OpenGD77",
                    f"Preverjena priprava. Kanali: {count}, kontakti: {contacts}, cone: {zones}.\n\n"
                    "Najprej izdelam polno kopijo OpenGD77. Nato prenesem te kanale v priklopljeno postajo "
                    "in zamenjam njen trenutni kodni načrt. Želiš nadaljevati?",
                    default="no", parent=self.root):
                return

            def backed_up(backup):
                self.run("Zapis in preverjanje kanalov OpenGD77",
                         lambda job: dm1701_migration.write_initial(target, backup, job),
                         lambda path: completed(path, count))

            self.run("Varnostna kopija OpenGD77", dm1701_migration.backup_running_radio, backed_up)

        def completed(path, count):
            self.open_dmr(path, "openuv380")
            self.notify("Kanali zapisani in preverjeni", f"DM-1701 · {count} kanalov")

        self.run("Priprava kanalov DM-1701 za OpenGD77", lambda job: dm1701_migration.prepare(source, job), ready)

    def scan_dmr_usb(self):
        self.run("Pregled USB", lambda _job: dmr_usb.usb_status(),
                 lambda result: messagebox.showinfo("USB / DFU", result, parent=self.root))

    def backup_dmr_usb(self):
        proceed = messagebox.askokcancel(
            "Preberi kopijo DM-1701",
            "Priklopi samo Baofeng DM-1701. Postajo prižgi običajno, brez pritisnjenih tipk. "
            "Najprej bom preveril model in način USB. "
            "Kopija vsebuje podatke nastavitev, prebrane prek obstoječega gonilnika.",
            parent=self.root)
        if proceed:
            self.run("Branje kopije DM-1701", dmr_usb.backup_with_active_driver,
                     lambda result: self.display_dmr_report(result[1], str(result[0])))

    def display_dmr_report(self, report, path):
        window = options_window(self.root, f"DM-1701 · {Path(path).name}", "675x475")
        area = ttk.Frame(window, padding=17)
        area.pack(fill="both", expand=True)
        ttk.Label(area, text=path, wraplength=625).pack(anchor="w", pady=(0, 10))
        output = tk.Text(area, wrap="word", height=12, padx=10, pady=10, font=theme.FONTS["mono"])
        output.insert("1.0", report)
        output.configure(state="disabled")
        output.pack(fill="both", expand=True, pady=(0, 10))
        if Path(path).suffix.casefold() == ".rdt":
            def open_cps():
                window.destroy()
                self.invoke(lambda: self.launch_cps("dm1701_cps", path))
            ttk.Button(area, text="Odpri v nameščenem CPS", command=open_cps).pack(side="right")
        ttk.Button(area, text="Zapri", command=window.destroy).pack(side="left")

    def open_selected_cps(self):
        selected = self.dmr_table.selection()
        if not selected:
            raise ValueError("Izberi CPS za svoj model.")
        self.launch_cps(selected[0])

    def launch_cps(self, program, path=None):
        if program in programs.find_installed():
            self.run("Odpiranje nameščenega CPS", lambda _job: programs.launch(program, path),
                     lambda result: self.status.set(result["note"] or "CPS je odprt v svojem oknu"))
            return
        name = next(row["name"] for row in programs.PROGRAMS if row["id"] == program)
        if program not in programs.INSTALLERS:
            raise ValueError(f"{name} na tem PC-ju ni nameščen in ga ni v skladišču. Preveri nameščene programe in nastavitve.")
        if not messagebox.askokcancel(
                "Namestitev programa",
                f"{name} na tem računalniku še ni nameščen.\n\nNamestitveni program vzamem iz skladišča "
                "(preverjen s SHA-256) in ga zaženem. Windows bo morda vprašal za dovoljenje: klikni Da. "
                "Ko je namestitev končana, znova klikni Odpri.", parent=self.root):
            return
        self.run("Priprava namestitve iz skladišča", lambda _job: programs.install(program),
                 lambda _result: self.status.set(f"Namestitev programa {name} je zagnana. Po koncu klikni Odpri."))

    def open_diagnostics(self):
        logging.info("User opened diagnostics directory")
        folder = paths.app_data_dir()
        if sys.platform == "win32":
            os.startfile(str(folder))
        else:
            messagebox.showinfo("Diagnostika", str(folder), parent=self.root)

    def close(self):
        if self.job:
            messagebox.showinfo(APP_NAME, "Počakaj, da se trenutno opravilo zaključi.", parent=self.root)
        elif self.can_leave():
            self.closed = True
            self.root.destroy()


def close_splash():
    """Zapri začetni zaslon PyInstallerja (prikaže se takoj ob zagonu, še preden se Python naloži z NAS-a)."""
    try:
        import pyi_splash  # obstaja samo v zgrajeni izdaji
    except ImportError:
        return
    try:
        pyi_splash.close()
    except Exception:  # noqa: BLE001
        logging.exception("Začetnega zaslona ni bilo mogoče zapreti")


def splash_message(message):
    try:
        import pyi_splash
        pyi_splash.update_text(message)
    except (ImportError, RuntimeError):
        pass


def _nas_diagnostics_root():
    """Only mirror into the user's existing network library, not a public share."""
    if sys.platform != "win32":
        return None
    import ctypes
    library_path = paths.library_dir()
    drive = library_path.anchor
    if not drive or ctypes.windll.kernel32.GetDriveTypeW(drive) != 4:
        return None
    if not library_path.is_dir():
        return None
    return library_path / "Diagnostika"


def _sync_error_logs(handler, destination, stem):
    """Snapshot local rotating logs without holding a lock during SMB I/O."""
    local = Path(handler.baseFilename)
    snapshots = []
    handler.acquire()
    try:
        handler.flush()
        for suffix in ("", ".1", ".2"):
            try:
                snapshots.append((suffix, Path(str(local) + suffix).read_bytes()))
            except FileNotFoundError:
                continue
    finally:
        handler.release()
    destination.mkdir(parents=True, exist_ok=True)
    for suffix, payload in snapshots:
        target = destination / (stem + "-napake.log" + suffix)
        if target.is_file() and target.read_bytes() == payload:
            continue
        temporary = destination / (target.name + "." + str(os.getpid()) + ".tmp")
        try:
            temporary.write_bytes(payload)
            os.replace(temporary, target)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _start_nas_error_mirror(handler):
    """Background best-effort replication; local errors remain available offline."""
    stem = re.sub(r"[^A-Za-z0-9_.-]", "_",
                  os.environ.get("COMPUTERNAME", "PC") + "-" +
                  os.environ.get("USERNAME", "user"))[:120]

    def worker():
        last_status = None
        while True:
            try:
                destination = _nas_diagnostics_root()
                if destination is None:
                    status = "lokalno (omrežna knjižnica ni dosegljiva)"
                else:
                    _sync_error_logs(handler, destination, stem)
                    status = "NAS " + str(destination)
            except (OSError, ValueError):
                status = "lokalno (kopiranje na NAS ni uspelo)"
            if status != last_status:
                logging.info("Diagnostika napak: %s", status)
                last_status = status
            threading.Event().wait(10)

    threading.Thread(target=worker, name="nas-error-mirror", daemon=True).start()


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--maintain", action="store_true")
    parser.add_argument("--idle", action="store_true")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("file", nargs="?")
    args = parser.parse_args(argv)
    if args.maintain:
        return warehouse.maintenance_main()
    if not args.smoke and posodobitev.redirect_to_newest(sys.argv[1:] if argv is None else list(argv)):
        return 0  # zagnana je novejša nameščena različica
    mutex = None
    if sys.platform == "win32" and not args.smoke:
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        mutex = kernel.CreateMutexW(None, False, r"Local\UniversalRadioCPSDesktop")
        previous = ctypes.get_last_error()
        if mutex and previous == 183:
            kernel.CloseHandle(mutex)
            user = ctypes.windll.user32
            window = user.FindWindowW(None, f"{APP_NAME} {VERSION}")
            if window:
                user.ShowWindow(window, 9)  # SW_RESTORE
                user.SetForegroundWindow(window)
            return 0
    handler = logging.handlers.RotatingFileHandler(
        paths.log_file(), encoding="utf-8", maxBytes=5 * 1024**2, backupCount=3)
    handler.setFormatter(logging.Formatter(
        "%(asctime)s.%(msecs)03d %(levelname)-8s [%(threadName)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"))
    error_handler = logging.handlers.RotatingFileHandler(
        paths.app_data_dir() / "napake.log", encoding="utf-8", maxBytes=2 * 1024**2, backupCount=2)
    error_handler.setLevel(logging.WARNING)
    error_handler.setFormatter(handler.formatter)
    logging.basicConfig(level=logging.INFO, handlers=[handler, error_handler], force=True)
    if not args.smoke:
        _start_nas_error_mirror(error_handler)
    logging.getLogger("universal_radio_cps").setLevel(logging.DEBUG)
    logging.info("START version=%s platform=%s python=%s frozen=%s pid=%s",
                 VERSION, platform.platform(), platform.python_version(),
                 bool(getattr(sys, "frozen", False)), os.getpid())

    def uncaught(kind, error, tb):
        logging.critical("Unhandled exception", exc_info=(kind, error, tb))

    sys.excepthook = uncaught
    threading.excepthook = lambda args: uncaught(args.exc_type, args.exc_value, args.exc_traceback)
    if sys.platform == "win32":
        import ctypes
        ctypes.windll.user32.SetProcessDPIAware()
    root = tk.Tk()
    root.withdraw()
    root.report_callback_exception = uncaught
    splash_message("Nalagam gonilnike in pripravljam okno …")

    def show_started_app():
        root.update_idletasks()
        root.deiconify()
        if root.winfo_screenwidth() <= 1680:
            root.state("zoomed")
        close_splash()

    desktop = Desktop(root, args.file, updates=not args.smoke, startup_ready=show_started_app)
    if args.smoke:
        def check_startup():
            if desktop.job:
                root.after(100, check_startup)
                return
            if not desktop.models or desktop.open_file_after_start and not (desktop.session or desktop.dmr_plug):
                os._exit(1)
            root.destroy()
        root.after(100, check_startup)
    try:
        root.mainloop()
    finally:
        logging.info("STOP version=%s", VERSION)
        if mutex:
            kernel.CloseHandle(mutex)
    if desktop.restart_into:  # »Znova zaženi« po posodobitvi: mutex je že sproščen
        import subprocess
        subprocess.Popen([desktop.restart_into], cwd=str(Path(desktop.restart_into).parent), close_fds=True)
    return 0
