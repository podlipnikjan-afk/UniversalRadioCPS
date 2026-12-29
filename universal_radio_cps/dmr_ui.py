"""Urejevalnik DMR kodnega načrta v domačem oknu: kanali, cone, kontakti, skupine."""
import copy
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import dmr

POWERS = ["", "Max", "High", "Mid", "Low", "Min"]
POWER_LABELS = {"": "Privzeto", "Max": "Največja", "High": "Visoka", "Mid": "Srednja", "Low": "Nizka",
                "Min": "Najmanjša"}
CONTACT_TYPES = {"GroupCall": "Skupina", "PrivateCall": "Oseba", "AllCall": "Vsi"}


def _table(parent, columns, height=14):
    frame = ttk.Frame(parent)
    frame.pack(fill="both", expand=True)
    grid = ttk.Treeview(frame, columns=[c[0] for c in columns], show="headings", selectmode="browse",
                        height=height)
    for key, label, width in columns:
        grid.heading(key, text=label)
        grid.column(key, width=width, minwidth=50, stretch=width >= 160)
    bar = ttk.Scrollbar(frame, orient="vertical", command=grid.yview)
    grid.configure(yscrollcommand=bar.set)
    bar.pack(side="right", fill="y")
    grid.pack(side="left", fill="both", expand=True)
    return grid


def _buttons(parent, *items):
    row = ttk.Frame(parent)
    row.pack(fill="x", pady=(8, 8))
    for label, command in items:
        ttk.Button(row, text=label, command=command).pack(side="left", padx=(0, 7))
    return row


def _dialog(parent, title, size="520x560"):
    window = tk.Toplevel(parent)
    window.title(title)
    window.geometry(size)
    window.transient(parent)
    window.grab_set()
    window.bind("<Escape>", lambda _e: window.destroy())
    area = ttk.Frame(window, padding=18)
    area.pack(fill="both", expand=True)
    area.columnconfigure(1, weight=1)
    return window, area


def _plain(value):
    return "" if value is None or str(value).startswith("!") else str(value)


