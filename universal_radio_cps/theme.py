"""Videz v slogu iOS na osnovi teme Sun Valley: pisave Segoe UI Variable, ikone Segoe Fluent Icons."""
import logging
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

import sv_ttk

# Sistemske barve iOS (svetla in temna tema).
PALETTES = {
    "light": dict(WINDOW="#e9e9ee", PAGE="#f2f2f7", SURFACE="#ffffff", SURFACE_ALT="#f8f8fb", BORDER="#e3e3e8",
                  HOVER="#dedee4", SELECTED="#ffffff", ACCENT="#007aff", ACCENT_HOVER="#1a87ff",
                  ACCENT_PRESSED="#0062cc", ACCENT_TEXT="#007aff", ACCENT_SOFT="#e5f1ff", TEXT="#1c1c1e",
                  MUTED="#6c6c70", SUCCESS="#248a3d", SUCCESS_SOFT="#e4f7e9", WARNING_SOFT="#fff3d6",
                  DANGER="#d70015", DISABLED="#c7c7cc", BUTTON="#e4e4ea", BUTTON_HOVER="#d9d9e0"),
    "dark": dict(WINDOW="#000000", PAGE="#101012", SURFACE="#1c1c1e", SURFACE_ALT="#232326", BORDER="#2c2c2e",
                 HOVER="#2c2c2e", SELECTED="#2c2c2e", ACCENT="#0a84ff", ACCENT_HOVER="#2b95ff",
                 ACCENT_PRESSED="#0070e0", ACCENT_TEXT="#4da3ff", ACCENT_SOFT="#10294a", TEXT="#ffffff",
                 MUTED="#98989f", SUCCESS="#30d158", SUCCESS_SOFT="#12321c", WARNING_SOFT="#3a2f10",
                 DANGER="#ff453a", DISABLED="#3a3a3c", BUTTON="#2c2c2e", BUTTON_HOVER="#3a3a3c"),
}
# Barvne ploščice ikon v stranski vrstici (kot Nastavitve na iPhonu).
TILES = {"home": "#007aff", "list": "#5856d6", "edit": "#ff9500", "folder": "#32ade6", "box": "#af52de",
         "chip": "#34c759", "help": "#ff3b30", "sun": "#ffcc00", "moon": "#5e5ce6"}
MODE = "light"
globals().update(PALETTES["light"])


