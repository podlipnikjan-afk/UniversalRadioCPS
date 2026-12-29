import sys
from pathlib import Path

if "--maintain" in sys.argv:  # urno vzdrževanje v ozadju: brez začetnega zaslona
    try:
        import pyi_splash
        pyi_splash.close()
    except ImportError:
        pass

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from universal_radio_cps.desktop import main

raise SystemExit(main())