class DMREditor:
    def __init__(self, desktop, area, plug: dmr.Codeplug, radio: str):
        self.desktop, self.plug, self.radio = desktop, plug, radio
        notebook = ttk.Notebook(area)
        notebook.pack(fill="both", expand=True)
        self.tabs = {}
        for key, label in (("channels", "Kanali"), ("zones", "Cone"), ("contacts", "Kontakti"),
                           ("groups", "Skupine"), ("radio", "ID postaje"), ("settings", "Nastavitve")):
            frame = ttk.Frame(notebook, padding=(4, 8))
            notebook.add(frame, text=label)
            self.tabs[key] = frame
        self.build_channels()
        self.build_zones()
        self.build_contacts()
        self.build_groups()
        self.build_radio_id()
        self.build_settings()

    # ------------------------------------------------------------------ skupno
    def changed(self):
        self.plug.dirty = True
        self.desktop.status.set("Spremembe niso shranjene")

    def guard(self, action):
        try:
            action()
        except Exception as error:  # sporočilo za uporabnika, podrobnosti v dnevniku
            import logging
            logging.exception("DMR urejanje")
            messagebox.showerror("DMR", str(error), parent=self.desktop.root)

    # ------------------------------------------------------------------ kanali
    def build_channels(self):
        tab = self.tabs["channels"]
        _buttons(tab, ("Uredi", lambda: self.guard(self.edit_channel)),
                 ("Dodaj analogni", lambda: self.guard(lambda: self.channel_dialog(None, "fm"))),
                 ("Dodaj DMR", lambda: self.guard(lambda: self.channel_dialog(None, "dmr"))),
                 ("Izbriši", lambda: self.guard(self.delete_channel)),
                 ("Gor", lambda: self.guard(lambda: self.move_channel(-1))),
                 ("Dol", lambda: self.guard(lambda: self.move_channel(1))))
        search = ttk.Frame(tab)
        search.pack(fill="x", pady=(0, 6))
        ttk.Label(search, text="Poišči kanal").pack(side="left", padx=(0, 8))
        self.channel_query = tk.StringVar()
        entry = ttk.Entry(search, textvariable=self.channel_query)
        entry.pack(side="left", fill="x", expand=True)
        ttk.Button(search, text="Počisti", command=lambda: self.channel_query.set("")).pack(side="right", padx=(8, 0))
        ttk.Button(search, text="Primerjaj YAML kopijo",
                   command=lambda: self.guard(self.compare_yaml_backup)).pack(side="right", padx=(8, 0))
        self.channel_diagnostic = tk.StringVar()
        ttk.Label(tab, textvariable=self.channel_diagnostic, wraplength=680,
                  justify="left").pack(anchor="w", fill="x", pady=(0, 6))
        self.channel_table = _table(tab, (("n", "Št.", 50), ("name", "Kanal", 190), ("kind", "Vrsta", 80),
                                          ("rx", "Sprejem", 105), ("tx", "Oddaja", 105),
                                          ("extra", "Ton / reža / kontakt", 260),
                                          ("txstate", "TX · konfiguracija", 155)))
        self.channel_table.bind("<Double-1>", self._edit_from_table)
        self.channel_table.bind("<Return>", self._edit_from_table)
        self.channel_table.bind("<Control-f>", lambda _event: entry.focus_set())
        self._channel_items = set()
        self.channel_query.trace_add("write", lambda *_args: self.fill_channels())
        self.fill_channels()

    def compare_yaml_backup(self):
        """Compare two saved codeplugs without writing or changing radio settings."""
        filename = filedialog.askopenfilename(
            parent=self.desktop.root, title="Izberi YAML kopijo iste postaje",
            filetypes=[("YAML", "*.yaml *.yml")])
        if not filename:
            return
        other = dmr.Codeplug(filename)
        if not isinstance(other.data, dict) or not isinstance(self.plug.data, dict):
            raise ValueError("Datoteka ni veljaven YAML kodni načrt.")
        differing = dmr.diagnostic_yaml_differences(self.plug.data, other.data)
        if differing:
            message = "Različni razdelki: " + ", ".join(differing)
        else:
            message = "Vsi primerjani razdelki YAML se ujemajo."
        messagebox.showinfo(
            "Primerjava kopij",
            message + "\n\nPrimerjava je samo za branje. Ne potrjuje delovanja oddajnika, GPS ali dovoljenja za oddajanje.",
            parent=self.desktop.root)

    def _edit_from_table(self, event):
        if self.channel_table.selection() and (event.keysym == "Return" or self.channel_table.identify_row(event.y)):
            self.guard(self.edit_channel)
        return "break"

    def fill_channels(self):
        table = self.channel_table
        query = self.channel_query.get().strip().casefold().replace(",", ".")
        contacts = self.plug.names("contacts")
        existing, visible = set(), []
        channels = self.plug.channels()
        rx_only = tx_configured = unknown = 0
        for index, (kind, body) in enumerate(channels):
            if kind == "dmr":
                extra = f'TS{str(body.get("timeSlot", "")).replace("TS", "")} · CC {body.get("colorCode", "")}'
                if body.get("contact"):
                    extra += f' · {contacts.get(str(body["contact"]), body["contact"])}'
            else:
                rx, tx = dmr.tone_text(body.get("rxTone")), dmr.tone_text(body.get("txTone"))
                extra = " / ".join(t for t in (tx and "TX " + tx, rx and "RX " + rx) if t)
            values = (
                index + 1, body.get("name", ""), "DMR" if kind == "dmr" else "Analogni",
                dmr.mhz_text(dmr.mhz_value(body.get("rxFrequency")) or 0).replace(" MHz", ""),
                dmr.mhz_text(dmr.mhz_value(body.get("txFrequency")) or 0).replace(" MHz", ""), extra)
            flag = body.get("rxOnly")
            if flag is True:
                rx_only += 1
                state = "Samo RX"
                values = (*values[:4], "Samo RX", values[5])
            elif flag is False and dmr.mhz_value(body.get("txFrequency")):
                tx_configured += 1
                state = "RX/TX v kopiji"
            else:
                unknown += 1
                state = "Ni potrjeno"
            values = (*values, state)
            item = str(index)
            existing.add(item)
            if item not in self._channel_items:
                table.insert("", "end", iid=item, values=values)
            elif tuple(map(str, table.item(item, "values"))) != tuple(map(str, values)):
                table.item(item, values=values)
            if not query or query in " ".join(map(str, values)).casefold():
                visible.append(item)
        if removed := self._channel_items - existing:
            table.delete(*removed)
        self._channel_items = existing
        analog = sum(kind == "fm" for kind, _ in channels)
        digital = sum(kind == "dmr" for kind, _ in channels)
        self.channel_diagnostic.set(
            f"Samodejni pregled kopije: {analog} FM, {digital} DMR | "
            f"{tx_configured} RX/TX, {rx_only} samo RX, {unknown} nepotrjeno. "
            "UV-82HP podpira analogni FM, ne DMR. "
            "RX/TX v kopiji ne potrjuje dovoljenja ali delovanja oddajnika. "
            "Pri Out of band preveri omejitev firmwarea; pregled ničesar ne zapisuje."
            + ("\nZvok (kopija): " + dmr.audio_diagnostic(self.plug.data)
               + ". Mikrofon, zvočnik in dejanski govor niso fizično preverjeni."
               if self.radio in {"openuv380", "opengd77"} else "")
        )
        if list(table.get_children()) != visible:
            table.set_children("", *visible)

    def selected_index(self, table, what="vrstico"):
        selection = table.selection()
        if not selection:
            raise ValueError(f"Najprej izberi {what}.")
        return int(selection[0])

    def edit_channel(self):
        index = self.selected_index(self.channel_table, "kanal")
        kind, body = self.plug.channels()[index]
        self.channel_dialog(index, kind, body)

    def delete_channel(self):
        index = self.selected_index(self.channel_table, "kanal")
        _kind, body = self.plug.channels()[index]
        if not messagebox.askyesno("Izbris kanala", f'Izbrišem kanal »{body.get("name")}«?', default="no",
                                   parent=self.desktop.root):
            return
        channel_id = str(body.get("id"))
        del self.plug.section("channels")[index]
        for zone in self.plug.section("zones"):
            for side in ("A", "B"):
                if zone.get(side):
                    zone[side] = [c for c in zone[side] if str(c) != channel_id]
        for scan in self.plug.section("scanLists"):
            if scan.get("channels"):
                scan["channels"] = [c for c in scan["channels"] if str(c) != channel_id]
        self.changed()
        self.fill_channels()
        self.fill_zones()

    def move_channel(self, step):
        index = self.selected_index(self.channel_table, "kanal")
        items = self.plug.section("channels")
        target = index + step
        if not 0 <= target < len(items):
            return
        items[index], items[target] = items[target], items[index]
        self.changed()
        self.fill_channels()
        self.channel_table.selection_set(str(target))
        self.channel_table.see(str(target))

    def channel_dialog(self, index, kind, body=None):
        body = body if body is not None else {}
        window, area = _dialog(self.desktop.root, "DMR kanal" if kind == "dmr" else "Analogni kanal")
        fields = {}

        def row(label, key, value, choices=None):
            r = len(fields)
            ttk.Label(area, text=label).grid(row=r, column=0, sticky="w", padx=(0, 10), pady=3)
            var = tk.StringVar(value=value)
            widget = (ttk.Combobox(area, textvariable=var, values=choices, state="readonly") if choices
                      else ttk.Entry(area, textvariable=var))
            widget.grid(row=r, column=1, sticky="ew", pady=3)
            fields[key] = var

        rx = dmr.mhz_value(body.get("rxFrequency"))
        tx = dmr.mhz_value(body.get("txFrequency"))
        row("Ime", "name", _plain(body.get("name")))
        row("Sprejem (MHz)", "rx", f"{rx:.5f}".rstrip("0").rstrip(".") if rx else "")
        row("Oddaja (MHz)", "tx", f"{tx:.5f}".rstrip("0").rstrip(".") if tx else "")
        power = _plain(body.get("power"))
        row("Moč", "power", POWER_LABELS.get(power, "Privzeto"), [POWER_LABELS[p] for p in POWERS])
        row("Samo sprejem", "rxOnly", "Da" if body.get("rxOnly") else "Ne", ["Ne", "Da"])
        contacts = {f"{name}": cid for cid, name in self.plug.names("contacts").items()}
        groups = {str(g.get("name")): str(g.get("id")) for g in self.plug.section("groupLists")}
        if kind == "fm":
            row("Pasovna širina", "bandwidth", "Ozka" if body.get("bandwidth", "Narrow") == "Narrow" else "Široka",
                ["Ozka", "Široka"])
            row("Oddajni ton (88.5 ali D023N)", "txTone", dmr.tone_text(body.get("txTone")))
            row("Sprejemni ton", "rxTone", dmr.tone_text(body.get("rxTone")))
        else:
            row("Barvna koda (0–15)", "colorCode", _plain(body.get("colorCode", 1)))
            row("Časovna reža", "timeSlot", str(body.get("timeSlot", "TS1")), ["TS1", "TS2"])
            current = self.plug.names("contacts").get(str(body.get("contact")), "")
            row("Kontakt za oddajo", "contact", current, [""] + list(contacts))
            current_group = next((n for n, gid in groups.items() if gid == str(body.get("groupList"))), "")
            row("Skupina za sprejem", "groupList", current_group, [""] + list(groups))

        def apply():
            try:
                name = fields["name"].get().strip()
                if not name:
                    raise ValueError("Vpiši ime kanala.")
                rx_value = float(fields["rx"].get().replace(",", "."))
                tx_text = fields["tx"].get().strip()
                tx_value = float(tx_text.replace(",", ".")) if tx_text else rx_value
                for value in (rx_value, tx_value):
                    if not 30 <= value <= 1300:
                        raise ValueError("Frekvenca mora biti v MHz, na primer 145.500.")
                target = copy.deepcopy(body) if index is not None else {"id": self.plug.new_id("ch")}
                target["name"] = name[:16]
                target["rxFrequency"] = dmr.mhz_text(rx_value)
                target["txFrequency"] = dmr.mhz_text(tx_value)
                target["rxOnly"] = fields["rxOnly"].get() == "Da"
                chosen_power = next(p for p, label in POWER_LABELS.items() if label == fields["power"].get())
                if chosen_power:
                    target["power"] = chosen_power
                if kind == "fm":
                    target["bandwidth"] = "Narrow" if fields["bandwidth"].get() == "Ozka" else "Wide"
                    target["txTone"] = dmr.tone_parse(fields["txTone"].get())
                    target["rxTone"] = dmr.tone_parse(fields["rxTone"].get())
                    target.setdefault("admit", "Always")
                else:
                    code = int(fields["colorCode"].get())
                    if not 0 <= code <= 15:
                        raise ValueError("Barvna koda mora biti med 0 in 15.")
                    target["colorCode"] = code
                    target["timeSlot"] = fields["timeSlot"].get()
                    target["contact"] = contacts.get(fields["contact"].get()) or None
                    target["groupList"] = groups.get(fields["groupList"].get()) or None
                    target.setdefault("admit", "Always")
                    ids = self.plug.radio_ids()
                    if ids and not target.get("radioId"):
                        target["radioId"] = ids[0]["id"]
                if index is None:
                    self.plug.section("channels").append({kind: target})
                else:
                    self.plug.section("channels")[index][kind] = target
                self.changed()
                self.fill_channels()
                window.destroy()
            except ValueError as error:
                messagebox.showerror("Kanal", str(error), parent=window)

        ttk.Button(area, text="Uporabi", command=apply).grid(row=len(fields), column=1, sticky="e", pady=(14, 0))
        window.bind("<Return>", lambda _e: apply())

    # ------------------------------------------------------------------ cone
    def build_zones(self):
        tab = self.tabs["zones"]
        actions = [("Uredi kanale v coni", lambda: self.guard(self.edit_zone)),
                   ("Nova cona", lambda: self.guard(self.add_zone)),
                   ("Izbriši", lambda: self.guard(self.delete_zone))]
        if self.radio == "openuv380":
            actions.insert(2, ("Cona za dve imeni …", lambda: self.guard(self.display_zone_dialog)))
        _buttons(tab, *actions)
        self.zone_table = _table(tab, (("name", "Cona", 220), ("count", "Kanalov", 90), ("list", "Kanali", 460)))
        self.zone_table.bind("<Double-1>", lambda _e: self.guard(self.edit_zone))
        self.fill_zones()

    def fill_zones(self):
        table = self.zone_table
        table.delete(*table.get_children())
        names = self.plug.names("channels")
        for index, zone in enumerate(self.plug.section("zones")):
            members = [names.get(str(c), str(c)) for c in (zone.get("A") or [])]
            table.insert("", "end", iid=str(index), values=(zone.get("name", ""), len(members),
                                                             ", ".join(members)))

    def display_zone_dialog(self):
        window, area = _dialog(self.desktop.root, "Cona za dvovrstični prikaz", "520x330")
        ttk.Label(area, text="Ime cone").pack(anchor="w")
        name = ttk.Entry(area)
        name.insert(0, "Dva kanala")
        name.pack(fill="x")
        channels = [(str(body["id"]), str(body.get("name", "")))
                    for kind, body in self.plug.channels() if kind == "fm"]
        choices = [f"{label} ({channel_id})" for channel_id, label in channels]
        selectors = []
        for label in ("Zgornja vrstica", "Spodnja vrstica"):
            ttk.Label(area, text=label).pack(anchor="w", pady=(8, 0))
            selector = ttk.Combobox(area, state="readonly", values=choices)
            selector.pack(fill="x")
            selectors.append(selector)

        def apply():
            upper, lower = (selector.current() for selector in selectors)
            if min(upper, lower) < 0:
                raise ValueError("Izberi kanal za obe vrstici.")
            self.plug.add_display_zone(name.get(), channels[upper][0], channels[lower][0])
            self.changed()
            self.fill_zones()
            window.destroy()

        ttk.Button(area, text="Dodaj cono v osnutek", command=lambda: self.guard(apply)).pack(
            anchor="e", pady=(12, 0))

    def add_zone(self):
        self.zone_dialog({"id": self.plug.new_id("zone"), "name": "", "A": [], "B": []}, new=True)

    def edit_zone(self):
        self.zone_dialog(self.plug.section("zones")[self.selected_index(self.zone_table, "cono")])

    def delete_zone(self):
        index = self.selected_index(self.zone_table, "cono")
        zone = self.plug.section("zones")[index]
        if messagebox.askyesno("Izbris cone", f'Izbrišem cono »{zone.get("name")}«? Kanali ostanejo.',
                               default="no", parent=self.desktop.root):
            del self.plug.section("zones")[index]
            self.changed()
            self.fill_zones()

    def zone_dialog(self, zone, new=False):
        window, area = _dialog(self.desktop.root, "Cona", "560x620")
        ttk.Label(area, text="Ime cone").grid(row=0, column=0, sticky="w")
        name = tk.StringVar(value=_plain(zone.get("name")))
        ttk.Entry(area, textvariable=name).grid(row=0, column=1, sticky="ew", pady=(0, 10))
        ttk.Label(area, text="Označi kanale, ki so v coni (Ctrl+klik za več):").grid(
            row=1, column=0, columnspan=2, sticky="w")
        box = tk.Listbox(area, selectmode="extended", height=22, exportselection=False)
        box.grid(row=2, column=0, columnspan=2, sticky="nsew", pady=6)
        area.rowconfigure(2, weight=1)
        channels = [(str(body.get("id")), body.get("name", "")) for _k, body in self.plug.channels()]
        members = [str(c) for c in (zone.get("A") or [])]
        for i, (cid, label) in enumerate(channels):
            box.insert("end", label)
            if cid in members:
                box.selection_set(i)

        def apply():
            if not name.get().strip():
                messagebox.showerror("Cona", "Vpiši ime cone.", parent=window)
                return
            zone["name"] = name.get().strip()[:16]
            chosen = [channels[i][0] for i in box.curselection()]
            # ohrani obstoječi vrstni red, nove dodaj na konec
            zone["A"] = [c for c in members if c in chosen] + [c for c in chosen if c not in members]
            if new:
                self.plug.section("zones").append(zone)
            self.changed()
            self.fill_zones()
            window.destroy()

        ttk.Button(area, text="Uporabi", command=apply).grid(row=3, column=1, sticky="e", pady=(8, 0))

    # ------------------------------------------------------------------ kontakti
    def build_contacts(self):
        tab = self.tabs["contacts"]
        _buttons(tab, ("Uredi", lambda: self.guard(self.edit_contact)),
                 ("Dodaj", lambda: self.guard(lambda: self.contact_dialog(None))),
                 ("Izbriši", lambda: self.guard(self.delete_contact)))
        self.contact_table = _table(tab, (("name", "Ime", 240), ("number", "Številka", 120),
                                          ("type", "Vrsta", 120)))
        self.contact_table.bind("<Double-1>", lambda _e: self.guard(self.edit_contact))
        self.fill_contacts()

    def fill_contacts(self):
        table = self.contact_table
        table.delete(*table.get_children())
        for index, (_kind, body) in enumerate(self.plug.contacts()):
            table.insert("", "end", iid=str(index), values=(
                body.get("name", ""), body.get("number", ""),
                CONTACT_TYPES.get(str(body.get("type")), body.get("type", ""))))

    def edit_contact(self):
        self.contact_dialog(self.selected_index(self.contact_table, "kontakt"))

    def delete_contact(self):
        index = self.selected_index(self.contact_table, "kontakt")
        _kind, body = self.plug.contacts()[index]
        contact_id = str(body.get("id"))
        users = [b.get("name") for _k, b in self.plug.channels() if str(b.get("contact")) == contact_id]
        warning = f"\nUporabljajo ga kanali: {', '.join(users[:6])}" if users else ""
        if not messagebox.askyesno("Izbris kontakta", f'Izbrišem kontakt »{body.get("name")}«?{warning}',
                                   default="no", parent=self.desktop.root):
            return
        del self.plug.section("contacts")[index]
        for _kind, channel in self.plug.channels():
            if str(channel.get("contact")) == contact_id:
                channel["contact"] = None
        for group in self.plug.section("groupLists"):
            if group.get("contacts"):
                group["contacts"] = [c for c in group["contacts"] if str(c) != contact_id]
        self.changed()
        self.fill_contacts()
        self.fill_channels()
        self.fill_groups()

    def contact_dialog(self, index):
        body = self.plug.contacts()[index][1] if index is not None else {}
        window, area = _dialog(self.desktop.root, "Kontakt", "460x250")
        name = tk.StringVar(value=_plain(body.get("name")))
        number = tk.StringVar(value=_plain(body.get("number")))
        kind = tk.StringVar(value=CONTACT_TYPES.get(str(body.get("type", "GroupCall"))))
        for r, (label, var, choices) in enumerate((("Ime", name, None), ("Številka (ID)", number, None),
                                                   ("Vrsta", kind, list(CONTACT_TYPES.values())))):
            ttk.Label(area, text=label).grid(row=r, column=0, sticky="w", padx=(0, 10), pady=3)
            (ttk.Combobox(area, textvariable=var, values=choices, state="readonly") if choices
             else ttk.Entry(area, textvariable=var)).grid(row=r, column=1, sticky="ew", pady=3)

        def apply():
            try:
                if not name.get().strip():
                    raise ValueError("Vpiši ime.")
                value = int(number.get())
                if not 1 <= value <= 16_776_415:
                    raise ValueError("Številka mora biti med 1 in 16776415.")
                target = body if index is not None else {"id": self.plug.new_id("cont")}
                target["name"] = name.get().strip()[:16]
                target["number"] = value
                target["type"] = next(k for k, v in CONTACT_TYPES.items() if v == kind.get())
                target.setdefault("ring", False)
                if index is None:
                    self.plug.section("contacts").append({"dmr": target})
                self.changed()
                self.fill_contacts()
                window.destroy()
            except ValueError as error:
                messagebox.showerror("Kontakt", str(error), parent=window)

        ttk.Button(area, text="Uporabi", command=apply).grid(row=3, column=1, sticky="e", pady=(14, 0))

    # ------------------------------------------------------------------ skupine
    def build_groups(self):
        tab = self.tabs["groups"]
        _buttons(tab, ("Uredi kontakte v skupini", lambda: self.guard(self.edit_group)),
                 ("Nova skupina", lambda: self.guard(
                     lambda: self.group_dialog({"id": self.plug.new_id("grp"), "name": "", "contacts": []}, True))))
        self.group_table = _table(tab, (("name", "Skupina", 220), ("list", "Kontakti", 520)))
        self.group_table.bind("<Double-1>", lambda _e: self.guard(self.edit_group))
        self.fill_groups()

    def fill_groups(self):
        table = self.group_table
        table.delete(*table.get_children())
        names = self.plug.names("contacts")
        for index, group in enumerate(self.plug.section("groupLists")):
            table.insert("", "end", iid=str(index), values=(
                group.get("name", ""), ", ".join(names.get(str(c), str(c)) for c in group.get("contacts") or [])))

    def edit_group(self):
        self.group_dialog(self.plug.section("groupLists")[self.selected_index(self.group_table, "skupino")])

    def group_dialog(self, group, new=False):
        window, area = _dialog(self.desktop.root, "Skupina za sprejem", "520x560")
        name = tk.StringVar(value=_plain(group.get("name")))
        ttk.Label(area, text="Ime").grid(row=0, column=0, sticky="w")
        ttk.Entry(area, textvariable=name).grid(row=0, column=1, sticky="ew", pady=(0, 8))
        box = tk.Listbox(area, selectmode="extended", height=18, exportselection=False)
        box.grid(row=1, column=0, columnspan=2, sticky="nsew")
        area.rowconfigure(1, weight=1)
        contacts = list(self.plug.names("contacts").items())
        members = [str(c) for c in group.get("contacts") or []]
        for i, (cid, label) in enumerate(contacts):
            box.insert("end", label)
            if cid in members:
                box.selection_set(i)

        def apply():
            if not name.get().strip():
                messagebox.showerror("Skupina", "Vpiši ime.", parent=window)
                return
            group["name"] = name.get().strip()[:16]
            group["contacts"] = [contacts[i][0] for i in box.curselection()]
            if new:
                self.plug.section("groupLists").append(group)
            self.changed()
            self.fill_groups()
            window.destroy()

        ttk.Button(area, text="Uporabi", command=apply).grid(row=2, column=1, sticky="e", pady=(8, 0))

    # ------------------------------------------------------------------ ID postaje
    def build_radio_id(self):
        tab = self.tabs["radio"]
        ids = self.plug.radio_ids()
        if not ids:
            ttk.Label(tab, text="Kodni načrt nima DMR ID-ja.").pack(anchor="w")
            return
        body = ids[0]
        name = tk.StringVar(value=_plain(body.get("name")))
        number = tk.StringVar(value=_plain(body.get("number")))
        form = ttk.Frame(tab)
        form.pack(anchor="w", pady=10)
        for r, (label, var) in enumerate((("Klicni znak / ime", name), ("DMR ID", number))):
            ttk.Label(form, text=label).grid(row=r, column=0, sticky="w", padx=(0, 12), pady=4)
            ttk.Entry(form, textvariable=var, width=30).grid(row=r, column=1, pady=4)

        def apply():
            try:
                value = int(number.get())
                if not 1 <= value <= 16_776_415:
                    raise ValueError("DMR ID mora biti med 1 in 16776415.")
                body["name"] = name.get().strip()[:16]
                body["number"] = value
                self.changed()
            except ValueError as error:
                messagebox.showerror("DMR ID", str(error), parent=self.desktop.root)

        ttk.Button(form, text="Uporabi", command=apply).grid(row=2, column=1, sticky="e", pady=(10, 0))

    def build_settings(self):
        tab = self.tabs["settings"]
        settings = self.plug.data.get("settings") or {}
        form = ttk.Frame(tab)
        form.pack(anchor="w", pady=10)
        values = {}
        nested = self.radio == "openuv380"
        fields = ((("boot", "message1"), "Pozdrav ob vklopu · 1. vrstica"),
                  (("boot", "message2"), "Pozdrav ob vklopu · 2. vrstica"),
                  (("audio", "micGain"), "Občutljivost mikrofona"),
                  (("audio", "squelch"), "Zapora šuma")) if nested else (
                  (("introLine1",), "Pozdrav ob vklopu · 1. vrstica"),
                  (("introLine2",), "Pozdrav ob vklopu · 2. vrstica"),
                  (("micLevel",), "Občutljivost mikrofona"),
                  (("squelch",), "Zapora šuma"))
        for index, (key, label) in enumerate(fields):
            section = settings.get(key[0], {}) if len(key) == 2 else settings
            section = section if isinstance(section, dict) else {}
            var = tk.StringVar(value=_plain(section.get(key[-1])))
            values[key] = var
            ttk.Label(form, text=label).grid(row=index, column=0, sticky="w", padx=(0, 12), pady=4)
            ttk.Entry(form, textvariable=var, width=28).grid(row=index, column=1, sticky="ew", pady=4)

        def apply():
            changed = copy.deepcopy(self.plug.data.get("settings") or {})
            for path, var in values.items():
                key = path[-1]
                section = changed.setdefault(path[0], {}) if len(path) == 2 else changed
                if not isinstance(section, dict):
                    raise ValueError("Neveljavna oblika nastavitev.")
                value = var.get().strip()
                if value == _plain(section.get(key)):
                    continue
                if key in {"micLevel", "micGain", "squelch"}:
                    if not value:
                        continue
                    if not value.isdecimal() or not 0 <= int(value) <= 10:
                        raise ValueError("Mikrofon in zaporo šuma vnesi s številko od 0 do 10.")
                    section[key] = int(value)
                elif value or key in section:
                    if len(value) > 16:
                        raise ValueError("Pozdravna vrstica ima lahko največ 16 znakov.")
                    section[key] = value
            self.plug.data["settings"] = changed
            self.changed()

        ttk.Button(form, text="Uporabi", command=lambda: self.guard(apply)).grid(
            row=len(fields), column=1, sticky="e", pady=(10, 0))

        if self.radio == "openuv380":
            gnss = settings.get("gnss")
            gnss = gnss if isinstance(gnss, dict) else {}
            systems = gnss.get("systems")
            systems_text = ", ".join(str(system) for system in systems) if isinstance(systems, list) else "Ni podatka"
            fixed = gnss.get("fixedPositionEnabled")
            fixed_text = "Da" if fixed is True else "Ne" if fixed is False else "Ni podatka"
            ttk.Label(form, text="GNSS (prebrani kodni načrt)").grid(
                row=len(fields) + 1, column=0, columnspan=2, sticky="w", pady=(18, 4))
            ttk.Label(form, text=f"Sistemi: {systems_text} · Fiksni položaj: {fixed_text}",
                      wraplength=480).grid(row=len(fields) + 2, column=0, columnspan=2, sticky="w")
            ttk.Label(form, text="Nastavitev GPS ne potrjuje modula ali satelitskega signala. "
                      "Stanje strojne opreme ni preverjeno.",
                      wraplength=480).grid(row=len(fields) + 3, column=0, columnspan=2, sticky="w", pady=4)
            ttk.Label(form, text="Out of band: strojni frekvenčni razpon ni enak dovoljenemu "
                      "oddajnemu pasu. Omejitve oddajanja v OpenGD77 ostanejo veljavne.",
                      wraplength=480).grid(row=len(fields) + 4, column=0, columnspan=2, sticky="w", pady=4)