def system_mode():
    """Svetla ali temna po nastavitvi Windows (Nastavitve > Prilagajanje > Barve)."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as key:
            return "light" if winreg.QueryValueEx(key, "AppsUseLightTheme")[0] else "dark"
    except OSError:
        return "light"


def resolve_mode(choice):
    return choice if choice in PALETTES else system_mode()


# Segoe Fluent Icons (Windows 11) / Segoe MDL2 Assets (Windows 10)
ICONS = {
    "home": "", "radio": "", "list": "", "folder": "", "box": "",
    "chip": "", "help": "", "usb": "", "open": "", "save": "",
    "upload": "", "download": "", "add": "", "edit": "", "delete": "",
    "check": "", "warning": "", "contact": "", "settings": "", "plug": "",
}
ICONS["info"] = ""
ICONS.update(sun="", moon="", refresh="")
FONTS = {}


def _family(*candidates, root=None):
    available = set(tkfont.families(root=root))
    return next((name for name in candidates if name in available), "Segoe UI")


def apply(root, mode="light", large=False):
    global MODE
    MODE = mode if mode in PALETTES else "light"
    globals().update(PALETTES[MODE])
    try:
        sv_ttk.set_theme(MODE, root)
    except tk.TclError:
        # Keep the application usable when optional theme assets are unavailable.
        logging.getLogger(__name__).exception("Sun Valley theme failed; using built-in clam")
        ttk.Style(root).theme_use("clam")
    text = _family("Segoe UI Variable Text", "Segoe UI", root=root)
    display = _family("Segoe UI Variable Display", "Segoe UI", root=root)
    icons = _family("Segoe Fluent Icons", "Segoe MDL2 Assets", root=root)
    FONTS.update(
        body=(text, 13), body_bold=(text, 13, "bold"), small=(text, 12),
        title=(display, 30, "bold"), subtitle=(display, 18, "bold"), card_title=(display, 15, "bold"),
        nav=(text, 13), icon=(icons, 17), icon_big=(icons, 34), brand=(display, 17, "bold"),
        hero=(display, 20, "bold"), step=(display, 22, "bold"), busy=(display, 19, "bold"),
        mono=(_family("Consolas", "Courier New", root=root), 12),
    )
    if large:
        FONTS.update({name: (font[0], font[1] + 2, *font[2:]) for name, font in FONTS.items()})
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
        tkfont.nametofont(name, root=root).configure(family=text, size=FONTS["small"][1])
    root.configure(background=WINDOW)
    for pattern, value in (("*Label.foreground", TEXT), ("*Label.background", PAGE), ("*Frame.background", PAGE),
                           ("*Toplevel.background", PAGE), ("*Canvas.background", PAGE),
                           ("*Text.background", SURFACE), ("*Text.foreground", TEXT),
                           ("*Text.insertBackground", TEXT), ("*Listbox.background", SURFACE),
                           ("*Listbox.foreground", TEXT), ("*Menu.background", SURFACE), ("*Menu.foreground", TEXT),
                           ("*Menu.activeBackground", ACCENT), ("*Menu.activeForeground", "#ffffff")):
        root.option_add(pattern, value)
    style = ttk.Style(root)
    style.configure("TFrame", background=PAGE)
    style.configure("Page.TFrame", background=PAGE)
    style.configure("TLabel", background=PAGE, foreground=TEXT, font=FONTS["body"])
    style.configure("Muted.TLabel", background=PAGE, foreground=MUTED)
    style.configure("PageMuted.TLabel", background=PAGE, foreground=MUTED)
    style.configure("Heading.TLabel", background=PAGE, font=FONTS["title"])
    style.configure("Sub.TLabel", background=PAGE, font=FONTS["subtitle"])
    style.configure("TNotebook", background=PAGE)
    style.configure("TCheckbutton", background=PAGE)
    style.configure("Card.TFrame", background=SURFACE)
    style.configure("Card.TLabel", background=SURFACE, foreground=TEXT)
    style.configure("CardMuted.TLabel", background=SURFACE, foreground=MUTED, font=FONTS["small"])
    style.configure("CardTitle.TLabel", background=SURFACE, font=FONTS["card_title"])
    style.configure("Treeview", rowheight=46 if large else 42, font=FONTS["body"])
    style.configure("Treeview.Heading", font=FONTS["body_bold"])
    style.configure("TButton", padding=(16, 9), font=FONTS["body"])
    style.configure("Accent.TButton", padding=(18, 10), font=FONTS["body_bold"])
    style.configure("Danger.TButton", padding=(18, 10), font=FONTS["body_bold"])
    style.configure("Big.Accent.TButton", padding=(28, 16), font=FONTS["hero"])
    style.configure("TMenubutton", padding=(16, 9), font=FONTS["body"], foreground=TEXT)
    style.map("TMenubutton", foreground=[("disabled", MUTED), ("!disabled", TEXT)])
    style.configure("TCheckbutton", font=FONTS["body"])
    style.configure("TCombobox", padding=6)
    style.configure("TEntry", padding=6)
    style.configure("TNotebook.Tab", padding=(18, 8), font=FONTS["body"])
    root.option_add("*TCombobox*Listbox.font", FONTS["body"])
    root.option_add("*Menu.font", FONTS["body"])
    style.configure("Treeview", background=SURFACE, fieldbackground=SURFACE, foreground=TEXT)
    style.map("Treeview", background=[("selected", ACCENT)], foreground=[("selected", "#ffffff")])
    style.configure("TButton", foreground=TEXT)
    style.configure("Treeview", borderwidth=0)
    style.configure("Treeview.Heading", relief="flat", padding=(8, 8), foreground=MUTED, font=FONTS["small"])
    _pill_buttons(root, style)
    style.layout("Treeview.Heading", [("Treeheading.padding", {"sticky": "nsew", "children": [
        ("Treeheading.text", {"sticky": "we"})]})])  # ravni naslovi stolpcev, brez okvirčkov
    style.layout("Treeview", [("Treeview.treearea", {"sticky": "nsew"})])
    dark_title_bar(root)


def _rounded(color, width=24, height=24, radius=7, master=None):
    from PIL import Image, ImageDraw, ImageTk
    scale = 4  # glajenje robov
    mask = Image.new("L", (width * scale, height * scale), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, width * scale - 1, height * scale - 1], radius=radius * scale,
                                           fill=255)
    image = Image.new("RGB", (width, height), color)  # barva tudi pod prosojnim robom (brez temne obrobe)
    image.putalpha(mask.resize((width, height), Image.LANCZOS))
    return ImageTk.PhotoImage(image, master=master)


def _pill_buttons(root, style):
    """Zaobljeni gumbi: siv navaden in moder poudarjen."""
    kinds = {"TButton": ("Plain", BUTTON, BUTTON_HOVER, DISABLED if MODE == "dark" else BORDER, TEXT),
             "Accent.TButton": ("Accent", ACCENT, ACCENT_HOVER, DISABLED, "#ffffff"),
             "Danger.TButton": ("Danger", DANGER, DANGER, DISABLED, SELECTED if MODE == "light" else WINDOW)}
    root._button_images = getattr(root, "_button_images", {})  # sicer jih počisti zbiralnik smeti
    for target, (kind, normal, hover, disabled, text) in kinds.items():
        name = f"PR{MODE}.{kind}.border"
        if name not in style.element_names():
            images = [_rounded(color, 32, 32, 12, master=root) for color in (normal, hover, disabled)]
            root._button_images[name] = images
            style.element_create(name, "image", images[0], ("disabled", images[2]), ("pressed", images[1]),
                                 ("active", images[1]), border=13, padding=0, sticky="nsew")
        style.layout(target, [(name, {"sticky": "nsew", "children": [
            ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})]})])
        style.configure(target, foreground=text, background=PAGE, anchor="center")  # background = vogali
        style.map(target, foreground=[("disabled", MUTED), ("!disabled", text)])
    style.configure("TButton", padding=(16, 8))
    style.configure("Accent.TButton", padding=(18, 9))
    style.configure("Big.Accent.TButton", padding=(24, 13))
    for prefix, behind in (("Hero", SUCCESS_SOFT), ("Card", SURFACE), ("Warn", WARNING_SOFT)):
        for base in ("TButton", "Accent.TButton", "Big.Accent.TButton"):
            style.configure(f"{prefix}.{base}", background=behind)


def dark_title_bar(window):
    """Naslovna vrstica Windows v barvi teme (DWMWA_USE_IMMERSIVE_DARK_MODE)."""
    try:
        import ctypes
        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id())
        value = ctypes.c_int(1 if MODE == "dark" else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(value), ctypes.sizeof(value))
    except Exception:  # noqa: BLE001 – starejši Windows: privzeta naslovna vrstica
        pass


def logo(size=40, master=None):
    """Logotip aplikacije kot slika Tk (iz logo.png ob modulu)."""
    from pathlib import Path

    from PIL import Image, ImageTk
    path = Path(__file__).with_name("logo.png")
    if not path.is_file():
        return None
    return ImageTk.PhotoImage(Image.open(path).convert("RGBA").resize((size, size), Image.LANCZOS), master=master)


def place_window(window, parent, size, scale):
    width, height = (int(int(part) * scale) for part in size.split("x"))
    parent.update_idletasks()
    screen_width = parent.winfo_screenwidth()
    screen_height = parent.winfo_screenheight()
    width = min(width, screen_width - 32)
    height = min(height, screen_height - 80)
    x = parent.winfo_rootx() + max(0, (parent.winfo_width() - width) // 2)
    y = parent.winfo_rooty() + max(0, (parent.winfo_height() - height) // 3)
    x = max(0, min(x, screen_width - width - 16))
    y = max(0, min(y, screen_height - height - 64))
    window.geometry(f"{width}x{height}+{x}+{y}")
    return width, height


def sheet(parent, title, subtitle="", size="560x480", cancellable=True):
    """Pogovorno okno v slogu iOS: velik naslov, razlaga, vsebina in vrstica z gumbi. Vrne (okno, vsebina, noga)."""
    window = tk.Toplevel(parent)
    window.title(title)
    width, _ = place_window(window, parent, size, 1.2)
    window.configure(background=PAGE)
    window.transient(parent)
    window.grab_set()
    if cancellable:
        window.bind("<Escape>", lambda _event: window.destroy())
    else:
        window.protocol("WM_DELETE_WINDOW", lambda: None)
    dark_title_bar(window)
    frame = ttk.Frame(window, padding=(24, 20, 24, 18))
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=title, style="Sub.TLabel").pack(anchor="w")
    if subtitle:
        ttk.Label(frame, text=subtitle, style="Muted.TLabel", wraplength=width - 60,
                  justify="left").pack(anchor="w", pady=(4, 0))
    footer = ttk.Frame(frame)
    footer.pack(side="bottom", fill="x", pady=(14, 0))
    if cancellable:
        ttk.Button(footer, text="Prekliči", command=window.destroy).pack(side="left")
    body = ttk.Frame(frame)
    body.pack(fill="both", expand=True, pady=(14, 0))
    return window, body, footer


class RoundedBox(tk.Frame):
    """Okvir z zaobljenim ozadjem. Vsebina gre v .inner; barvo kartice določa ozadje .inner."""

    def __init__(self, parent, fill, radius=16, padding=16, behind=None):
        behind = behind or PAGE
        super().__init__(parent, background=behind)
        self.radius, self.behind, self.outline = radius, behind, None
        self.canvas = tk.Canvas(self, background=behind, highlightthickness=0, width=1, height=1)
        self.canvas.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.inner = tk.Frame(self, background=fill, padx=max(0, padding - 6), pady=max(0, padding - 6))
        self.inner.pack(fill="both", expand=True, padx=7, pady=7)
        self.shape = self.canvas.create_polygon(0, 0, 0, 0, 0, 0, smooth=True, width=2)
        self.canvas.bind("<Configure>", self._resize_shape)

    def _resize_shape(self, event):
        w, h = event.width - 1, event.height - 1
        r = min(self.radius, (w - 1) / 2, (h - 1) / 2)
        if r <= 0:
            return
        # Podvojene točke držijo robove ravne; Tk izriše krivuljo le v vogalih.
        points = (
            r, 1, r, 1, w - r, 1, w - r, 1, w, 1,
            w, r, w, r, w, h - r, w, h - r, w, h,
            w - r, h, w - r, h, r, h, r, h, 1, h,
            1, h - r, 1, h - r, 1, r, 1, r, 1, 1,
        )
        self.canvas.coords(self.shape, *points)
        self.redraw()

    def redraw(self):
        self.canvas.itemconfigure(self.shape, fill=self.inner.cget("background"), outline=self.outline or "")


class NavItem(tk.Frame):
    """Postavka stranske vrstice: barvna ploščica z ikono in napis; izbrana ima zaobljeno ozadje."""

    def __init__(self, parent, icon, text, command):
        super().__init__(parent, background=WINDOW, cursor="hand2")
        self.command = command
        self.box = RoundedBox(self, WINDOW, radius=12, padding=6, behind=WINDOW)
        self.box.pack(fill="x")
        row = self.box.inner
        self.tile = _rounded(TILES.get(icon, ACCENT), 30, 30, 8, master=self)
        self.icon = tk.Label(row, image=self.tile, text=ICONS.get(icon, ""), compound="center",
                             font=(FONTS["icon"][0], FONTS["small"][1]), background=WINDOW, foreground="#ffffff",
                             borderwidth=0)
        self.icon.pack(side="left", padx=(2, 10))
        self.label = tk.Label(row, text=text, font=FONTS["nav"], background=WINDOW, foreground=TEXT,
                              anchor="w")
        self.label.pack(side="left", fill="x", expand=True)
        self.selected = False
        for widget in (self.box.canvas, row, self.icon, self.label):
            widget.bind("<Button-1>", lambda _e: self.command())
            widget.bind("<Enter>", lambda _e: self._paint(hover=True))
            widget.bind("<Leave>", lambda _e: self._paint())

    def select(self, selected):
        self.selected = selected
        self._paint()

    def _paint(self, hover=False):
        background = SELECTED if self.selected else (HOVER if hover else WINDOW)
        for widget in (self.box.inner, self.icon, self.label):
            widget.configure(background=background)
        self.label.configure(font=FONTS["body_bold"] if self.selected else FONTS["nav"])
        self.box.redraw()


def card(parent, padding=16):
    """Zaobljena kartica brez obrobe."""
    outer = RoundedBox(parent, SURFACE, padding=padding)
    return outer, outer.inner


def icon_label(parent, icon, background=None, foreground=None, big=False):
    return tk.Label(parent, text=ICONS.get(icon, ""), font=FONTS["icon_big" if big else "icon"],
                    background=background or SURFACE, foreground=foreground or ACCENT_TEXT)


def greeting(hour):
    return "Dobro jutro" if hour < 10 else ("Dober dan" if hour < 18 else "Dober večer")


def stripe(grid):
    """Izmenično obarvane vrstice tabele (lažje sledenje vrstici z očmi)."""
    grid.tag_configure("odd", background=SURFACE_ALT)
    for index, item in enumerate(grid.get_children()):
        tags = [tag for tag in grid.item(item, "tags") if tag != "odd"]
        if index % 2:
            tags.append("odd")
        grid.item(item, tags=tags)


def empty_hint(grid, text):
    """Besedilo sredi prazne tabele (npr. »Ni datotek«); None ga odstrani."""
    old = getattr(grid, "_empty_hint", None)
    if old is not None and old.winfo_exists():
        old.destroy()
    grid._empty_hint = None
    if text:
        background = ttk.Style(grid).lookup("Treeview", "background") or SURFACE
        label = tk.Label(grid, text=text, font=FONTS["body"], foreground=MUTED, background=background,
                         justify="center", wraplength=520)
        label.place(relx=0.5, rely=0.4, anchor="center")
        grid._empty_hint = label


class Spinner(tk.Canvas):
    """Vrteči se lok (nalagalnik), ki teče, dokler je na zaslonu."""

    def __init__(self, parent, size=64, background=None, color=None, width=6):
        background, color = background or SURFACE, color or ACCENT
        super().__init__(parent, width=size, height=size, background=background, highlightthickness=0)
        pad = width + 2
        self.create_oval(pad, pad, size - pad, size - pad, outline=ACCENT_SOFT, width=width)
        self.arc = self.create_arc(pad, pad, size - pad, size - pad, start=90, extent=100, style="arc",
                                   outline=color, width=width)
        self.angle = 90
        self.after(30, self._spin)

    def _spin(self):
        if not self.winfo_exists():
            return
        self.angle = (self.angle - 12) % 360
        self.itemconfigure(self.arc, start=self.angle)
        self.after(30, self._spin)


class BusyOverlay(tk.Frame):
    """Prekrivni nalagalnik čez vsebino: kaj se dogaja, napredek in opozorilo (ne izklapljaj postaje)."""

    def __init__(self, parent, title, warning=""):
        super().__init__(parent, background=PAGE)
        self.place(relx=0, rely=0, relwidth=1, relheight=1)
        outer, inner = card(self, padding=36)
        outer.place(relx=0.5, rely=0.42, anchor="center")
        Spinner(inner).pack(pady=(4, 18))
        self.title = tk.Label(inner, text=title, font=FONTS["busy"], background=SURFACE, foreground=TEXT,
                              wraplength=560, justify="center")
        self.title.pack()
        self.message = tk.Label(inner, text="", font=FONTS["body"], background=SURFACE, foreground=MUTED,
                                wraplength=560, justify="center")
        self.message.pack(pady=(8, 14))
        self.bar = ttk.Progressbar(inner, length=460, maximum=100, mode="indeterminate")
        self.bar.pack()
        self.bar.start(12)
        self.determinate = False
        if warning:
            row = tk.Frame(inner, background=WARNING_SOFT, padx=14, pady=10)
            row.pack(fill="x", pady=(20, 0))
            tk.Label(row, text=ICONS["warning"], font=FONTS["icon"], background=WARNING_SOFT).pack(side="left")
            tk.Label(row, text=warning, font=FONTS["body_bold"], background=WARNING_SOFT, wraplength=470,
                     justify="left").pack(side="left", padx=(10, 0))
        self.lift()

    def update_state(self, message, progress):
        self.message.configure(text=message or "")
        if progress and not self.determinate:
            self.bar.stop()
            self.bar.configure(mode="determinate")
            self.determinate = True
        if self.determinate:
            self.bar["value"] = progress


class StepRow(tk.Frame):
    """Velika oštevilčena navodila: krog s številko in besedilo."""

    def __init__(self, parent, number, text, done=False, background=None):
        background = background or SURFACE
        super().__init__(parent, background=background)
        circle = tk.Canvas(self, width=46, height=46, background=background, highlightthickness=0)
        circle.create_oval(2, 2, 44, 44, fill=SUCCESS if done else ACCENT, outline="")
        circle.create_text(23, 23, text=ICONS["check"] if done else str(number), fill="white",
                           font=FONTS["icon"] if done else FONTS["card_title"])
        circle.pack(side="left")
        tk.Label(self, text=text, font=FONTS["card_title"], background=background,
                 foreground=MUTED if done else TEXT, anchor="w", justify="left",
                 wraplength=620).pack(side="left", padx=(16, 0), fill="x", expand=True)


class ScrollFrame(tk.Frame):
    """Navpično drsna površina (kolešček miške), za strani, ki so lahko višje od zaslona."""

    def __init__(self, parent, background=None):
        background = background or PAGE
        super().__init__(parent, background=background)
        self.canvas = tk.Canvas(self, background=background, highlightthickness=0)
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, background=background)
        self.window = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        self._layout_job = None
        self._inner_width = 0
        self._scroll_region = None
        self.inner.bind("<Configure>", self._schedule_layout)
        self.canvas.bind("<Configure>", self._schedule_layout)
        root = self.winfo_toplevel()
        if not getattr(root, "_scroll_wheel_bound", False):
            root.bind_all("<MouseWheel>", ScrollFrame._route, add="+")
            root._scroll_wheel_bound = True

    def destroy(self):
        if self._layout_job is not None:
            self.after_cancel(self._layout_job)
        super().destroy()

    def _schedule_layout(self, _event):
        if self._layout_job is None:
            self._layout_job = self.after_idle(self._resize)

    def _resize(self):
        self._layout_job = None
        width = self.canvas.winfo_width()  # pack je za drsnik že rezerviral prostor
        if self._inner_width != width:
            self._inner_width = width
            self.canvas.itemconfigure(self.window, width=width)
        region = (0, 0, width, self.inner.winfo_reqheight())
        if region != self._scroll_region:
            self._scroll_region = region
            self.canvas.configure(scrollregion=region)
        needed = region[3] > self.canvas.winfo_height()
        packed = self.bar.winfo_manager() == "pack"
        if needed and not packed:
            self.bar.pack(side="right", fill="y", before=self.canvas)
        elif not needed and packed:
            self.bar.pack_forget()
            self.canvas.yview_moveto(0)

    @staticmethod
    def _route(event):
        widget = event.widget if isinstance(event.widget, tk.Misc) else None
        while widget is not None and not isinstance(widget, ScrollFrame):
            widget = getattr(widget, "master", None)
        if widget is not None and widget.bar.winfo_ismapped():
            widget.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")


def clickable_card(parent, command, padding=14):
    """Kartica, ki se odzove na klik kjerkoli (večja tarča kot gumb) in se ob prehodu miške obarva."""
    outer, inner = card(parent, padding=padding)

    def paint(hover):
        outer.outline = ACCENT if hover else None
        outer.redraw()

    def bind_all(widget):
        widget.bind("<Button-1>", lambda _e: command(), add="+")
        widget.bind("<Enter>", lambda _e: paint(True), add="+")
        widget.bind("<Leave>", lambda _e: paint(False), add="+")
        widget.configure(cursor="hand2")

    outer.bind_card = lambda: [bind_all(w) for w in _walk(outer) if not isinstance(w, ttk.Button)]
    return outer, inner


def _walk(widget):
    yield widget
    for child in widget.winfo_children():
        yield from _walk(child)
