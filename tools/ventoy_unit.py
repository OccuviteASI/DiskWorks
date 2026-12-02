"""Unit checks for dw_ventoy (Ventoy layout, partition tables, update fix-ups) and dw_catalog
(checksum parsing). Runs anywhere, offline:   python tools/ventoy_unit.py
The expected numbers come from Ventoy 1.1.12's own Ventoy2Disk.sh on a 1 GiB disk, whose
result DiskWorks matched byte for byte (apart from the random disk / partition IDs).
"""
import os
import struct
import sys
import uuid
import re
import zlib

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, here)
import dw_ventoy as v  # noqa: E402
import dw_catalog as c  # noqa: E402

FAILS = []


def check(cond, msg):
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


GiB = 2 * 1024 * 1024   # sectors
print("layout (Ventoy2Disk.sh, 1 GiB)")
m = v.layout(GiB, "mbr")
check((m["p1_start"], m["p1_end"], m["p2_start"], m["p2_end"]) == (2048, 2031615, 2031616, 2097151), f"MBR {m}")
g = v.layout(GiB, "gpt")
check((g["p1_end"], g["p2_start"]) == (2031575, 2031576), f"GPT {g} (partition 2 moved down to a 4 KiB boundary)")
check(all(x["p2_start"] % 8 == 0 and x["p2_end"] - x["p2_start"] + 1 == 65536 for x in (m, g, v.layout(7_811_072 * 4 + 3, "mbr"))), "partition 2 is always 32 MiB and 4 KiB aligned")
try:
    v.layout(68000, "mbr")
    check(False, "a tiny disk is refused")
except RuntimeError:
    check(True, "a tiny disk is refused")

print("sector 0")
boot = bytes(range(256)) * 2
boot = boot[:510] + b"\x55\xaa"
s0 = v.build_sector0(boot, m, b"U" * 16, b"SIGN")
check(len(s0) == 512 and s0[510:] == b"\x55\xaa" and s0[384:400] == b"U" * 16 and s0[440:444] == b"SIGN", "boot code, disk UUID at 384, signature at 440, 55AA")
p1 = struct.unpack_from("<II", s0, 446 + 8)
p2 = struct.unpack_from("<II", s0, 462 + 8)
check(s0[446] == 0x80 and s0[450] == 0x07 and p1 == (2048, 2029568), f"partition 1: active, type 07, {p1}")
check(s0[462] == 0x00 and s0[466] == 0xEF and p2 == (2031616, 65536), f"partition 2: type EF, {p2}")
check(s0[446:478].hex() == "802021000775377e0008000000f81e000075387eef8a088200001f0000000100", "both entries byte-identical to Ventoy2Disk.sh's (CHS included)")
sg = v.build_sector0(boot, g, b"U" * 16, b"SIGN")
check(sg[92] == 0x22 and sg[450] == 0xEE and struct.unpack_from("<II", sg, 454) == (1, GiB - 1), "GPT: protective MBR, byte 92 = 0x22 (core.img at LBA 34)")

