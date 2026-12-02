"""Draw the DiskWorks icon files from dw_tray.make_icon (the one drawing of the logo):
    assets/diskworks.png   window icon (Linux), 256 px
    assets/diskworks.ico   the Windows .exe and window icon, 16-256 px
    assets/diskworks.icns  the macOS .app icon, 16-1024 px
Run after changing the logo or its colours:   python tools/make_icons.py
"""
import os
import sys

here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, here)
import dw_tray  # noqa: E402

out = os.path.join(here, "assets")
os.makedirs(out, exist_ok=True)
big = dw_tray.make_icon(size=1024)
big.resize((256, 256), resample=1).save(os.path.join(out, "diskworks.png"))
# each ICO size drawn at its own size (crisper than scaling the large one down)
ico_sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
frames = [dw_tray.make_icon(size=n) for n in ico_sizes]
frames[-1].save(os.path.join(out, "diskworks.ico"), format="ICO", sizes=[(n, n) for n in ico_sizes], append_images=frames[:-1])
big.save(os.path.join(out, "diskworks.icns"), format="ICNS")
for n in ("diskworks.png", "diskworks.ico", "diskworks.icns"):
    print(n, os.path.getsize(os.path.join(out, n)), "bytes")
