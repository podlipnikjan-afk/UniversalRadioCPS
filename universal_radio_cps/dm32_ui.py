"""Pregled in urejanje osnutka Baofeng DM-32UV."""
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import baofeng_firmware, dm32_bootloader, paths, theme
from .channel_table import ChannelTable
from .gonilniki import dm32uv
from .kanali_pdf import printable_tones


class DM32Window:
    def __init__(self, app, window, row, table, back=None):
        self.app, self.window, self.row = app, window, row
        self.blocks = row["blocks"]
        self.back = back
        area = ttk.Frame(window, padding=16)
        area.pack(fill="both", expand=True)
        self.status = tk.StringVar()
        ttk.Label(area, textvariable=self.status, style="Muted.TLabel",
                  wraplength=900).pack(anchor="w", pady=(0, 8))
        buttons = ttk.Frame(area)
        buttons.pack(side="bottom", fill="x", pady=(10, 0))
        if back:
            ttk.Button(buttons, text="Nazaj na seznam postaj",
                       command=lambda: (window.destroy(), back())).pack(side="left")
        else:
            ttk.Button(buttons, text="Zapri", command=window.destroy).pack(side="left")
        if row.get("port") and not row.get("regions"):
            ttk.Button(buttons, text="Preberi celotno kopijo …",
                       command=lambda: app.invoke(self.full_backup)).pack(side="left", padx=8)
        if row.get("port"):
            ttk.Button(buttons, text="Pripravi firmware .048 …",
                       command=lambda: app.invoke(lambda: app.prepare_baofeng_firmware("DM-32UV"))).pack(
                side="left", padx=8)
        if row.get("port") and row.get("regions"):
            ttk.Button(buttons, text="Zapiši .048 (preizkusno) …",
                       command=lambda: app.invoke(self.flash_firmware)).pack(side="left", padx=8)
        ttk.Button(buttons, text="Natisni", command=lambda: app.invoke(self.print_channels)).pack(side="left", padx=8)
        self.save_button = ttk.Button(buttons, text="Shrani osnutek …", style="Accent.TButton",
                                      command=lambda: app.invoke(self.save))
        self.save_button.pack(side="right")
        self.write_button = None
        if row.get("port"):
            self.write_button = ttk.Button(buttons, text="Zapiši osnutek …",
                                           command=lambda: app.invoke(self.write_draft))
            self.write_button.pack(side="right", padx=8)
        book = ttk.Notebook(area)
        book.pack(fill="both", expand=True)
        channels = ttk.Frame(book, padding=(0, 10, 0, 0))
        book.add(channels, text="Kanali")
        self.grid = ChannelTable(channels, (("number", "Št.", 48), ("name", "Ime", 150),
                                           ("kind", "Vrsta", 110), ("rx", "Sprejem (MHz)", 140),
                                           ("tx", "Oddaja (MHz)", 140), ("power", "Moč", 90)), self.edit)
        self.grid.pack(fill="both", expand=True)
        self.render()
        sections = dm32uv.sections(self.blocks, row.get("info"), row.get("regions"))
        for key, title, columns in (
            ("zones", "Cone", (("number", "Št.", 55), ("name", "Ime", 220), ("members", "Kanali", 475))),
            ("groups", "Skupine za sprejem", (("number", "Št.", 55), ("name", "Ime", 220), ("ids", "ID-ji", 475))),
            ("scan", "Skeniranje", (("number", "Št.", 55), ("name", "Ime", 220), ("members", "Kanali", 475))),
            ("contacts", "Kontakti", (("name", "Ime", 280), ("id", "ID", 130), ("kind", "Vrsta", 235))),
            ("settings", "Nastavitve", (("name", "Nastavitev", 320), ("value", "Vrednost", 320))),
        ):
            tab = ttk.Frame(book, padding=(0, 10, 0, 0))
            book.add(tab, text=title)
            if key == "settings" and dm32uv.gnss_settings(self.blocks) is not None:
                ttk.Button(tab, text="Uredi GNSS v osnutku …",
                           command=lambda: app.invoke(self.edit_gnss)).pack(anchor="w", pady=(0, 8))
            grid = table(tab, columns)
            if key == "settings":
                self.settings_grid = grid
            for record in sections[key]:
                grid.insert("", "end", values=record)
            theme.stripe(grid)
            theme.empty_hint(grid, None if sections[key] else "V tej kopiji ni podatkov za ta zavihek.")

    def render(self):
        rows, marks = [], {}
        self.channels = dm32uv.channels(self.blocks)
        for number, channel in enumerate(self.channels, 1):
            name = channel["name"]
            rows.append((str(number), (number, name, "Digitalni (DMR)" if channel["digital"] else "Analogni",
                                       channel["rx"] or "", channel["tx"] or "",
                                       {"Low": "Nizka", "Medium": "Srednja", "High": "Visoka"}.get(channel["power"], "—"))))
            if name != self.row["channels"][number - 1]["name"]:
                marks[str(number), "name"] = (name, False)
        self.grid.fill(rows, marks)
        changed = self.blocks != self.row["blocks"]
        self.save_button.state(["!disabled"] if changed else ["disabled"])
        if self.write_button:
            self.write_button.state(["!disabled"] if changed else ["disabled"])
        suffix = " · Neshranjen osnutek" if changed else ""
        self.status.set(f'{len(rows)} kanalov · Dvoklikni ime kanala za urejanje osnutka{suffix}')

    def edit_gnss(self):
        enabled, mode, zone, dms, distance_unit, speed_unit = dm32uv.gnss_settings(self.blocks)
        dialog, body, footer = theme.sheet(self.window, "GNSS", "Spremembe se shranijo v osnutek.")
        enabled_var = tk.BooleanVar(master=dialog, value=enabled)
        ttk.Checkbutton(body, text="GNSS vklopljen", variable=enabled_var).pack(anchor="w")
        fields = []
        for label, values, index in (
            ("Sateliti", dm32uv.GNSS_MODES, mode),
            ("Časovni pas", dm32uv.GNSS_ZONES, zone),
            ("Zapis koordinat", ("DDD", "DMS"), int(dms)),
            ("Enota razdalje", dm32uv.GNSS_DISTANCE_UNITS, distance_unit),
            ("Enota hitrosti", dm32uv.GNSS_SPEED_UNITS, speed_unit),
        ):
            ttk.Label(body, text=label).pack(anchor="w", pady=(8, 0))
            combo = ttk.Combobox(body, values=values, state="readonly")
            if index < len(values):
                combo.current(index)
            combo.pack(fill="x")
            fields.append(combo)

        def apply():
            mode_index, zone_index, format_index, distance_index, speed_index = (field.current() for field in fields)
            self.blocks = dm32uv.edit_gnss(self.blocks, enabled_var.get(), mode_index, zone_index,
                                          bool(format_index), distance_index,
                                          speed_index if speed_index >= 0 else speed_unit)
            grid = self.settings_grid
            grid.delete(*grid.get_children())
            for record in dm32uv.sections(self.blocks, self.row.get("info"))["settings"]:
                grid.insert("", "end", values=record)
            theme.stripe(grid)
            dialog.destroy()
            self.render()

        ttk.Button(footer, text="Uporabi v osnutku", style="Accent.TButton",
                   command=lambda: self.app.invoke(apply)).pack(side="right")

    def write_draft(self):
        before = self.row["blocks"]
        draft = self.blocks
        if before == draft:
            raise dm32uv.DM32Error("Osnutek nima sprememb.")
        if not messagebox.askokcancel("Zapis osnutka DM-32UV", "Program bo shranil kopijo in preveril zapis s ponovnim branjem.",
                                      parent=self.window):
            return

        def write(job):
            return dm32uv.write_draft(self.row["port"], before, draft, paths.backup_dir() / "DM-32UV",
                                     lambda value: job.set_progress(value * 100, "Berem nastavitve postaje …"))

        def verified(result):
            info, blocks, backup = result
            self.row = {**self.row, "info": info, "blocks": blocks, "channels": dm32uv.channels(blocks),
                        "backup": backup, "regions": None}
            self.window.destroy()
            self.app.show_dm32(self.row, self.back)
            self.app.success("Osnutek zapisan in preverjen", f"Prejšnje nastavitve: {Path(backup).name}")

        self.app.run("Zapis osnutka DM-32UV", write, verified)

    def edit(self, item, column):
        if column != "name":
            return
        number = int(item)
        tree, bounds = self.grid.location(item, column)
        if not bounds:
            return
        editor = ttk.Entry(tree, font=theme.FONTS["body"])
        x, y, width, height = bounds
        editor.place(x=x, y=y, width=width, height=height)
        initial = self.channels[number - 1]["name"]
        editor.insert(0, initial)
        editor.selection_range(0, "end")
        editor.focus_set()

        def finish(_event, move=False):
            value = editor.get().strip()
            if value != initial:
                try:
                    self.blocks = dm32uv.rename_channel(self.blocks, number, value)
                except dm32uv.DM32Error as error:
                    messagebox.showerror("Popravi ime kanala", str(error), parent=self.window)
                    return "break"
            editor.destroy()
            self.render()
            if move and number < len(self.channels):
                self.edit(str(number + 1), "name")
            return "break"

        editor.bind("<Return>", finish)
        editor.bind("<Tab>", lambda event: finish(event, True))
        editor.bind("<Escape>", lambda _event: editor.destroy())
        editor.bind("<FocusOut>", lambda _event: editor.destroy())

    def save(self):
        raw = self.row.get("cps")
        suffix = ".data" if raw is not None else ".dm32"
        target = filedialog.asksaveasfilename(
            parent=self.window, defaultextension=suffix, initialfile="DM-32UV osnutek" + suffix,
            filetypes=[("Osnutek DM-32UV", "*" + suffix)])
        if not target:
            return
        if raw is not None:
            dm32uv.save_cps(target, raw, self.blocks)
        else:
            dm32uv.write_backup(Path(target), self.row["info"], self.blocks, self.row.get("regions"))
        self.status.set(f"Osnutek je shranjen: {Path(target).name}")

    def full_backup(self):
        port = self.row["port"]
        if not messagebox.askokcancel("Celotna kopija DM-32UV",
                                      "Branje slike in imenika lahko traja do 12 minut. "
                                      "Postajo pusti prižgano in kabla ne odklapljaj.",
                                      parent=self.window):
            return
        self.window.destroy()

        def read(job):
            info, blocks, regions = dm32uv.read_full_backup(
                port, lambda value: job.set_progress(value * 100, "Berem nastavitve, sliko in kontakte …"))
            folder = paths.backup_dir() / "DM-32UV"
            folder.mkdir(parents=True, exist_ok=True)
            saved = dm32uv.save_backup(info, blocks, folder, regions=regions)
            return {**self.row, "backup": saved, "info": info, "blocks": blocks, "regions": regions,
                    "channels": dm32uv.channels(blocks)}

        self.app.run("Branje celotne kopije DM-32UV", read, self.app.show_dm32, ring=True)

    def flash_firmware(self):
        """Use a full backup from a live read to prepare the stock serial update."""
        from serial import Serial

        device = self.row["port"]
        backup = Path(self.row["backup"])
        info, backup_blocks, regions = dm32uv.load_backup(backup)
        if not regions:
            raise dm32_bootloader.DM32FirmwareError("Najprej preberi celotno kopijo DM-32UV.")
        version = dm32_bootloader.check_source(info)

        def prepare(job):
            current, blocks = dm32uv.read_radio(
                device, progress=lambda value: job.set_progress(value * 80, "Primerjam postajo s celotno kopijo …"))
            dm32_bootloader.check_backup(current, blocks, info, backup_blocks)
            return baofeng_firmware.prepare("DM-32UV") / baofeng_firmware.DM32_IMAGE

        def ready(image):
            if not messagebox.askokcancel(
                "Zapis firmwara DM-32UV .048",
                f"Trenutna različica: {version}. Kopija: {backup.name}.\n\n"
                "Preveri, da je omogočen Allow Reset. Ugasni postajo, drži PTT + SK1 in jo vklopi. "
                "Ko sveti zelena LED, priklopi kabel, zapri CPS in izberi V redu. "
                "Med zapisom ne ugašaj postaje.",
                parent=self.window,
            ):
                return

            def write(job):
                verified_image = dm32_bootloader.verified_factory_image(image)
                with Serial(device, 115200, timeout=20, write_timeout=5) as port:
                    dm32_bootloader.transfer(
                        port, verified_image,
                        lambda done, total: job.set_progress(done * 95 / total, "Zapisujem firmware .048 …"))

            def written(_result):
                if not messagebox.askokcancel(
                    "Preverjanje DM-32UV",
                    "Prenos je končan. Po Baofengovih navodilih izvedi ponastavitev s SK1 + SK2, "
                    "nato postajo prižgi v običajnem načinu. Izberi V redu za branje različice.",
                    parent=self.window,
                ):
                    return

                def verify(job):
                    current, _ = dm32uv.read_radio(
                        device, progress=lambda value: job.set_progress(value * 100, "Berem različico po zapisu …"))
                    return dm32_bootloader.check_result(current)

                self.app.run("Preverjam firmware DM-32UV", verify,
                             lambda result: self.app.success("Firmware preverjen", result))

            self.app.run("Zapis firmwara DM-32UV", write, written)

        self.app.run("Pripravljam zapis firmwara DM-32UV", prepare, ready)

    def print_channels(self):
        rows = [(number, channel["name"], channel["rx"] or "", channel["tx"] or "",
                 printable_tones(channel["rx_tone"], channel["tx_tone"]))
                for number, channel in enumerate(self.channels, 1)]
        self.app.print_channel_rows("Baofeng DM-32UV", rows, parent=self.window)
