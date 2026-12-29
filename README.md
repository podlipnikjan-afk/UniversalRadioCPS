# UniversalRadioCPS

A Python desktop toolkit for configuring analog and digital radios, working with channel lists and codeplugs, and integrating multiple radio programming backends.

## Features
- Model catalog and serial/USB discovery
- Channel editing, importing/exporting, and backup workflows
- Analog radio programming through CHIRP and custom drivers
- DMR codeplug editing, firmware services, and compatibility tooling
- Local package catalog with SHA-256 integrity verification
- Simulator-based and automated regression tests

## Source edition

This repository contains the standalone source edition, without prebuilt installers, firmware encoding tables, vendor applications, machine-specific automation or local device files. Some hardware operations require separately installed compatible tools; firmware flashing must not be attempted without the required verified resources and a backup. The desktop interface currently uses Slovenian labels.

## Development

Python 3.12 and Tk are recommended; Windows is the main target platform.

```bash
python -m venv .venv
python -m pip install -r requirements.txt
```

Activate the virtual environment before installing dependencies. Install CHIRP from its upstream source; the application uses its Python modules directly and was developed against commit `75918bed1447d3f55476fed48d708a5ebe465d5d`.

```bash
python tools/desktop_entry.py
python -m compileall -q universal_radio_cps tools tests
python -m pytest -m "not gui"
```

Some integrations require the separately obtained qDMR/dmrconf and radio_tool binaries. USB and firmware operations require model-specific drivers and physical hardware. Tests exercising them require the corresponding environment.

Configuration and backups default to local user directories. A custom library or package source can be configured explicitly. No private update server is configured.

## Project structure

- `universal_radio_cps/` — desktop interface, programming backends, catalog, and utilities
- `tests/` — selected independent regression and simulation tests
- `tools/` — desktop entry point and test runner

## Third-party software

See [third-party notices](THIRD_PARTY_NOTICES.md). Use only compatible firmware and follow all applicable radio regulations.

## License

The project source is licensed under the GNU General Public License, version 3 (GPL-3.0-only). See [LICENSE](LICENSE). Third-party software and materials retain their respective licenses.
