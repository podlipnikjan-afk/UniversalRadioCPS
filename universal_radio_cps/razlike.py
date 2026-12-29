"""Primerjava kanalov in čitljiv opis sprememb pred zapisom."""

LABELS = {
    "name": "ime", "freq": "sprejem", "rx": "sprejem", "tx": "oddaja",
    "rxFrequency": "sprejem", "txFrequency": "oddaja", "mode": "način",
    "tmode": "vrsta tona", "rtone": "oddajni ton", "ctone": "sprejemni ton",
    "dtcs": "oddajna koda tona", "rx_dtcs": "sprejemna koda tona",
    "dtcs_polarity": "polariteta tona", "cross_mode": "toni oddaje in sprejema",
    "rx_tone": "sprejemni ton", "tx_tone": "oddajni ton", "power": "moč",
    "duplex": "način oddaje", "offset": "zamik", "skip": "preskok", "tuning_step": "korak",
    "comment": "opomba", "timeSlot": "časovna reža", "colorCode": "barvna koda",
    "bandwidth": "pasovna širina", "rxOnly": "samo sprejem",
    "color_code": "barvna koda", "slot": "časovna reža", "kind": "vrsta",
}


def channels(before, after):
    """Vrne dodane, izbrisane in spremenjene kanale, poravnane po številki."""
    for number in dict.fromkeys([*before, *after]):
        old, new = before.get(number), after.get(number)
        if old is None:
            yield "add", number, new.get("name", ""), "Dodan kanal"
        elif new is None:
            yield "delete", number, old.get("name", ""), "Izbrisan kanal"
        elif old != new:
            changes = ", ".join(f"{LABELS.get(key, key)} {text(old.get(key))} → {text(new.get(key))}"
                                for key in dict.fromkeys([*old, *new]) if old.get(key) != new.get(key))
            yield "change", number, old.get("name", "") or new.get("name", ""), changes


def text(value):
    if value is None or value == "":
        return "—"
    return str(value).replace(".", ",") if isinstance(value, float) else str(value)


def warnings(channels):
    seen = {}
    for number, channel in channels.items():
        name = channel.get("name", "")
        title = f"Kanal {number} {name}".rstrip()
        rx, tx = channel.get("rx"), channel.get("tx")
        if tx is not None and not (144 <= tx <= 146 or 430 <= tx <= 440):
            yield title, f"Oddaja {text(tx)} MHz je izven 144–146 in 430–440 MHz."
        tone = channel.get("tmode", "")
        if (tone.startswith(("TX ", "RX ")) and "/" not in tone or
                "rx_tone" in channel and bool(channel["rx_tone"]) != bool(channel.get("tx_tone"))):
            yield title, "Ton je nastavljen samo na eni strani."
        if not name.strip():
            yield title, "Ime kanala je prazno."
        if channel.get("mode") == "dmr" and channel.get("colorCode") in ("", None):
            yield title, "Digitalni kanal nima barvne kode."
        pair = (rx, tx, channel.get("tmode"), channel.get("mode"), channel.get("colorCode"), channel.get("timeSlot"))
        if rx is not None and pair in seen:
            yield title, f"Iste frekvence in nastavitve ima tudi kanal {seen[pair]}."
        seen[pair] = number


def fm_pairs(before, after):
    """Primerja FM kanale različnih modelov po frekvencah v obe smeri."""
    fm_modes = {"FM", "NFM", "fm"}
    candidates = {}
    for channel in after.values():
        rx, tx = channel.get("rx"), channel.get("tx")
        if channel.get("mode") in fm_modes and rx is not None and tx is not None:
            candidates.setdefault((rx, tx), []).append(channel)
    for number, old in before.items():
        if old.get("mode") not in fm_modes:
            continue
        for new in candidates.get((old.get("tx"), old.get("rx")), ()):
            name = f"{old['name']} / {new['name']}"
            detail = "RX/TX se ujemata v obe smeri"
            widths = {"Wide": "FM", "Narrow": "FM Narrow"}
            old_width = widths.get(old.get("bandwidth"), "neznano")
            new_width = widths.get(new.get("bandwidth"), "neznano")
            detail += f". Pasovna širina: {old_width} / {new_width}."
            if old.get("rxOnly") is True or new.get("rxOnly") is True:
                detail += " Eden od kanalov je označen samo za sprejem."
            yield "change", number, name, detail