print("GPT")
prim, ents, bents, back = v.build_gpt(g, uuid.UUID(int=1))
hdr = bytearray(prim[:92])
crc = struct.unpack_from("<I", hdr, 16)[0]
struct.pack_into("<I", hdr, 16, 0)
check(zlib.crc32(bytes(hdr)) & 0xFFFFFFFF == crc, "primary header CRC")
check(struct.unpack_from("<I", prim, 88)[0] == zlib.crc32(ents) & 0xFFFFFFFF, "entry array CRC")
check(struct.unpack_from("<QQ", prim, 24) == (1, GiB - 1) and struct.unpack_from("<QQ", back, 24) == (GiB - 1, 1), "primary at LBA 1, backup at the last LBA, each pointing at the other")
check(struct.unpack_from("<QQ", prim, 40) == (34, GiB - 34) and struct.unpack_from("<Q", back, 72)[0] == GiB - 33, "usable 34 .. n-34 (as Ventoy), backup entries at n-33")
e2 = ents[128:256]
check(e2[56:70].decode("utf-16-le") == "VTOYEFI" and struct.unpack_from("<Q", e2, 48)[0] == 1 << 63, "partition 2 VTOYEFI with attribute bit 63")
disk = bytearray(GiB * 512 // 1024)    # just enough to hold the start: read_partitions reads LBA 0-2
disk[0:512] = sg
disk[512:1024] = prim
disk[1024:1024 + len(ents)] = ents
pt = v.read_partitions(lambda o, n: bytes(disk[o:o + n]))
check(pt["style"] == "gpt" and [(x["start"], x["count"], x["name"]) for x in pt["parts"]] == [(2048, 2029528, "Ventoy"), (2031576, 65536, "VTOYEFI")], f"read back: {pt['parts']}")
# an older Ventoy left the attribute off: the update sets it and fixes both CRCs
e = bytearray(ents)
struct.pack_into("<Q", e, 128 + 48, 0)
h = bytearray(prim)
struct.pack_into("<I", h, 88, zlib.crc32(bytes(e)) & 0xFFFFFFFF)
h2, e3, fixed = v.fix_gpt_attr(bytes(h), bytes(e))
check(fixed and e3 == ents and h2[:92] == prim[:92], "update: attribute restored, header identical to a fresh one")
check(not v.fix_gpt_attr(prim, ents)[2], "nothing to fix when it is set")

print("core.img placement")
core = bytes([7]) * (1000 * 1024)
lba, data = v._core_for("gpt", core)
check(lba == 34 and len(data) == 2014 * 512 and data[17908 - 34 * 512] == 0x23, "GPT: LBA 34, 2014 sectors, byte 17908 of the disk = 0x23")
lba, data = v._core_for("mbr", core)
check(lba == 1 and len(data) == 2047 * 512 and data[:len(core)] == core, "MBR: LBA 1, 2047 sectors, unchanged")

print("probe on a non-Ventoy disk")
blank = bytearray(4096)
check(v.probe_reader(lambda o, n: bytes(blank[o:o + n]), 8)["ventoy"] is False, "blank disk")
mbr2 = bytearray(4096)
mbr2[0:512] = s0
mbr2[462 + 12:462 + 16] = struct.pack("<I", 1000)     # partition 2 is not 32 MiB
check(v.probe_reader(lambda o, n: bytes(mbr2[o:o + n]) if o < 4096 else bytes(n), GiB)["ventoy"] is False, "two partitions but not Ventoy's sizes")

print("FAT reader")
cache = os.environ.get("VENTOY_DISK_IMG")    # optional: a decompressed ventoy.disk.img
if cache and os.path.isfile(cache):
    img = open(cache, "rb").read()
    info = v.efi_info(lambda o, n: img[o:o + n])
    check(info["version"] and info["secureBoot"] is True, f"ventoy.disk.img: {info}")
else:
    print("  skip (set VENTOY_DISK_IMG to a ventoy.disk.img to check the reader against it)")

print("release names")
check(v.release_files.__doc__ is not None, "release_files documented")
for bad in ("", "../1.0", "1.0;rm", "latest"):
    try:
        v.release_files(here, bad)
        check(False, f"version {bad!r} refused")
    except RuntimeError:
        check(True, f"version {bad!r} refused")

print("ISO paths")
import tempfile
with tempfile.TemporaryDirectory() as d:
    os.makedirs(os.path.join(d, "Linux"))
    os.makedirs(os.path.join(d, "skip"))
    for n in ("a.iso", "Linux/b.img", "notes.txt", "skip/c.iso", "ventoy/ventoy.json"):
        os.makedirs(os.path.dirname(os.path.join(d, n)), exist_ok=True)
        open(os.path.join(d, n), "wb").close()
    open(os.path.join(d, "skip", ".ventoyignore"), "w").close()
    L = v.list_isos(d)
    check([f["rel"] for f in L["files"]] == ["a.iso", "Linux/b.img"] and L["config"], f"boot files only, .ventoyignore honoured: {[f['rel'] for f in L['files']]}")
    for rel in ("../x.iso", "/etc/passwd", ""):
        try:
            v._inside(d, rel)
            check(False, f"{rel!r} refused")
        except RuntimeError:
            check(True, f"{rel!r} outside the drive refused")
    try:
        v.remove_iso(d, "notes.txt")
        check(False, "non-boot file refused")
    except RuntimeError:
        check(True, "only boot files can be removed")

print("catalogue checksums (publishers' real lines)")
gp = "### MD5SUMS:\n0123456789abcdef0123456789abcdef  gparted-live-1.8.1-6-amd64.iso\n### SHA256SUMS:\nd789c38779f0d6f7026c12f44c2c52a04f66e28a1aea7d51f3045ad1bbf28411  gparted-live-1.8.1-6-amd64.iso\n### B2SUMS:\n" + "e" * 128 + "  gparted-live-1.8.1-6-amd64.iso\n"
check(c.parse_sums_sections(gp, "gparted-live-1.8.1-6-amd64.iso") == ("sha256", "d789c38779f0d6f7026c12f44c2c52a04f66e28a1aea7d51f3045ad1bbf28411"), "GParted README: SHA-256 section, BLAKE2 not taken for SHA-512")
check(c.parse_sums_sections("b71b98ba6b92145524cb1a72206b9888a59861ad6fb05d127faf618ca0136891 *systemrescue-13.03-amd64.iso\n", "systemrescue-13.03-amd64.iso")[0] == "sha256", "SystemRescue '<hex> *<file>'")
check(c.parse_sums_sections("5c2c9c4c3c3b3a5692f545e46952cb545c6a2f61  shredos.img\n", "shredos.img") == ("sha1", "5c2c9c4c3c3b3a5692f545e46952cb545c6a2f61"), "ShredOS .sha1")
check(c.parse_sums_sections("# comment\n2206b05c1c7a8ec7a7a4356dd5f811e19c8081d7d5e2bc856f1f3f4059c5fed1 *netboot.xyz.iso\n" + "aa" * 32 + " *netboot.xyz.img\n", "netboot.xyz.iso")[1].startswith("2206b05c"), "netboot.xyz: the right file of several")
check(c.parse_sums("SHA256 (FD14-LiteUSB.zip) = " + "ab" * 32, "FD14-LiteUSB.zip") == ("sha256", "ab" * 32), "BSD style 'SHA256 (file) = hex'")
check(c.parse_sums_sections("ab" * 32 + "  other.iso\n", "wanted.iso") is None, "no line for the file -> none (the download is refused)")
check(max(["1.8.1-3", "1.8.1-6", "1.8.0-9"], key=c.vkey) == "1.8.1-6" and max(["2.06s4", "2.06s10"], key=c.vkey) == "2.06s10", "version order")
check(all(set(e["use"]) <= {"ventoy", "write"} and (e["sums"] or e.get("pick") or e["find"]["kind"] in ("json", "page", "popapi", "vendor", "pagelinks")) for e in c.CATALOG),
      "every catalogue entry has a checksum source (files, the publisher's list, Fedora's / Pop!_OS' JSON, Microsoft's page; vendor-made media are not downloaded)")
check(len({e["id"] for e in c.CATALOG}) == len(c.CATALOG), "catalogue ids are unique")
# a checksum file holding just the hash (TrueNAS) counts only when it is named after the image
_orig_text = c._text
c._text = lambda u, limit=0: "af5c8cea73d6258429aa0cad4b1a30732bd85db36b1ce9ce14a55be8f419d7bc\n"
check(c.find_checksum({"name": "TrueNAS-SCALE-25.10.8.iso", "sums": ["https://x/y/TrueNAS-SCALE-25.10.8.iso.sha256"]})[:2] == ("sha256", "af5c8cea73d6258429aa0cad4b1a30732bd85db36b1ce9ce14a55be8f419d7bc"), "bare hash in <file>.sha256 accepted")
try:
    c.find_checksum({"name": "TrueNAS-SCALE-25.10.8.iso", "sums": ["https://x/y/SHA256SUMS"]})
    check(False, "bare hash in a file not named after the image refused")
except RuntimeError:
    check(True, "bare hash in a file not named after the image refused")
c._text = _orig_text
tn = next(e for e in c.CATALOG if e["id"] == "truenas"); tb = next(e for e in c.CATALOG if e["id"] == "truenas-beta")
check(re.match(tn["match"], "truenas-scale-25.10.8.iso") and not re.match(tn["match"], "truenas-26.0.0-beta.3.iso")
      and re.match(tb["match"], "truenas-26.0.0-beta.3.iso"), "TrueNAS stable / beta file names kept apart")
mt = next(e for e in c.CATALOG if e["id"] == "memtest86plus")
check(re.fullmatch(mt["pick"]["re"], "mt86plus_9.00_x86_64.iso.zip") and not re.fullmatch(mt["pick"]["re"], "mt86plus_9.00_x86_64.grub.iso.zip")
      and not re.fullmatch(mt["pick"]["re"], "mt86plus_9.00_arm64.iso.zip"), "Memtest86+ 9.00: the x86-64 ISO zip, not the grub / ARM ones")
check(c.page_hashes("<tr><td>English 64-bit</td><td>" + "AB" * 32 + "</td></tr>") == {"ab" * 32: "English 64-bit"}, "Microsoft's hash table read")
import json as _json
with tempfile.TemporaryDirectory() as d:
    os.makedirs(os.path.join(d, "ventoy"))
    open(os.path.join(d, "ventoy", "ventoy.json"), "w").write('{"theme": {"x": 1}}')
    c.ventoy_memdisk(d, add="mt86plus_9.00_x86_64.iso")
    cfg = _json.load(open(os.path.join(d, "ventoy", "ventoy.json")))
    check(cfg == {"theme": {"x": 1}, "auto_memdisk": ["/mt86plus_9.00_x86_64.iso"]}, f"auto_memdisk merged into ventoy.json: {cfg}")
    c.ventoy_memdisk(d, remove="mt86plus_9.00_x86_64.iso")
    check(_json.load(open(os.path.join(d, "ventoy", "ventoy.json"))) == {"theme": {"x": 1}, "auto_memdisk": []}, "and taken out again")
    open(os.path.join(d, "ventoy", "ventoy.json"), "w").write("{broken")
    check(c.ventoy_memdisk(d, add="a.iso") and open(os.path.join(d, "ventoy", "ventoy.json")).read() == "{broken", "a broken ventoy.json is left alone")

print("utilities on a stick (updates)")
with tempfile.TemporaryDirectory() as d:
    os.makedirs(os.path.join(d, "tools"))
    for n in ("tools/gparted-live-1.8.1-3-amd64.iso", "FD14LIVE.ISO", "netboot.xyz.iso", "systemrescue-13.03-amd64.iso"):
        open(os.path.join(d, n), "wb").close()
    c.write_stick_record(d, {"systemrescue": {"file": "systemrescue-13.03-amd64.iso", "version": "13.03"},
                             "rescuezilla": {"file": "gone.iso", "version": "2.6.2"}})
    st = c.on_stick(d)
    check(st["gparted"] == {"file": "gparted-live-1.8.1-3-amd64.iso", "rel": "tools/gparted-live-1.8.1-3-amd64.iso", "version": "1.8.1-3", "by": "name", "keep": False}, f"recognised by name in a folder: {st.get('gparted')}")
    check(st["freedos-cd"]["version"] == "1.4" and st["netbootxyz"]["version"] is None, "FreeDOS version from FD14LIVE.ISO; netboot.xyz has none in its name")
    check(st["systemrescue"]["by"] == "record" and "rescuezilla" not in st, "the stick's record wins; a recorded file that is gone is not listed")
    check(not any("diskworks.json" in f["rel"] for f in v.list_isos(d)["files"]), "Ventoy's list does not show DiskWorks' record")
    check(c.up_to_date(st["systemrescue"], {"version": "13.03", "name": "x"}) and not c.up_to_date(st["gparted"], {"version": "1.8.1-6", "name": "x"}), "versions compared")
    check(not c.up_to_date(None, {"version": "1"}), "nothing there -> not up to date")
    check(st["netbootxyz"].get("unknown") and not c.up_to_date(st["netbootxyz"], {"version": "3.0.3", "name": "netboot.xyz.iso"}), "netboot.xyz copied by hand: version unknown -> offered as a replacement")
    check(c.up_to_date({"file": "a.img", "version": None}, {"version": None, "name": "A.IMG"}), "no versions: same file name counts as current")
check(all(re.match(e["match"], "x") is None for e in c.CATALOG if e.get("match")), "patterns do not match stray names")

print()
if FAILS:
    print(f"RESULT: {len(FAILS)} check(s) failed")
    sys.exit(1)
print("RESULT: all checks passed")
