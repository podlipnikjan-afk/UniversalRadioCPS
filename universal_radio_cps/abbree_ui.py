"""Okno Abbree: kanali, cone, kontakti, drugi seznami in postaja; osnutek, izvoz in zapis v postajo."""
import csv
import struct
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import abbree, razlike, theme
from .kanali_pdf import printable_tones

OTHER = {14: "Alarm", 17: "Skupina za sprejem", 20: "Skeniranje", 21: "Roaming"}


def _mhz(value):
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _scan_list_options(profile):
    return {"Brez": abbree.NO_SCAN_LIST, **{f"{name} #{number}".strip(): number
            for number, name in abbree.scan_list_names(profile).items()}}


def _dmr_reference_options(profile):
    return {field: {"Brez": abbree.DMR_CHANNEL_REFERENCES[field][3],
                    **{f"{name} #{number}".strip(): number for number, name in names.items()}}
            for field, names in abbree.dmr_reference_names(profile).items()}


class AbbreeWindow:
    def __init__(self, app, result, window, table):
        self.app, self.window = app, window
        self.original = self.current = result
        self.changes = {}  # vse spremembe glede na prebrano kopijo, za zapis v postajo
        area = ttk.Frame(window, padding=18)
        area.pack(fill="both", expand=True)
        self.info = tk.StringVar()
        ttk.Label(area, textvariable=self.info, style="Muted.TLabel", wraplength=900).pack(anchor="w", pady=(0, 10))

        bar = ttk.Frame(area)
        bar.pack(side="bottom", fill="x", pady=(12, 0))
        self.write_button = ttk.Button(bar, text="Zapiši v postajo …", style="Accent.TButton",
                                       command=lambda: app.invoke(self.write))
        self.write_button.pack(side="right")
        for label, action in (("Uredi …", self.edit), ("Shrani osnutek …", self.save), ("Izvozi CSV …", self.export),
                              ("Natisni", self.print_channels)):
            ttk.Button(bar, text=label, command=lambda action=action: app.invoke(action)).pack(side="left", padx=(0, 8))

        self.book = ttk.Notebook(area)
        self.book.pack(fill="both", expand=True)
        self.grids = []
        for title, columns in (
                ("Kanali", (("id", "Št.", 48), ("name", "Kanal", 200), ("kind", "Vrsta", 90),
                            ("rx", "Sprejem MHz", 110), ("tx", "Oddaja MHz", 110), ("rx_tone", "Ton RX", 80),
                            ("tx_tone", "Ton TX", 80))),
                ("Cone", (("name", "Cona", 220), ("count", "Kanalov", 80), ("members", "Kanali v coni", 520))),
                ("Kontakti", (("name", "Kontakt", 280), ("dmr_id", "DMR ID", 160))),
                ("Seznami", (("kind", "Vrsta", 180), ("name", "Ime", 220), ("members", "Člani", 400))),
                ("Postaja", (("field", "Nastavitev", 220), ("value", "Vrednost", 520)))):
            page = ttk.Frame(self.book, padding=(0, 10, 0, 0))
            self.book.add(page, text=title)
            if title == "Seznami":
                actions = ttk.Frame(page)
                actions.pack(fill="x", pady=(0, 8))
                ttk.Button(actions, text="Nov seznam skeniranja …",
                           command=lambda: app.invoke(self.add_scan_list)).pack(side="left", padx=(0, 8))
                ttk.Button(actions, text="Odstrani seznam …",
                           command=lambda: app.invoke(self.remove_scan_list)).pack(side="left")
            grid = table(page, columns)
            grid.bind("<Double-1>", lambda _event: app.invoke(self.edit))
            grid.bind("<Return>", lambda _event: app.invoke(self.edit))
            self.grids.append(grid)
        self.paint()

    # ------------------------------------------------------------------ prikaz
    def _records(self, kind, profile=None):
        profile = self.current if profile is None else profile
        return [record for _version, record in abbree._records(profile).get(kind, ())]

    def rows(self, profile=None):
        """Za vsak zavihek: [(ključ spremembe, vrednosti v tabeli, polja za urejanje)]."""
        profile = self.current if profile is None else profile
        records = abbree._records(profile)

        def of_kind(kind):
            return [record for _version, record in records.get(kind, ())]

        channels = profile["channels"]
        names = {c["id"]: c["name"] for c in channels}
        first = []
        scan_names = {number: label for label, number in _scan_list_options(profile).items()}
        references = {field: {number: label for label, number in options.items()}
                      for field, options in _dmr_reference_options(profile).items()}
        for c in channels:
            fields = [("name", "Ime kanala", c["name"]), ("rx", "Sprejem (MHz)", _mhz(c["rx"])),
                      ("tx", "Oddaja (MHz)", _mhz(c["tx"]))]
            if c["kind"] in ("Analogni", "Mešani"):
                fields += [("rx_tone", "Ton sprejema", c["rx_tone"]), ("tx_tone", "Ton oddaje", c["tx_tone"])]
            scan = c.get("scan_list")
            if scan is not None:
                fields.append(("scan_list", "Seznam skeniranja", scan_names.get(scan, f"#{scan}")))
            if c["kind"] in abbree.CHANNEL_TYPES.values():
                fields.extend((("timeout", "Omejitev trajanja oddaje (s)", str(c["timeout"])),
                               ("rekey_delay", "Premor pred ponovno oddajo (s)", str(c["rekey_delay"]))))
                fields.append(("power", "Stopnja moči", abbree.CHANNEL_POWER.get(c["power"], f"#{c['power']}")))
            if c["bandwidth"] is not None:
                fields.extend((("bandwidth", "Pasovna širina", abbree.CHANNEL_BANDWIDTH[c["bandwidth"]]),
                               ("squelch", "Dušenje šuma", str(c["squelch"]))))
            for field, value in c["dmr"].items():
                label, _, _, _, options = abbree.DMR_CHANNEL_OPTIONS[field]
                fields.append((field, label, options.get(value, f"#{value}")))
            for field, value in c["dmr_references"].items():
                fields.append((field, abbree.DMR_CHANNEL_REFERENCES[field][0], references[field].get(value, f"#{value}")))
            first.append(((c["id"], c["zone"]), (c["id"], c["name"], c["kind"], _mhz(c["rx"]), _mhz(c["tx"]),
                                                 c["rx_tone"], c["tx_tone"]), fields))
        zones = []
        for record in of_kind(abbree.RECORD_ZONE):
            zone = abbree.decode_zone(record)
            members = ", ".join(names.get(i, f"#{i}") for i in zone["members"])
            zones.append((("zone", zone["id"]), (zone["name"], len(zone["members"]), members),
                          [("name", "Ime cone", zone["name"])]))
        contacts = []
        for index, record in enumerate(of_kind(abbree.RECORD_CONTACT)):
            contact = abbree.decode_contact(record)
            all_call = contact["dmr_id"] == abbree.ALL_CALL
            fields = [("name", "Ime kontakta", contact["name"])]
            if not all_call:
                fields.append(("dmr_id", "DMR ID", str(contact["dmr_id"])))
            contacts.append((("rec", abbree.RECORD_CONTACT, index),
                             (contact["name"], "Vsi (All Call)" if all_call else contact["dmr_id"]), fields))
        other = []
        group_contacts = abbree.rx_group_contacts(profile)
        for kind, label in OTHER.items():
            for index, (version, record) in enumerate(records.get(kind, ())):
                name = abbree.decode_name(kind, record)
                fields = [("name", "Ime", name)]
                members = ""
                if kind == abbree.RECORD_RX_GROUP and len(record) == 68 and record[2] <= 16:
                    members = ", ".join(f"{group_contacts.get(cid, '')} #{cid}".strip()
                                        for cid in abbree.rx_group_members(record))
                    fields.append(("members", "Člani", members))
                elif kind == abbree.RECORD_SCAN:
                    try:
                        scan = abbree.scan_members(record)
                    except abbree.AbbreeError:
                        pass  # druge oblike zapisa lahko še vedno preimenujemo
                    else:
                        members = ", ".join(f"{names.get(cid, '')} #{cid}".strip() for cid in scan)
                        fields.append(("members", "Kanali", members))
                        fields.append(("stay_time", "Čas zadržanja (s)", f"{record[39] / 2:g}"))
                        for index, (field, offset) in enumerate(abbree.SCAN_PRIORITY.items(), 1):
                            cid = struct.unpack_from("<H", record, offset)[0]
                            value = abbree.SCAN_PRIORITY_SPECIAL.get(cid, f"{names.get(cid, '')} #{cid}".strip())
                            fields.append((field, f"Prednostni kanal {index}", value))
                        mode = (record[40] >> 3) & 3
                        cid = struct.unpack_from("<H", record, 41)[0]
                        fields.append(("tx_mode", "Oddaja med skeniranjem", abbree.SCAN_TX_MODES.get(mode, f"#{mode}")))
                        fields.append(("tx_channel", "Določeni oddajni kanal", f"{names.get(cid, '')} #{cid}".strip()))
                key = (("scan", record[0]) if (kind == abbree.RECORD_SCAN and version == 0
                                               and len(record) == 75 and record[0] < 128)
                       else ("rec", kind, index))
                other.append((key, (label, name, members), fields))
        station = []
        for record in of_kind(abbree.RECORD_GENERAL)[:1]:
            name, ids = abbree.decode_radio_text(abbree.RECORD_GENERAL, record), abbree.decode_general_ids(record)
            for field, label, value in (("text", "Ime postaje", name), ("device_id", "DMR ID postaje", ids["device_id"]),
                                        ("repeater_id", "ID repetitorja", ids["repeater_id"])):
                station.append((("radio", abbree.RECORD_GENERAL), (label, value), [(field, label, str(value))]))
            for field, label, value in abbree.general_options(record):
                station.append((("radio", abbree.RECORD_GENERAL), (label, value), [(field, label, value)]))
        for record in of_kind(abbree.RECORD_MESSAGE)[:1]:
            text = abbree.decode_radio_text(abbree.RECORD_MESSAGE, record)
            station.append((("radio", abbree.RECORD_MESSAGE), ("Sporočilo ob vklopu", text),
                            [("text", "Sporočilo ob vklopu", text)]))
        return [first, zones, contacts, other, station]

    def paint(self):
        self.data = self.rows()
        for grid, rows in zip(self.grids, self.data):
            selected = grid.selection()
            grid.delete(*grid.get_children())
            for index, (_key, values, _fields) in enumerate(rows):
                grid.insert("", "end", iid=str(index), values=values)
            theme.stripe(grid)
            if selected and grid.exists(selected[0]):
                grid.selection_set(selected[0])
        pending = f" · neshranjene spremembe: {len(self.changes)}" if self.changes else ""
        self.info.set(f'{len(self.current["channels"])} kanalov · {self.original.get("backup", "")}{pending}')
        self.write_button.state(["!disabled"] if self.changes else ["disabled"])

    # ------------------------------------------------------------------ dejanja
    def change(self, key, values):
        """Spremembo doda osnutku; napačna vrednost sproži AbbreeError in osnutek ostane."""
        merged = {**self.changes, key: {**self.changes.get(key, {}), **values}}
        self.set_changes(merged)

    def set_changes(self, merged):
        self.current = abbree.apply_changes(self.original, merged)
        self.changes = merged
        self.paint()

    def add_scan_list(self):
        used = abbree.scan_list_names(self.original).keys() | abbree.scan_list_names(self.current).keys()
        number = next((i for i in range(128) if i not in used), None)
        if number is None:
            raise abbree.AbbreeError("V osnutku ni prostega ID-ja seznama skeniranja.")
        name = simpledialog.askstring("Nov seznam skeniranja", "Ime seznama", parent=self.window)
        if name is not None:
            if name.strip().casefold() in {label.casefold() for label in abbree.scan_list_names(self.current).values()}:
                raise abbree.AbbreeError("Seznam s tem imenom že obstaja.")
            self.change(("scan", number), {"add": True, "name": name})

    def remove_scan_list(self):
        selected = self.grids[3].selection()
        if not selected:
            raise ValueError("Najprej izberi seznam skeniranja.")
        key, values, _ = self.data[3][int(selected[0])]
        if key[0] != "scan":
            raise ValueError("Izbrani zapis ni podprt seznam skeniranja.")
        if not messagebox.askyesno("Odstrani iz osnutka", f"Odstranim seznam »{values[1]}«?", parent=self.window):
            return
        merged = dict(self.changes)
        if merged.get(key, {}).get("add"):
            merged.pop(key)
        else:
            merged[key] = {"remove": True}
        self.set_changes(merged)

    def edit(self):
        tab = self.book.index(self.book.select())
        selected = self.grids[tab].selection()
        if not selected:
            raise ValueError("Najprej izberi vrstico.")
        key, _values, fields = self.data[tab][int(selected[0])]
        if key[0] == "zone":
            self.edit_zone(key, fields[0][2])
            return
        if key[:2] == ("rec", abbree.RECORD_RX_GROUP) and len(fields) == 2:
            self.edit_rx_group(key, fields[0][2])
            return
        if key[0] == "scan" and len(fields) > 1:
            record = next(record for record in self._records(abbree.RECORD_SCAN) if record[0] == key[1])
            channels = {c["id"]: c["name"] for c in self.current["channels"] if c["id"] < 254}
            self.edit_members(key, fields[0][2], abbree.scan_members(record), channels,
                              "Seznam skeniranja", "Izberi kanale za skeniranje.", fields[2:],
                              {c["id"]: c["name"] for c in self.current["channels"]})
            return
        height = min(620, 125 + 50 * len(fields))
        form, body, footer = theme.sheet(self.window, "Uredi", size=f"460x{height}")
        scroll = theme.ScrollFrame(body)
        scroll.pack(fill="both", expand=True)
        box = scroll.inner
        values = {}
        scan_options = _scan_list_options(self.current) if any(field == "scan_list" for field, _, _ in fields) else {}
        channel_options = {
            "scan_list": scan_options,
            "power": {label: number for number, label in abbree.CHANNEL_POWER.items()},
            "bandwidth": {label: number for number, label in abbree.CHANNEL_BANDWIDTH.items()},
            "squelch": {str(number): number for number in range(10)},
        }
        channel_options.update({field: {label: number for number, label in options.items()}
                                for field, (_, _, _, _, options) in abbree.DMR_CHANNEL_OPTIONS.items()})
        if any(field in abbree.DMR_CHANNEL_REFERENCES for field, _, _ in fields):
            channel_options.update(_dmr_reference_options(self.current))
        for field, label, value in fields:
            ttk.Label(box, text=label, style="Muted.TLabel").pack(anchor="w")
            values[field] = (tk.StringVar(value=value), value)
            if key == ("radio", abbree.RECORD_GENERAL) and field in abbree.GENERAL_OPTIONS:
                entry = ttk.Combobox(box, textvariable=values[field][0],
                                     values=tuple(abbree.GENERAL_OPTIONS[field][2]), state="readonly")
            elif field in channel_options:
                entry = ttk.Combobox(box, textvariable=values[field][0],
                                     values=tuple(channel_options[field]), state="readonly")
            elif field == "timeout":
                entry = ttk.Combobox(box, textvariable=values[field][0],
                                     values=abbree.channel_timeouts(_values[2]), state="readonly")
            else:
                entry = ttk.Entry(box, textvariable=values[field][0], width=34)
            entry.pack(fill="x", pady=(2, 10))
            if len(values) == 1:
                entry.focus_set()
                entry.selection_range(0, "end")

        def apply():
            changed = {field: var.get() for field, (var, old) in values.items() if var.get() != old}
            for field in changed.keys() & channel_options.keys():
                changed[field] = channel_options[field][changed[field]]
            if changed:
                try:
                    self.change(key, changed)
                except (abbree.AbbreeError, ValueError) as error:
                    messagebox.showerror("Spremembe ni mogoče uporabiti", str(error), parent=form)
                    return
            form.destroy()

        ttk.Button(footer, text="Uporabi", style="Accent.TButton", command=apply).pack(side="right")
        form.bind("<Return>", lambda _event: apply())
        form.bind("<Escape>", lambda _event: form.destroy())
        form.bind("<Destroy>", lambda event: self.window.grab_set()
                  if event.widget is form and self.window.winfo_exists() else None)

    def edit_zone(self, key, name):
        """Ime cone, članstvo in vrstni red kanalov."""
        zone = next(z for z in (abbree.decode_zone(r) for r in self._records(abbree.RECORD_ZONE)) if z["id"] == key[1])
        form, box, footer = theme.sheet(self.window, "Cona", "Označi kanale, nato po potrebi spremeni vrstni red.",
                                        "480x600")
        title = tk.StringVar(value=name)
        ttk.Entry(box, textvariable=title).pack(fill="x", pady=(0, 10))
        scroll = theme.ScrollFrame(box)
        scroll.pack(fill="both", expand=True)
        checks = {}
        names = {channel["id"]: channel["name"] for channel in self.current["channels"]}
        order = list(zone["members"])
        ordered = tk.Listbox(box, height=6, exportselection=False)
        ordered.pack(fill="x", pady=(8, 0))

        def display_order(selection=None):
            ordered.delete(0, "end")
            for number in order:
                ordered.insert("end", f"{number}  {names.get(number, '')}")
            if selection is not None:
                ordered.selection_set(selection)
                ordered.see(selection)

        def toggle(number):
            if checks[number].get():
                order.append(number)
            else:
                order.remove(number)
            display_order()

        def move(step):
            selected = ordered.curselection()
            if selected and 0 <= selected[0] + step < len(order):
                index = selected[0]
                target = index + step
                order.insert(target, order.pop(index))
                display_order(target)

        for number, name in sorted(names.items()):
            checks[number] = tk.BooleanVar(value=number in order)
            ttk.Checkbutton(scroll.inner, text=f"{number}  {name}", variable=checks[number],
                            command=lambda number=number: toggle(number)).pack(anchor="w", pady=2)
        display_order()
        ttk.Button(footer, text="Gor", command=lambda: move(-1)).pack(side="left")
        ttk.Button(footer, text="Dol", command=lambda: move(1)).pack(side="left", padx=6)

        def apply():
            values = {}
            if title.get() != zone["name"]:
                values["name"] = title.get()
            if order != zone["members"]:
                values["members"] = order
            if values:
                try:
                    self.change(key, values)
                except abbree.AbbreeError as error:
                    messagebox.showerror("Cone ni mogoče spremeniti", str(error), parent=form)
                    return
            form.destroy()

        ttk.Button(footer, text="Uporabi", style="Accent.TButton", command=apply).pack(side="right")
        form.bind("<Destroy>", lambda event: self.window.grab_set()
                  if event.widget is form and self.window.winfo_exists() else None)

    def edit_rx_group(self, key, name):
        record = self._records(abbree.RECORD_RX_GROUP)[key[2]]
        old = abbree.rx_group_members(record)
        contacts = abbree.rx_group_contacts(self.current)
        self.edit_members(key, name, old, contacts, "Skupina za sprejem", "Izberi skupinske kontakte.")

    def edit_members(self, key, name, old, choices, heading, prompt, scan_fields=(), tx_channels=None):
        form, box, footer = theme.sheet(self.window, heading, prompt, "460x645" if scan_fields else "460x480")
        title = tk.StringVar(value=name)
        ttk.Entry(box, textvariable=title).pack(fill="x", pady=(0, 10))
        priority_options = {label: cid for cid, label in abbree.SCAN_PRIORITY_SPECIAL.items()}
        priority_options.update({f"{label} #{cid}".strip(): cid for cid, label in choices.items()})
        scan_options = {
            "stay_time": {f"{ticks / 2:g}": f"{ticks / 2:g}" for ticks in range(1, 21)},
            "tx_mode": {label: mode for mode, label in abbree.SCAN_TX_MODES.items()},
            "tx_channel": {f"{label} #{cid}".strip(): cid for cid, label in (tx_channels or {}).items()},
        }
        settings = {}
        for field, label, value in scan_fields:
            options = scan_options.get(field, priority_options)
            ttk.Label(box, text=label).pack(anchor="w")
            setting = tk.StringVar(value=value)
            ttk.Combobox(box, textvariable=setting, state="readonly",
                         values=tuple(options)).pack(fill="x", pady=(0, 8))
            settings[field] = setting, value, options
        scroll = theme.ScrollFrame(box)
        scroll.pack(fill="both", expand=True)
        checks = {}
        for cid in dict.fromkeys([*old, *choices]):
            checks[cid] = tk.BooleanVar(value=cid in old)
            ttk.Checkbutton(scroll.inner, text=f"{choices.get(cid, '')} #{cid}".strip(),
                            variable=checks[cid]).pack(anchor="w", pady=2)

        def apply():
            members = [cid for cid, checked in checks.items() if checked.get()]
            changed = {"name": title.get()} if title.get() != name else {}
            if members != old:
                changed["members"] = members
            changed.update({field: options[var.get()] for field, (var, value, options) in settings.items()
                            if var.get() != value})
            try:
                if changed:
                    self.change(key, changed)
            except abbree.AbbreeError as error:
                messagebox.showerror("Seznama ni mogoče spremeniti", str(error), parent=form)
                return
            form.destroy()

        ttk.Button(footer, text="Uporabi", style="Accent.TButton", command=apply).pack(side="right")
        form.bind("<Destroy>", lambda event: self.window.grab_set()
                  if event.widget is form and self.window.winfo_exists() else None)

    def save(self):
        filetypes = [("Osnutek Abbree", "*.abbree")]
        if self.current.get("device_info") and self._records(2):
            filetypes.append(("Izvoz CPS-D", "*.dat"))
        target = filedialog.asksaveasfilename(parent=self.window, defaultextension=".abbree",
                                              filetypes=filetypes,
                                              initialfile="abbree-osnutek.abbree")
        if not target:
            return
        if self.original.get("backup") and Path(target).resolve() == Path(self.original["backup"]).resolve():
            raise ValueError("Izberi novo ime za osnutek, da ohraniš odprto kopijo.")
        target = Path(target)
        if target.suffix.casefold() == ".dat":
            abbree.save_cps_dat(self.current, target)
        else:
            abbree.save_profile(self.current, target)
        self.app.status.set(f"Osnutek shranjen · {target}")

    def export(self):
        target = filedialog.asksaveasfilename(parent=self.window, defaultextension=".csv",
                                              filetypes=[("CSV", "*.csv")], initialfile="abbree-kanali.csv")
        if not target:
            return
        with open(target, "w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, delimiter=";")
            writer.writerow(["Št.", "Kanal", "Vrsta", "Sprejem MHz", "Oddaja MHz", "Ton RX", "Ton TX"])
            writer.writerows(values for _key, values, _fields in self.data[0])
        self.app.status.set(f"Izvoženo: {target}")

    def write(self):
        original, changes = self.original, dict(self.changes)
        details = []
        for title, old_rows, new_rows in zip(
                ("Kanali", "Cone", "Kontakti", "Seznami", "Postaja"), self.rows(original), self.data):
            if title == "Seznami":
                old_lists = {key: (values, fields) for key, values, fields in old_rows}
                new_lists = {key: (values, fields) for key, values, fields in new_rows}
                for key in old_lists.keys() - new_lists.keys():
                    details.append(("remove", "", old_lists[key][0][1], "Odstrani seznam skeniranja."))
                for key in new_lists.keys() - old_lists.keys():
                    details.append(("add", "", new_lists[key][0][1], "Dodaj seznam skeniranja."))
                pairs = ((row, (row[0], *new_lists[row[0]])) for row in old_rows if row[0] in new_lists)
            else:
                pairs = zip(old_rows, new_rows)
            for (key, old_values, old_fields), (_, _, new_fields) in pairs:
                old_fields = {field: value for field, _, value in old_fields}
                if key not in changes:
                    continue
                updated = [f"{label} {razlike.text(old_fields.get(field))} → {razlike.text(value)}"
                           for field, label, value in new_fields if old_fields.get(field) != value]
                if updated:
                    number, name = (old_values[0], old_values[1]) if title == "Kanali" else ("", title)
                    details.append(("change", number, name, ", ".join(updated)))
                if title == "Cone" and "members" in changes[key]:
                    details.append(("change", "", old_values[0], "Člani cone se bodo spremenili."))

        def written(result):
            if self.window.winfo_exists():
                self.original = self.current = result
                self.changes.clear()
                self.paint()
            dialog = self.app.success("Zapisano in preverjeno",
                                      f'Kopija prejšnje vsebine:\n{Path(result["previous_backup"]).name}')
            dialog.bind("<Destroy>", lambda event: refocus(event, dialog))

        def refocus(event, dialog):
            if event.widget is dialog and self.window.winfo_exists():
                self.window.grab_set()

        review = self.app.review_write("Abbree PD880UV", details, lambda job: abbree.write_channels(
            original, changes, progress=lambda v: job.set_progress(v, "Zapisujem …"), restore_on_failure=True),
            backup_progress=5, on_success=written, warnings=list(razlike.warnings({
                channel["id"]: {**channel, "mode": channel["kind"]} for channel in self.current["channels"]})))
        review.bind("<Destroy>", lambda event: refocus(event, review))

    def print_channels(self):
        rows = [(channel["id"], channel["name"], _mhz(channel["rx"]), _mhz(channel["tx"]),
                 printable_tones(channel["rx_tone"], channel["tx_tone"])) for channel in self.current["channels"]]
        self.app.print_channel_rows("Abbree PD880UV", rows, parent=self.window)