def import_analog(plug: dmr.Codeplug, chirp_session, radio: str) -> tuple[int, list[str]]:
    """Doda analogne kanale iz odprte CHIRP datoteke (.img/.csv) v DMR kodni načrt.

    Vrne (dodanih, preskočeni) – preskočeni so kanali zunaj frekvenc ciljne postaje.
    """
    from . import chirp_bridge
    added, skipped = 0, []
    for mem in chirp_bridge.session_dict(chirp_session)["memories"]:
        if mem.get("empty") or mem.get("broken") or not mem.get("freq"):
            continue
        rx = mem["freq"] / 1_000_000
        offset = mem["offset"] / 1_000_000
        tx = {"+": rx + offset, "-": rx - offset, "split": offset}.get(mem["duplex"], rx)
        if not (dmr.in_band(radio, rx) and dmr.in_band(radio, tx)):
            skipped.append(f'{mem["name"] or mem["number"]} ({rx:g} MHz)')
            continue
        body = {"id": plug.new_id("ch"), "name": (mem["name"] or f"CH{mem['number']}")[:16],
                "rxFrequency": dmr.mhz_text(rx), "txFrequency": dmr.mhz_text(tx),
                "rxOnly": mem["duplex"] == "off", "admit": "Always",
                "bandwidth": "Narrow" if mem.get("mode") == "NFM" else "Wide"}
        tmode = mem.get("tmode") or ""
        polarity = mem.get("dtcs_polarity") or "NN"

        def dcs(code, inverted):
            return {"dcs": -int(code) if inverted else int(code)}

        tx_tone = rx_tone = None
        if tmode == "Tone":
            tx_tone = {"ctcss": f"{mem['rtone']:g} Hz"}
        elif tmode == "TSQL":
            tx_tone = rx_tone = {"ctcss": f"{mem['ctone']:g} Hz"}
        elif tmode == "DTCS":
            tx_tone, rx_tone = dcs(mem["dtcs"], polarity[0] == "R"), dcs(mem["dtcs"], polarity[1] == "R")
        elif tmode == "Cross":
            tx_kind, _, rx_kind = (mem.get("cross_mode") or "->").partition("->")
            tx_tone = ({"ctcss": f"{mem['rtone']:g} Hz"} if tx_kind == "Tone"
                       else dcs(mem["dtcs"], polarity[0] == "R") if tx_kind == "DTCS" else None)
            rx_tone = ({"ctcss": f"{mem['ctone']:g} Hz"} if rx_kind == "Tone"
                       else dcs(mem.get("rx_dtcs", mem["dtcs"]), polarity[1] == "R") if rx_kind == "DTCS"
                       else None)
        body["txTone"], body["rxTone"] = tx_tone, rx_tone
        plug.section("channels").append({"fm": body})
        added += 1
    plug.dirty = plug.dirty or bool(added)
    return added, skipped
