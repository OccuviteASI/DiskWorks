"""Utility catalogue (ARCHITECTURE.md §9, decision D-043): bootable tools like Rufus offers
(FreeDOS, Memtest86+, GParted Live, SystemRescue, ...), downloaded on request from each
publisher's own site and checked against the checksum the publisher itself publishes. Nothing
is bundled or mirrored. A download whose checksum cannot be found is refused, never used.

The newest version is looked up each time:
  sf    a SourceForge project's RSS feed (folder names carry the version)
  gh    github.com/<repo>/releases/latest (the redirect names the tag; no API rate limit),
        and the release's asset list for file names that embed a build date
  dir   a plain directory listing (ibiblio for FreeDOS)
Zip-wrapped images (FreeDOS, Memtest86+, Super Grub2 Disk) are unpacked after the zip
itself has been verified. The result is a file in Downloads/DiskWorks that the Image tab
writes to a drive or copies onto a Ventoy drive.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile

SF = "https://downloads.sourceforge.net/project"
UA = "DiskWorks-catalog"
DIGEST_LEN = {32: "md5", 40: "sha1", 64: "sha256", 128: "sha512"}
PREFER = ("sha256", "sha512", "sha1", "md5")

# Each entry: id, name, what it is for, licence, home page, how to find the newest version,
# and how to build the file + checksum URLs from it.  use: "ventoy" (copy onto a Ventoy
# drive), "write" (write to a drive by itself), or both.
CATALOG = [
    {"id": "freedos-usb", "name": "FreeDOS (USB drive)", "licence": "GPL", "home": "https://www.freedos.org/",
     "blurb": "DOS on a USB stick: BIOS and firmware updates, old DOS tools. Writes FreeDOS's own LiteUSB image; copy your tools onto it afterwards.",
     "find": {"kind": "dir", "url": "https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/", "re": r'href="(\d+\.\d+)/"'},
     "file": "https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/{v}/FD{vv}-LiteUSB.zip",
     "sums": ["https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/{v}/verify.txt",
              "https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/{v}/VERIFY.TXT",
              "https://www.freedos.org/download/verify.txt"],
     "member": r"\.img$", "use": ["write"]},
    {"id": "freedos-cd", "name": "FreeDOS (LiveCD, for Ventoy)", "licence": "GPL", "home": "https://www.freedos.org/",
     "blurb": "The FreeDOS live/installer ISO; boots from a Ventoy drive.",
     "find": {"kind": "dir", "url": "https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/", "re": r'href="(\d+\.\d+)/"'},
     "file": "https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/{v}/FD{vv}-LiveCD.zip",
     "sums": ["https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/{v}/verify.txt",
              "https://www.ibiblio.org/pub/micro/pc-stuff/freedos/files/distributions/{v}/VERIFY.TXT",
              "https://www.freedos.org/download/verify.txt"],
     "member": r"\.iso$", "use": ["ventoy"]},
    {"id": "memtest86plus", "name": "Memtest86+", "licence": "GPL-2.0", "home": "https://www.memtest.org/",
     "blurb": "Memory (RAM) tester; boots on BIOS and UEFI.",
     "find": {"kind": "gh", "repo": "memtest86plus/memtest86plus", "strip": "v"},
     # 9.00 renamed the x86 file (mt86plus_9.00_x86_64.iso.zip): take the name from the publisher's list
     "pick": {"sums": "https://memtest.org/download/v{v}/sha256sum.txt", "re": r"mt86plus_(?P<v>[\d.]+)_x86_64\.iso\.zip"},
     "sums": [],
     "member": r"\.iso$", "use": ["ventoy", "write"]},
    {"id": "gparted", "name": "GParted Live", "licence": "GPL", "home": "https://gparted.org/",
     "blurb": "Partition editor on a small Linux live system.",
     "find": {"kind": "sf", "project": "gparted", "path": "/gparted-live-stable", "re": r"/gparted-live-stable/(\d+\.\d+\.\d+-\d+)/"},
     "file": SF + "/gparted/gparted-live-stable/{v}/gparted-live-{v}-amd64.iso",
     "sums": [SF + "/gparted/gparted-live-stable/{v}/gparted-live-{v}-README.md", SF + "/gparted/gparted-live-stable/{v}/CHECKSUMS.TXT"],
     "use": ["ventoy", "write"]},
    {"id": "systemrescue", "name": "SystemRescue", "licence": "GPL", "home": "https://www.system-rescue.org/",
     "blurb": "Linux rescue toolkit: file system repair, data recovery, partitioning, networking.",
     "find": {"kind": "sf", "project": "systemrescuecd", "path": "/sysresccd-x86", "re": r"/sysresccd-x86/(\d+\.\d+)/"},
     "file": SF + "/systemrescuecd/sysresccd-x86/{v}/systemrescue-{v}-amd64.iso",
     "sums": [SF + "/systemrescuecd/sysresccd-x86/{v}/systemrescue-{v}-amd64.iso.sha256"],
     "use": ["ventoy", "write"]},
    {"id": "rescuezilla", "name": "Rescuezilla", "licence": "GPL-3.0", "home": "https://rescuezilla.com/",
     "blurb": "Point-and-click disk backup, restore and cloning (Clonezilla-compatible).",
     "find": {"kind": "gh", "repo": "rescuezilla/rescuezilla", "asset": r"rescuezilla-[\d.]+-64bit\.(\w+)\.iso", "prefer": ["resolute", "questing", "noble"]},
     "file": "https://github.com/rescuezilla/rescuezilla/releases/download/{tag}/{asset}",
     "sums": ["https://github.com/rescuezilla/rescuezilla/releases/download/{tag}/SHA256SUM"],
     "use": ["ventoy", "write"]},
    {"id": "shredos", "name": "ShredOS (nwipe)", "licence": "GPL-2.0", "home": "https://github.com/PartialVolume/shredos.x86_64",
     "blurb": "Securely erases whole drives (nwipe). Boot it, pick the drives, wipe.",
     "find": {"kind": "gh", "repo": "PartialVolume/shredos.x86_64", "asset": r"shredos-[^\"/]*_x86-64_v[\d.]+_\d{8}\.img"},
     "file": "https://github.com/PartialVolume/shredos.x86_64/releases/download/{tag}/{asset}",
     "sums": ["https://github.com/PartialVolume/shredos.x86_64/releases/download/{tag}/{asset}.sha1"],
     "use": ["ventoy", "write"]},
    {"id": "supergrub2", "name": "Super Grub2 Disk", "licence": "GPL-3.0", "home": "https://www.supergrubdisk.org/",
     "blurb": "Finds and boots installed systems whose boot loader is broken.",
     "find": {"kind": "sf", "project": "supergrub2", "path": "/", "re": r"^/(\d+\.\d+s\d+)/"},
     "file": SF + "/supergrub2/{v}/super_grub2_disk_{v}/supergrub2-{v}-multiarch-USB.img.zip",
     "sums": [SF + "/supergrub2/{v}/super_grub2_disk_{v}/supergrub2-{v}-multiarch-USB.img.zip.sha256"],
     "member": r"\.img$", "use": ["write"]},
    {"id": "netbootxyz", "name": "netboot.xyz", "licence": "Apache-2.0", "home": "https://netboot.xyz/",
     "blurb": "A tiny menu that installs or runs dozens of systems and tools over the network.",
     "find": {"kind": "gh", "repo": "netbootxyz/netboot.xyz"},
     "file": "https://github.com/netbootxyz/netboot.xyz/releases/download/{tag}/netboot.xyz.iso",
     "sums": ["https://github.com/netbootxyz/netboot.xyz/releases/download/{tag}/netboot.xyz-sha256-checksums.txt"],
     "use": ["ventoy", "write"]},
]

# Operating systems (0.5.3). Each publisher's own checksum list names the current ISO, so
# DiskWorks takes the file name from it ("pick") rather than predicting it; the series
# folder (Ubuntu LTS, Mint, Rocky, Alma) or Fedora's releases.json give the newest release.
OS_CATALOG = [
    {"id": "ubuntu-desktop", "group": "os", "name": "Ubuntu Desktop (LTS)", "licence": "free software", "home": "https://ubuntu.com/",
     "blurb": "The newest long-term-support release of Ubuntu's desktop.",
     "find": {"kind": "series", "url": "https://releases.ubuntu.com/", "re": r'href="(\d\d\.04)/"', "lts": True},
     "pick": {"sums": "https://releases.ubuntu.com/{v}/SHA256SUMS", "re": r"ubuntu-(?P<v>[\d.]+)-desktop-amd64\.iso"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^ubuntu-(?P<v>[\d.]+)-desktop-amd64\.iso$"},
    {"id": "ubuntu-server", "group": "os", "name": "Ubuntu Server (LTS)", "licence": "free software", "home": "https://ubuntu.com/server",
     "blurb": "The newest long-term-support release of Ubuntu Server.",
     "find": {"kind": "series", "url": "https://releases.ubuntu.com/", "re": r'href="(\d\d\.04)/"', "lts": True},
     "pick": {"sums": "https://releases.ubuntu.com/{v}/SHA256SUMS", "re": r"ubuntu-(?P<v>[\d.]+)-live-server-amd64\.iso"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^ubuntu-(?P<v>[\d.]+)-live-server-amd64\.iso$"},
    {"id": "debian-netinst", "group": "os", "name": "Debian (network installer)", "licence": "free software", "home": "https://www.debian.org/",
     "blurb": "Debian stable's small installer; fetches the rest during installation.",
     "find": {"kind": "none"},
     "pick": {"sums": "https://cdimage.debian.org/debian-cd/current/amd64/iso-cd/SHA256SUMS", "re": r"debian-(?P<v>[\d.]+)-amd64-netinst\.iso"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^debian-(?P<v>[\d.]+)-amd64-netinst\.iso$"},
    {"id": "debian-live-gnome", "group": "os", "name": "Debian Live (GNOME)", "licence": "free software", "home": "https://www.debian.org/",
     "blurb": "Debian stable as a live desktop you can try and install.",
     "find": {"kind": "none"},
     "pick": {"sums": "https://cdimage.debian.org/debian-cd/current-live/amd64/iso-hybrid/SHA256SUMS", "re": r"debian-live-(?P<v>[\d.]+)-amd64-gnome\.iso"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^debian-live-(?P<v>[\d.]+)-amd64-gnome\.iso$"},
    {"id": "debian-live-kde", "group": "os", "name": "Debian Live (KDE Plasma)", "licence": "free software", "home": "https://www.debian.org/",
     "blurb": "Debian stable as a live KDE desktop you can try and install.",
     "find": {"kind": "none"},
     "pick": {"sums": "https://cdimage.debian.org/debian-cd/current-live/amd64/iso-hybrid/SHA256SUMS", "re": r"debian-live-(?P<v>[\d.]+)-amd64-kde\.iso"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^debian-live-(?P<v>[\d.]+)-amd64-kde\.iso$"},
    {"id": "fedora-workstation", "group": "os", "name": "Fedora Workstation", "licence": "free software", "home": "https://fedoraproject.org/",
     "blurb": "Fedora's GNOME desktop, live.",
     "find": {"kind": "json", "url": "https://fedoraproject.org/releases.json", "fields": {"arch": "x86_64", "variant": "Workstation"}, "link": r"Workstation-Live-[\d.-]+\.x86_64\.iso$"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^fedora-workstation-live-(?P<v>\d+)-[\d.]+\.x86_64\.iso$"},
    {"id": "fedora-kde", "group": "os", "name": "Fedora KDE Plasma Desktop", "licence": "free software", "home": "https://fedoraproject.org/kde/",
     "blurb": "Fedora with the KDE Plasma desktop, live.",
     "find": {"kind": "json", "url": "https://fedoraproject.org/releases.json", "fields": {"arch": "x86_64", "variant": "KDE"}, "link": r"KDE-Desktop-Live-[\d.-]+\.x86_64\.iso$"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^fedora-kde-desktop-live-(?P<v>\d+)-[\d.]+\.x86_64\.iso$"},
    {"id": "mint-cinnamon", "group": "os", "name": "Linux Mint (Cinnamon)", "licence": "free software", "home": "https://linuxmint.com/",
     "blurb": "Linux Mint's flagship desktop, live.",
     "find": {"kind": "series", "url": "https://mirrors.edge.kernel.org/linuxmint/stable/", "re": r'href="(\d+(?:\.\d+)?)/"'},
     "pick": {"sums": "https://mirrors.edge.kernel.org/linuxmint/stable/{v}/sha256sum.txt", "re": r"linuxmint-(?P<v>[\d.]+)-cinnamon-64bit\.iso"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^linuxmint-(?P<v>[\d.]+)-cinnamon-64bit\.iso$"},
    {"id": "arch", "group": "os", "name": "Arch Linux", "licence": "free software", "home": "https://archlinux.org/",
     "blurb": "The monthly Arch Linux installation image.",
     "find": {"kind": "none"},
     "pick": {"sums": "https://geo.mirror.pkgbuild.com/iso/latest/sha256sums.txt", "re": r"archlinux-(?P<v>\d{4}\.\d\d\.\d\d)-x86_64\.iso"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^archlinux-(?P<v>\d{4}\.\d\d\.\d\d)-x86_64\.iso$"},
    {"id": "opensuse-tumbleweed", "group": "os", "name": "openSUSE Tumbleweed", "licence": "free software", "home": "https://get.opensuse.org/tumbleweed/",
     "blurb": "openSUSE's rolling release (full installer DVD).",
     "find": {"kind": "none"},
     "pick": {"sums": "https://download.opensuse.org/tumbleweed/iso/openSUSE-Tumbleweed-DVD-x86_64-Current.iso.sha256",
              "re": r"openSUSE-Tumbleweed-DVD-x86_64-Snapshot(?P<v>\d{8})-Media\.iso"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^opensuse-tumbleweed-dvd-x86_64-snapshot(?P<v>\d{8})-media\.iso$"},
    {"id": "rocky-minimal", "group": "os", "name": "Rocky Linux (minimal)", "licence": "free software", "home": "https://rockylinux.org/",
     "blurb": "Enterprise Linux, compatible with RHEL: the minimal installer.",
     "find": {"kind": "series", "url": "https://download.rockylinux.org/pub/rocky/", "re": r'href="(\d+\.\d+)/"'},
     "pick": {"sums": "https://download.rockylinux.org/pub/rocky/{v}/isos/x86_64/CHECKSUM", "re": r"Rocky-(?P<v>\d+\.\d+)-\d+\.\d+-x86_64-minimal\.iso"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^rocky-(?P<v>\d+\.\d+)-\d+\.\d+-x86_64-minimal\.iso$"},
    {"id": "alma-minimal", "group": "os", "name": "AlmaLinux (minimal)", "licence": "free software", "home": "https://almalinux.org/",
     "blurb": "Enterprise Linux, compatible with RHEL: the minimal installer.",
     "find": {"kind": "series", "url": "https://repo.almalinux.org/almalinux/", "re": r'href="(\d+\.\d+)/"'},
     "pick": {"sums": "https://repo.almalinux.org/almalinux/{v}/isos/x86_64/CHECKSUM", "re": r"AlmaLinux-(?P<v>\d+\.\d+)-x86_64-minimal\.iso"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^almalinux-(?P<v>\d+\.\d+)-x86_64-minimal\.iso$"},
    {"id": "proxmox-ve", "group": "os", "name": "Proxmox VE", "licence": "AGPL-3.0", "home": "https://www.proxmox.com/proxmox-virtual-environment/",
     "blurb": "Virtualisation server (KVM and containers) installer.",
     "find": {"kind": "none"},
     "pick": {"sums": "https://enterprise.proxmox.com/iso/SHA256SUMS", "re": r"proxmox-ve_(?P<v>[\d.]+-\d+)\.iso"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^proxmox-ve_(?P<v>[\d.]+-\d+)\.iso$"},
    {"id": "windows11", "group": "os", "name": "Windows 11 (x64)", "licence": "Microsoft licence; needs a product key", "home": "https://www.microsoft.com/software-download/windows11",
     "blurb": "Download the ISO from Microsoft's page yourself, then let DiskWorks check it against the SHA-256 Microsoft publishes there and put it on the stick. Boots from Ventoy.",
     "find": {"kind": "page", "url": "https://www.microsoft.com/en-us/software-download/windows11", "re": r"Version (\d\dH\d)"},
     "manual": True, "sums": [], "use": ["ventoy"], "match": r"^win11_(?P<v>\d\dh\d)_[\w().-]*\.iso$"},
]
CATALOG += OS_CATALOG


# Gaming distributions, Kali, Clonezilla (0.5.5) and rescue media made with a vendor's own app.
EXTRA_CATALOG = [
    {"id": "clonezilla", "name": "Clonezilla Live", "licence": "GPL", "home": "https://clonezilla.org/",
     "blurb": "Disk and partition imaging and cloning (backup, restore, mass deployment).",
     "find": {"kind": "sf", "project": "clonezilla", "path": "/clonezilla_live_stable", "re": r"/clonezilla_live_stable/(\d+\.\d+\.\d+-\d+)/"},
     "file": SF + "/clonezilla/clonezilla_live_stable/{v}/clonezilla-live-{v}-amd64.iso",
     "sums": ["https://clonezilla.org/downloads/stable/data/CHECKSUMS.TXT"],
     "use": ["ventoy", "write"], "match": r"^clonezilla-live-(?P<v>[\d.]+-\d+)-amd64\.iso$", "label": r"^(?P<v>\d+\.\d+\.\d+-\d+)-amd64$"},
    {"id": "acronis", "name": "Acronis bootable media", "licence": "commercial", "home": "https://www.acronis.com/en/support/documentation/",
     "blurb": "Acronis does not publish a rescue ISO to download: make one with Acronis' Rescue Media Builder (in Acronis True Image / Cyber Protect), then add that ISO here.",
     "find": {"kind": "vendor"}, "vendor": True, "sums": [], "use": ["ventoy", "write"], "match": r"^acronis[\w .()-]*\.iso$"},
    {"id": "macrium", "name": "Macrium Reflect rescue media", "licence": "commercial", "home": "https://www.macrium.com/products/home",
     "blurb": "Macrium does not publish a rescue ISO to download: make one with Macrium Reflect's Rescue Media Builder (Create ISO file), then add that ISO here.",
     "find": {"kind": "vendor"}, "vendor": True, "sums": [], "use": ["ventoy", "write"], "match": r"^(macrium|reflect)[\w .()-]*\.iso$"},
    {"id": "pop-os", "group": "gaming", "name": "Pop!_OS (Intel / AMD graphics)", "licence": "free software", "home": "https://system76.com/pop/",
     "blurb": "System76's Ubuntu-based desktop, popular for gaming.",
     "find": {"kind": "popapi", "channel": ["generic", "intel"]},   # 26.04 calls it "generic", 24.04 "intel"
     "sums": [], "use": ["ventoy", "write"], "match": r"^pop-os_(?P<v>[\d.]+)_amd64_(?:intel|generic)_(?P<b>\d+)\.iso$", "mver": "{v} build {b}", "label": r"^Pop_OS (?P<v>[\d.]+) amd64(?! Nvidia)"},
    {"id": "pop-os-nvidia", "group": "gaming", "name": "Pop!_OS (NVIDIA graphics)", "licence": "free software", "home": "https://system76.com/pop/",
     "blurb": "Pop!_OS with NVIDIA's driver included.",
     "find": {"kind": "popapi", "channel": ["nvidia"]},
     "sums": [], "use": ["ventoy", "write"], "match": r"^pop-os_(?P<v>[\d.]+)_amd64_nvidia_(?P<b>\d+)\.iso$", "mver": "{v} build {b}", "label": r"^Pop_OS (?P<v>[\d.]+) amd64 Nvidia"},
    {"id": "cachyos", "group": "gaming", "name": "CachyOS (desktop)", "licence": "free software", "home": "https://cachyos.org/",
     "blurb": "Arch-based, tuned for performance and gaming.",
     "find": {"kind": "series", "url": "https://mirror.cachyos.org/ISO/desktop/", "re": r'href="(\d{6})/"'},
     "pick": {"sums": "https://mirror.cachyos.org/ISO/desktop/{v}/cachyos-desktop-linux-{v}.iso.sha256", "re": r"cachyos-desktop-linux-(?P<v>\d{6})\.iso"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^cachyos-desktop-linux-(?P<v>\d{6})\.iso$", "label": r"^COS_\d{6}$"},
    {"id": "cachyos-handheld", "group": "gaming", "name": "CachyOS (handheld edition)", "licence": "free software", "home": "https://cachyos.org/",
     "blurb": "CachyOS for the Steam Deck, ROG Ally, Legion Go and other handhelds.",
     "find": {"kind": "series", "url": "https://mirror.cachyos.org/ISO/handheld/", "re": r'href="(\d{6})/"'},
     "pick": {"sums": "https://mirror.cachyos.org/ISO/handheld/{v}/cachyos-handheld-linux-{v}.iso.sha256", "re": r"cachyos-handheld-linux-(?P<v>\d{6})\.iso"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^cachyos-handheld-linux-(?P<v>\d{6})\.iso$"},
    {"id": "bazzite", "group": "gaming", "name": "Bazzite (desktop)", "licence": "free software", "home": "https://bazzite.gg/",
     "blurb": "Fedora-based gaming system with Steam built in (AMD / Intel graphics).",
     "find": {"kind": "none"},
     "pick": {"sums": "https://download.bazzite.gg/bazzite-stable-amd64.iso-CHECKSUM", "re": r"bazzite-stable-amd64\.iso", "version": "modified"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^bazzite-stable-amd64\.iso$", "fixedname": True, "label": r"^bazzite-x86_64-stable$"},
    {"id": "bazzite-nvidia", "group": "gaming", "name": "Bazzite (NVIDIA graphics)", "licence": "free software", "home": "https://bazzite.gg/",
     "blurb": "Bazzite for PCs with recent NVIDIA graphics.",
     "find": {"kind": "none"},
     "pick": {"sums": "https://download.bazzite.gg/bazzite-nvidia-open-stable-amd64.iso-CHECKSUM", "re": r"bazzite-nvidia-open-stable-amd64\.iso", "version": "modified"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^bazzite-nvidia-open-stable-amd64\.iso$", "fixedname": True},
    {"id": "bazzite-deck", "group": "gaming", "name": "Bazzite Deck (handheld / living room)", "licence": "free software", "home": "https://bazzite.gg/",
     "blurb": "Bazzite that boots into Steam's gaming mode, for the Steam Deck, other handhelds and HTPCs.",
     "find": {"kind": "none"},
     "pick": {"sums": "https://download.bazzite.gg/bazzite-deck-stable-amd64.iso-CHECKSUM", "re": r"bazzite-deck-stable-amd64\.iso", "version": "modified"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^bazzite-deck-stable-amd64\.iso$", "fixedname": True},
    {"id": "kali", "group": "os", "name": "Kali Linux (installer)", "licence": "free software", "home": "https://www.kali.org/",
     "blurb": "Security testing and forensics distribution.",
     "find": {"kind": "none"},
     "pick": {"sums": "https://cdimage.kali.org/current/SHA256SUMS", "re": r"kali-linux-(?P<v>[\d.]+)-installer-amd64\.iso"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^kali-linux-(?P<v>[\d.]+)-installer-amd64\.iso$", "label": r"^Kali Linux amd64"},
]
CATALOG += EXTRA_CATALOG

# TrueNAS (0.5.9): the stable ISO is linked from TrueNAS' download page; previews come from the
# head of download.sys.truenas.net's listing (the -BETA / -RC folders sort first, so the first
# megabyte of the 11 MB page holds them). Each ISO has a <file>.sha256 holding just the hash.
CATALOG += [
    {"id": "truenas", "group": "os", "name": "TrueNAS Community Edition", "licence": "free software", "home": "https://www.truenas.com/truenas-community-edition/",
     "blurb": "Network storage (NAS) on ZFS, with apps and virtual machines — the newest stable release.",
     "find": {"kind": "pagelinks", "url": "https://www.truenas.com/download-truenas-community-edition/",
              "re": r"(https://download\.sys\.truenas\.net/[\w./-]+/TrueNAS(?:-SCALE)?-(?P<v>\d+\.\d+(?:\.\d+)*)\.iso)\b"},
     "sums": [], "use": ["ventoy", "write"], "match": r"^truenas(?:-scale)?-(?P<v>\d+\.\d+(?:\.\d+)*)\.iso$"},
    {"id": "truenas-beta", "group": "os", "name": "TrueNAS (beta / release candidate)", "licence": "free software", "home": "https://www.truenas.com/",
     "blurb": "The next TrueNAS release, as a beta or release candidate: for trying it out, not for data you rely on.",
     "find": {"kind": "pagelinks", "url": "https://download.sys.truenas.net/", "limit": 1 << 20,
              "re": r'href="(TrueNAS(?:-SCALE)?-[\w]+-(?:BETA|RC)/[\w.-]+/TrueNAS(?:-SCALE)?-(?P<v>\d+\.\d+\.\d+-(?:BETA|RC)\.\d+)\.iso)"'},
     "sums": [], "use": ["ventoy", "write"], "match": r"^truenas(?:-scale)?-(?P<v>\d+\.\d+\.\d+-(?:beta|rc)\.\d+)\.iso$"},
]


# How each utility's file is recognised on a Ventoy stick it was copied to by hand (lower-case
# file name; group v, or mver built from the groups, is the version when the name carries one).
MATCH = {
    "freedos-cd": {"match": r"^fd(?P<a>\d)(?P<b>\d+)live\.iso$", "mver": "{a}.{b}"},
    # Ventoy boots Memtest86+ 9.00 under BIOS only in memdisk mode (checked in QEMU): listed in auto_memdisk
    "memtest86plus": {"match": r"^(mt86plus_(?P<v>[\d.]+)_\w+|memtest[\w.-]*)\.iso$", "fixedname": True, "memdisk": True},
    "gparted": {"match": r"^gparted-live-(?P<v>[\d.]+-\d+)-amd64\.iso$"},
    "systemrescue": {"match": r"^systemrescue-(?P<v>[\d.]+)-amd64\.iso$"},
    "rescuezilla": {"match": r"^rescuezilla-(?P<v>[\d.]+)-64bit\.\w+\.iso$"},
    "shredos": {"match": r"^shredos-[\w.-]*_x86-64_v[\d.]+_\d{8}\.(img|iso)$"},
    "netbootxyz": {"match": r"^netboot\.xyz\.iso$", "fixedname": True},   # same name in every release
}
for _e in CATALOG:
    _e.update(MATCH.get(_e["id"], {}))

LABELS = {   # ISO volume labels (read from the current ISOs): recognise renamed files
    "gparted": r"^GParted-live$", "systemrescue": r"^RESCUE(?P<a>\d\d)(?P<b>\d\d)$",
    "ubuntu-desktop": r"^Ubuntu (?P<v>[\d.]+) LTS amd64$", "ubuntu-server": r"^Ubuntu-Server (?P<v>[\d.]+) LTS amd64$",
    "debian-netinst": r"^Debian (?P<v>[\d.]+) amd64 n$", "mint-cinnamon": r"^Linux Mint (?P<v>[\d.]+) Cinnamon 64-bit$",
    "arch": r"^ARCH_\d{6}$", "rocky-minimal": r"^Rocky-(?P<a>\d+)-(?P<b>\d+)-x86_64-dvd$", "alma-minimal": r"^AlmaLinux-(?P<a>\d+)-(?P<b>\d+)-x86_64-dvd$",
    "proxmox-ve": r"^PVE$", "fedora-workstation": r"^Fedora-WS-Live-(?P<v>\d+)", "fedora-kde": r"^Fedora-KDE-Live-(?P<v>\d+)",
    "opensuse-tumbleweed": r"^openSUSE-Tumbleweed-DVD-x86_64", "freedos-cd": r"^FD(?P<a>\d)(?P<b>\d+)-LiveCD$",
}
LABEL_VER = {"freedos-cd": "{a}.{b}", "systemrescue": "{a}.{b}", "rocky-minimal": "{a}.{b}", "alma-minimal": "{a}.{b}"}
for _e in CATALOG:
    if _e["id"] in LABELS and not _e.get("label"):
        _e["label"] = LABELS[_e["id"]]
    if _e["id"] in LABEL_VER:
        _e["lver"] = LABEL_VER[_e["id"]]


def _get(url: str, timeout: float = 30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    return urllib.request.urlopen(req, timeout=timeout)


def _text(url: str, limit: int = 4 << 20) -> str:
    """A small text file; a dropped connection (busy mirror) is retried once, an HTTP answer
    such as 404 is not."""
    for attempt in (1, 2):
        try:
            with _get(url) as r:
                return r.read(limit).decode("utf-8", "replace")
        except urllib.error.HTTPError:
            raise
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError):
            if attempt == 2:
                raise
            time.sleep(1.5)


def vkey(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else -1 for x in re.split(r"[.\-s]", v))


def parse_sums(text: str, filename: str) -> tuple[str, str] | None:
    """(algorithm, hex digest) for `filename` from a checksum file in any of the usual forms
    (`<hex>  name`, `<hex> *name`, `SHA256 (name) = <hex>`, Markdown sections, ...)."""
    found = {}
    base = os.path.basename(filename).lower()
    for line in text.splitlines():
        low = line.lower()
        names = re.findall(r"[^\s*()=:`]+", low)
        if base not in [os.path.basename(n) for n in names]:
            continue
        for tok in re.findall(r"\b[0-9a-f]{32,128}\b", low):
            algo = DIGEST_LEN.get(len(tok))
            # a 128-hex line under a BLAKE2 heading is not SHA-512
            if algo and not (algo == "sha512" and "b2" in low):
                found.setdefault(algo, tok)
    for a in PREFER:
        if a in found:
            return a, found[a]
    return None


def parse_sums_sections(text: str, filename: str) -> tuple[str, str] | None:
    """Like parse_sums, but honours section headings ("### SHA256SUMS:") that tell which
    algorithm the lines below them use (GParted's README)."""
    algo_now = None
    found = {}
    base = os.path.basename(filename).lower()
    for line in text.splitlines():
        low = line.lower().strip()
        h = re.match(r"^#+\s*(md5|sha1|sha256|sha512|b2|b3)", low)
        if h:
            algo_now = h.group(1)
            continue
        m = re.match(r"^([0-9a-f]{32,128})\s+\*?(\S+)$", low)
        if m and os.path.basename(m.group(2)) == base and algo_now in PREFER and DIGEST_LEN.get(len(m.group(1))) == algo_now:
            found.setdefault(algo_now, m.group(1))
    for a in PREFER:
        if a in found:
            return a, found[a]
    return parse_sums(text, filename) if not re.search(r"^#+\s*b[23]", text, flags=re.M | re.I) else None


def gh_latest(repo: str, asset_re: str | None = None) -> tuple[str, list[str]]:
    """(tag, matching asset names) of a repo's latest full release: the github.com redirect
    first (no rate limit), the REST API when the page cannot be read."""
    names: list[str] = []
    try:
        with _get(f"https://github.com/{repo}/releases/latest") as r:
            final = r.geturl()
        m = re.search(r"/releases/tag/([^/?#]+)$", final)
        if not m:
            raise RuntimeError("no release")
        tag = urllib.parse.unquote(m.group(1))
        if asset_re:
            html = _text(f"https://github.com/{repo}/releases/expanded_assets/{urllib.parse.quote(tag)}")
            names = list(dict.fromkeys(x.group(0) for x in re.finditer(asset_re, html)))
        return tag, names
    except (urllib.error.URLError, OSError, RuntimeError):
        try:
            j = json.loads(_text(f"https://api.github.com/repos/{repo}/releases/latest"))
        except (urllib.error.URLError, OSError, ValueError):
            raise RuntimeError(f"GitHub did not answer for {repo}.")
        names = [a["name"] for a in j.get("assets", []) if asset_re and re.fullmatch(asset_re, a.get("name", ""))]
        return j["tag_name"], names


def pick_from_sums(entry: dict, fill: dict) -> dict:
    """The file a publisher's checksum list names (newest by its version group), with the
    list as the checksum source: the name is read, not predicted."""
    pk = entry["pick"]
    url = pk["sums"].format(**fill)
    text = _text(url)
    found = {}
    for tok in re.findall(r"[^\s*()=:`|]+", text):
        n = os.path.basename(tok)
        m = re.fullmatch(pk["re"], n)
        if m:
            found[n] = m.groupdict().get("v") or ""
    if not found:
        listed = sorted({os.path.basename(t) for t in re.findall(r"[^\s*()=:`|]+\.(?:iso|img|zip)\b", text)})[:12]
        raise RuntimeError(f"{entry['name']}: the publisher's list {url} names no file DiskWorks recognises"
                           + (f" (it lists {', '.join(listed)})" if listed else "") + ".")
    name = max(found, key=lambda n: (vkey(found[n]), n))
    base = pk["dir"].format(**fill) if pk.get("dir") else url.rsplit("/", 1)[0] + "/"
    version = found[name] or fill["v"]
    if pk.get("version") == "modified":    # one name for every build (Bazzite): the build's date is its version
        version = modified_date(base + name) or version
    return {"name": name, "version": version, "url": base + name, "sums": [url]}


def remote_size(url: str) -> int | None:
    """The size of a download without fetching it: HEAD's Content-Length, else the total of a
    one-byte range request (some mirrors answer HEAD without a length)."""
    for method, headers in (("HEAD", {}), ("GET", {"Range": "bytes=0-0"})):
        try:
            req = urllib.request.Request(url, method=method, headers={"User-Agent": UA} | headers)
            with urllib.request.urlopen(req, timeout=20) as r:
                cr = r.headers.get("Content-Range") or ""
                m = re.search(r"/(\d+)$", cr)
                if m:
                    return int(m.group(1))
                n = int(r.headers.get("Content-Length") or 0)
                if method == "HEAD" and n > 1:
                    return n
        except (urllib.error.URLError, OSError, ValueError):
            continue
    return None


def modified_date(url: str) -> str | None:
    try:
        req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            lm = r.headers.get("Last-Modified")
        if lm:
            import email.utils
            return email.utils.parsedate_to_datetime(lm).strftime("%Y-%m-%d")
    except (urllib.error.URLError, OSError, ValueError, TypeError):
        pass
    return None


def _series(f: dict) -> str:
    vers = set(re.findall(f["re"], _text(f["url"])))
    if f.get("lts"):                       # Ubuntu LTS: YY.04 in even years
        vers = {v for v in vers if v.endswith(".04") and int(v[:2]) % 2 == 0}
    if not vers:
        raise RuntimeError(f"No release found at {f['url']}.")
    return max(vers, key=vkey)


def latest(entry: dict) -> dict:
    """{"version", "tag", "url", "sums": [...], "name"} for the newest release of an entry."""
    f = entry["find"]
    tag = asset = None
    if f["kind"] == "page":                # Windows: the user downloads it; the page has the version and hashes
        m = re.search(f["re"], _text(f["url"]))
        return {"version": m.group(1) if m else None, "tag": None, "url": None, "name": None, "sums": [], "manual": True, "page": f["url"]}
    if f["kind"] == "json":                # Fedora's releases.json: link + SHA-256 per image, from Fedora itself
        items = [x for x in json.loads(_text(f["url"]))
                 if all(x.get(k) == v for k, v in f["fields"].items()) and re.fullmatch(r"\d+", str(x.get("version")))
                 and re.search(f["link"], x.get("link", "")) and re.fullmatch(r"[0-9a-f]{64}", str(x.get("sha256", "")))]
        if not items:
            raise RuntimeError(f"No release of {entry['name']} found in {f['url']}.")
        x = max(items, key=lambda x: int(x["version"]))
        return {"version": str(x["version"]), "tag": None, "url": x["link"], "name": os.path.basename(urllib.parse.urlparse(x["link"]).path),
                "sums": [], "digest": ["sha256", x["sha256"], f["url"]], "size": int(x.get("size") or 0) or None}
    if f["kind"] == "pagelinks":           # the newest ISO linked from a page; its checksum is <file>.sha256
        found = {}
        for m in re.finditer(f["re"], _text(f["url"], limit=f.get("limit", 4 << 20))):
            found[urllib.parse.urljoin(f["url"], m.group(1))] = m.group("v")
        if not found:
            raise RuntimeError(f"{f['url']} links no {entry['name']} ISO.")
        url = max(found, key=lambda u: vkey(found[u]))
        return {"version": found[url], "tag": None, "url": url, "name": os.path.basename(urllib.parse.urlparse(url).path),
                "sums": [url + ".sha256"]}
    if f["kind"] == "vendor":              # made with the vendor's own app; nothing to download
        return {"version": None, "tag": None, "url": None, "name": None, "sums": [], "vendor": True}
    if f["kind"] == "popapi":              # System76's build API: newest series that answers, link + SHA-256
        import datetime
        yy = datetime.date.today().year % 100
        for series, channel in [(f"{y}.{m}", ch) for y in range(yy + 1, 21, -1) for m in ("10", "04") for ch in f["channel"]]:
            try:
                j = json.loads(_text(f"https://api.pop-os.org/builds/{series}/{channel}?arch=amd64"))
            except (urllib.error.URLError, OSError, ValueError):
                continue
            if j.get("url") and re.fullmatch(r"[0-9a-f]{64}", str(j.get("sha_sum", ""))):
                return {"version": f"{j['version']} build {j['build']}", "tag": None, "url": j["url"],
                        "name": os.path.basename(urllib.parse.urlparse(j["url"]).path), "sums": [],
                        "digest": ["sha256", j["sha_sum"], f"https://api.pop-os.org/builds/{series}/{channel}"],
                        "size": int(j.get("size") or 0) or None}
        raise RuntimeError(f"System76's build list has no {entry['name']} release.")
    if f["kind"] == "none":
        v = ""
    elif f["kind"] == "series":
        v = _series(f)
    elif f["kind"] == "sf":
        rss = _text(f"https://sourceforge.net/projects/{f['project']}/rss?path={urllib.parse.quote(f['path'])}")
        vers = {m.group(1) for t in re.findall(r"<title><!\[CDATA\[(.*?)\]\]></title>", rss) for m in [re.search(f["re"], t)] if m}
        if not vers:
            raise RuntimeError(f"No release of {entry['name']} found on SourceForge.")
        v = max(vers, key=vkey)
    elif f["kind"] == "dir":
        vers = set(re.findall(f["re"], _text(f["url"])))
        if not vers:
            raise RuntimeError(f"No release of {entry['name']} found at {f['url']}.")
        v = max(vers, key=vkey)
    else:
        tag, names = gh_latest(f["repo"], f.get("asset"))
        v = tag[len(f.get("strip", "")):] if f.get("strip") and tag.startswith(f["strip"]) else tag
        if f.get("asset"):
            if not names:
                raise RuntimeError(f"The {entry['name']} release {tag} has no matching download.")
            if f.get("prefer"):
                rank = {k: i for i, k in enumerate(f["prefer"])}
                names.sort(key=lambda n: rank.get(re.search(f["asset"], n).group(1), 99))
            asset = names[0]
    fill = {"v": v, "vv": v.replace(".", ""), "tag": tag or v, "asset": asset or ""}
    if entry.get("pick"):
        return {"tag": tag} | pick_from_sums(entry, fill)
    url = entry["file"].format(**fill)
    return {"version": v, "tag": tag, "url": url, "name": os.path.basename(urllib.parse.urlparse(url).path),
            "sums": [s.format(**fill) for s in entry["sums"]]}


def find_checksum(rel: dict) -> tuple[str, str, str]:
    """(algorithm, digest, source URL) from the publisher's checksum files; refuse without one."""
    if rel.get("digest"):
        return tuple(rel["digest"])
    tried = []
    for u in rel["sums"]:
        try:
            txt = _text(u)
        except (urllib.error.URLError, OSError) as e:
            tried.append(f"{u} ({getattr(e, 'code', None) or getattr(e, 'reason', None) or e})")
            continue
        got = parse_sums_sections(txt, rel["name"])
        bare = txt.strip().lower()
        if not got and re.fullmatch(r"[0-9a-f]{64}|[0-9a-f]{128}", bare) and \
                os.path.basename(urllib.parse.urlparse(u).path).lower() in (rel["name"].lower() + ".sha256", rel["name"].lower() + ".sha512"):
            got = (DIGEST_LEN[len(bare)], bare)       # <file>.sha256 holding just the hash
        if got:
            return got[0], got[1], u
        tried.append(f"{u} (no checksum for {rel['name']})")
    raise RuntimeError("The publisher's checksum for " + rel["name"] + " could not be found, so DiskWorks will not use the download. Tried: " + "; ".join(tried))


STICK_RECORD = os.path.join("ventoy", "diskworks.json")   # on the Ventoy data partition; Ventoy ignores it


def read_stick_record(mount: str) -> dict:
    try:
        with open(os.path.join(mount, STICK_RECORD), encoding="utf-8") as f:
            rec = json.load(f)
        return rec if isinstance(rec, dict) else {}
    except (OSError, ValueError):
        return {}


def write_stick_record(mount: str, rec: dict) -> None:
    path = os.path.join(mount, STICK_RECORD)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".dwpart", "w", encoding="utf-8") as f:
        json.dump(rec, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".dwpart", path)


def iso_label(path: str) -> str | None:
    """The ISO 9660 volume label (primary volume descriptor at 32768, label at +40)."""
    try:
        with open(path, "rb") as f:
            f.seek(32768)
            b = f.read(72)
        if b[1:6] == b"CD001":
            return b[40:72].decode("ascii", "replace").strip() or None
    except OSError:
        pass
    return None


def identify_files(mount: str) -> list[dict]:
    """Every boot file on a Ventoy data partition, with what it is when DiskWorks knows:
    {"rel", "file", "size", "id", "name", "version", "by" (record | name | label), "label"}."""
    root = os.path.realpath(mount)
    rec = read_stick_record(mount)
    kept = read_keep(mount)
    by_rel = {(r.get("rel") or r.get("file")): (eid, r) for eid, r in rec.items() if r.get("file")}
    out = []
    for cur, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("System Volume Information", "$RECYCLE.BIN")]
        if os.path.relpath(cur, root).count(os.sep) >= 5:
            dirs[:] = []
        for n in names:
            if n.startswith(".") or not n.lower().endswith((".iso", ".img", ".wim", ".vhd", ".vhdx", ".efi", ".vtoy")):
                continue
            p = os.path.join(cur, n)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            item = {"rel": rel, "file": n, "size": os.path.getsize(p), "id": None, "name": None, "version": None, "by": None, "label": None,
                    "keep": rel in kept}
            if rel in by_rel:
                eid, r = by_rel[rel]
                item.update(id=eid, version=r.get("version"), by="record")
            else:
                for e in CATALOG:
                    m = re.match(e["match"], n.lower()) if e.get("match") else None
                    if m:
                        g = m.groupdict()
                        item.update(id=e["id"], version=e["mver"].format(**g) if e.get("mver") else g.get("v"), by="name")
                        if e.get("fixedname") and not item["version"]:
                            item["unknown"] = True
                        break
            if n.lower().endswith(".iso"):
                item["label"] = iso_label(p)
            if not item["id"] and item["label"]:
                for e in CATALOG:
                    m = re.match(e["label"], item["label"]) if e.get("label") else None
                    if m:
                        g = m.groupdict()
                        ver = e["lver"].format(**g) if e.get("lver") else g.get("v")
                        item.update(id=e["id"], version=ver, by="label")
                        if not ver:
                            item["unknown"] = True       # the label names the product, not its version
                        break
            if item["id"]:
                ent = next(e for e in CATALOG if e["id"] == item["id"])
                item["name"], item["group"] = ent["name"], ent.get("group", "tools")
            out.append(item)
    out.sort(key=lambda x: x["rel"].lower())
    return out


KEEP_FILE = os.path.join("ventoy", "diskworks-keep.json")   # files the user keeps when their update arrives


def read_keep(mount: str) -> set:
    try:
        with open(os.path.join(mount, KEEP_FILE), encoding="utf-8") as f:
            v = json.load(f)
        return {str(x) for x in v} if isinstance(v, list) else set()
    except (OSError, ValueError):
        return set()


def set_keep(mount: str, rel: str, keep: bool) -> set:
    rel = rel.replace(os.sep, "/").lstrip("/")
    ks = read_keep(mount)
    (ks.add if keep else ks.discard)(rel)
    path = os.path.join(mount, KEEP_FILE)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".dwpart", "w", encoding="utf-8") as f:
        json.dump(sorted(ks), f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".dwpart", path)
    return ks


def on_stick(mount: str) -> dict:
    """{id: {"file", "rel", "version", "by"}} for the catalogue utilities on a Ventoy data
    partition: from DiskWorks' record of what it put there, else recognised by file name
    (copied by hand; the version only when the name carries it)."""
    out = {}
    best: dict = {}
    for it in identify_files(mount):
        if not it["id"]:
            continue
        cur = best.get(it["id"])
        rank = (it["by"] == "record", vkey(str(it["version"] or "")))
        if cur is None or rank > cur[0]:
            best[it["id"]] = (rank, it)
    for eid, (_, it) in best.items():
        out[eid] = {k: it[k] for k in ("file", "rel", "version", "by", "keep")} | ({"unknown": True} if it.get("unknown") else {})
    return out
    root = os.path.realpath(mount)
    for eid, r in read_stick_record(mount).items():
        p = os.path.join(root, r.get("rel") or r.get("file") or "")
        if r.get("file") and os.path.isfile(p):
            out[eid] = {"file": r["file"], "rel": r.get("rel") or r["file"], "version": r.get("version"), "by": "record"}
    files = []
    for cur, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in ("System Volume Information", "$RECYCLE.BIN")]
        if os.path.relpath(cur, root).count(os.sep) >= 5:
            dirs[:] = []
        files += [(n, os.path.relpath(os.path.join(cur, n), root).replace(os.sep, "/")) for n in names if not n.startswith(".")]
    for e in CATALOG:
        if e["id"] in out or not e.get("match") or "ventoy" not in e["use"]:
            continue
        for n, rel in files:
            m = re.match(e["match"], n.lower())
            if m:
                g = m.groupdict()
                ver = e["mver"].format(**g) if e.get("mver") else g.get("v")
                out[e["id"]] = {"file": n, "rel": rel, "version": ver, "by": "name"}
                if e.get("fixedname") and not ver:
                    out[e["id"]]["unknown"] = True     # the name says nothing about the version
                break
    return out


def ventoy_memdisk(mount: str, add: str | None = None, remove: str | None = None) -> str | None:
    """Keep a file in ventoy/ventoy.json's auto_memdisk list (Ventoy boots it in memdisk mode
    without asking). Merged into the existing settings; an unreadable ventoy.json is left alone
    and the reason returned."""
    path = os.path.join(mount, "ventoy", "ventoy.json")
    cfg = {}
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8") as f:
                cfg = json.load(f)
            if not isinstance(cfg, dict):
                return "ventoy/ventoy.json is not a JSON object; left as it is"
        except (OSError, ValueError) as e:
            return f"ventoy/ventoy.json could not be read ({e}); left as it is"
    lst = cfg.get("auto_memdisk") if isinstance(cfg.get("auto_memdisk"), list) else []
    norm = lambda r: "/" + r.replace(os.sep, "/").lstrip("/")
    if remove:
        lst = [x for x in lst if x != norm(remove)]
    if add and norm(add) not in lst:
        lst.append(norm(add))
    if lst == (cfg.get("auto_memdisk") or []):
        return None
    cfg["auto_memdisk"] = lst
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".dwpart", "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=4)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".dwpart", path)
    return None


def up_to_date(have: dict | None, rel: dict) -> bool:
    if not have or have.get("unknown"):
        return False
    if have.get("version") and rel.get("version"):
        return str(have["version"]).lower() == str(rel["version"]).lower()
    return have.get("file", "").lower() == rel.get("name", "").lower()


def page_hashes(html_text: str) -> dict:
    """{sha256: label} from a page's hash table (Microsoft's "Hash values for the ISO files for
    each language": a label cell, then the hash cell)."""
    import html as _html
    t = re.sub(r"<[^>]+>", " | ", html_text)
    t = re.sub(r"(\s*\|\s*)+", " | ", _html.unescape(t))
    out = {}
    for label, hexd in re.findall(r"\|\s*([^|]{2,80}?)\s*\|\s*([0-9A-Fa-f]{64})\b", t):
        out.setdefault(hexd.lower(), label.strip())
    return out


def downloads_dir() -> str:
    for name in ("Downloads", "Documents"):
        d = os.path.join(os.path.expanduser("~"), name)
        if os.path.isdir(d):
            return os.path.join(d, "DiskWorks")
    return os.path.join(os.path.expanduser("~"), "DiskWorks downloads")


class Catalog:
    """Lookups and a download queue with per-item progress for the UI (window process).

    Downloads to this computer run up to LOCAL_AT_ONCE at a time (different publishers'
    servers, so together they finish sooner). Downloads onto a Ventoy drive run one at a
    time, in the order asked: files written side by side on a USB stick come out
    fragmented, Ventoy cannot boot some ISOs that are not in one piece, and the stick's
    write speed is the limit anyway."""

    LOCAL_AT_ONCE = 3

    def __init__(self, app):
        self.app = app
        self.found: dict[str, dict] = {}
        self.jobs: dict[str, dict] = {}         # key "<id>" or "<id>@drive" -> job (state shown to the UI)
        self.order: list[str] = []              # keys in the order they were asked for
        self.lock = threading.Lock()
        self.index_lock = threading.Lock()
        self.index_file = os.path.join(app.sd, "catalog.json")
        self.space_path, self.space_drive = None, False
        self.drive_check = lambda m: (_ for _ in ()).throw(RuntimeError("No drive."))   # set by ImageJobs

    def index(self) -> dict:
        try:
            with open(self.index_file, encoding="utf-8") as f:
                idx = json.load(f)
        except (OSError, ValueError):
            idx = {}
        return {k: v for k, v in idx.items() if os.path.isfile(v.get("path", ""))}

    def state(self) -> dict:
        with self.lock:
            jobs = [{k: v for k, v in self.jobs[key].items() if not k.startswith("_")} | {"key": key} for key in self.order if key in self.jobs]
        return {"jobs": jobs, "running": any(j["phase"] not in ("done", "error") for j in jobs)}

    def space(self) -> dict | None:
        """Used / free / total of the drive the list was opened for (the Ventoy partition, or
        the disk holding Downloads/DiskWorks)."""
        p = self.space_path
        while p and not os.path.exists(p):
            p = os.path.dirname(p) if os.path.dirname(p) != p else None
        if not p:
            return None
        try:
            du = shutil.disk_usage(p)
        except OSError:
            return None
        return {"path": self.space_path, "total": du.total, "used": du.total - du.free, "free": du.free, "drive": self.space_drive}

    def listing(self, drive: str | None = None) -> dict:
        idx = self.index()
        stick = on_stick(drive) if drive else {}
        self.space_path, self.space_drive = (drive, True) if drive else (downloads_dir(), False)
        return {"entries": [{k: e[k] for k in ("id", "name", "blurb", "licence", "home", "use")} | {"group": e.get("group", "tools"), "manual": bool(e.get("manual")), "vendor": bool(e.get("vendor"))} |
                            {"latest": self.found.get(e["id"]), "have": idx.get(e["id"]), "onDrive": stick.get(e["id"])}
                            for e in CATALOG], "state": self.state(), "dir": downloads_dir(), "space": self.space()}

    def entry(self, eid: str) -> dict:
        e = next((x for x in CATALOG if x["id"] == eid), None)
        if not e:
            raise RuntimeError("Unknown catalogue item.")
        return e

    def lookup(self, eid: str, max_age: float = 0) -> dict:
        e = self.entry(eid)
        old = self.found.get(eid)
        if max_age and old and not old.get("error") and time.time() - old.get("checked", 0) < max_age:
            return old
        try:
            rel = latest(e)
            if rel.get("url") and not rel.get("size"):
                rel["size"] = remote_size(rel["url"])     # shown beside the Download button
            self.found[eid] = rel | {"checked": time.time()}
        except (urllib.error.URLError, OSError) as ex:
            self.found[eid] = {"error": f"Could not reach {e['name']}'s download site: {getattr(ex, 'reason', None) or ex}"}
        except RuntimeError as ex:
            self.found[eid] = {"error": str(ex)}
        return self.found[eid]

    def fetch_many(self, ids: list[str], to_drive: str | None = None) -> dict:
        """Queue several downloads; the ones that cannot be queued say why (the rest still go)."""
        refused = {}
        for eid in ids:
            try:
                self.fetch(eid, to_drive)
            except RuntimeError as ex:
                refused[eid] = str(ex)
        return self.state() | {"refused": refused}

    def fetch(self, eid: str, to_drive: str | None = None, check_path: str | None = None) -> dict:
        """Queue a download + check into Downloads/DiskWorks, or with `to_drive` (a mounted
        Ventoy data partition, already checked by the caller) straight onto the stick."""
        e = self.entry(eid)
        if e.get("vendor"):
            raise RuntimeError(f"{e['name']} is made with the vendor's own app; add the ISO you made instead.")
        if e.get("manual") and not check_path:
            raise RuntimeError(f"{e['name']} is downloaded from the publisher's page; then use Check a downloaded ISO.")
        if to_drive and "ventoy" not in e["use"]:
            raise RuntimeError(f"{e['name']} does not boot from a Ventoy drive; write it to a drive by itself instead.")
        key = eid + ("@drive" if to_drive else "")
        with self.lock:
            old = self.jobs.get(key)
            if old and old["phase"] not in ("done", "error"):
                raise RuntimeError(f"{e['name']} is already being downloaded.")
        rel = self.found.get(eid)
        if not rel or rel.get("error"):
            rel = self.lookup(eid)
        if rel.get("error"):
            raise RuntimeError(rel["error"])
        old = on_stick(to_drive).get(eid) if to_drive else None
        # an update replaces every copy of the product on the stick that is not switched to Keep
        # (not only the newest one: an older one beside it would stay behind and still show
        # "newer"); on this computer, the copy is kept when its entry is marked Keep
        copies = [it for it in identify_files(to_drive) if it["id"] == eid] if to_drive else []
        replaces = [it["rel"] for it in copies if not it.get("keep")]
        keep = (not replaces) if to_drive else bool((self.index().get(eid) or {}).get("keep"))
        if old and up_to_date(old, rel) and not check_path:
            raise RuntimeError(f"{e['name']} {rel['version']} is already on the drive.")
        with self.lock:
            self.jobs[key] = {"id": eid, "name": e["name"], "version": rel["version"], "file": rel["name"], "phase": "queued",
                              "done": 0, "size": None, "error": None, "path": None, "drive": to_drive, "queued": time.time(),
                              "_e": e, "_rel": rel, "_cancel": threading.Event(),
                              "replaces": replaces, "oldVersion": (old or {}).get("version"), "keep": keep,
                              "check": check_path}
            if key in self.order:
                self.order.remove(key)
            self.order.append(key)
        self._schedule()
        return self.jobs[key]

    def cancel(self, key: str | None = None) -> None:
        """Cancel one queued or running download (key), or all of them."""
        with self.lock:
            for k, job in self.jobs.items():
                if key in (None, k) and job["phase"] not in ("done", "error"):
                    job["_cancel"].set()
                    if job["phase"] == "queued":
                        job.update({"phase": "error", "error": "Cancelled."})

    def clear_finished(self) -> None:
        with self.lock:
            for k in [k for k, j in self.jobs.items() if j["phase"] in ("done", "error")]:
                self.jobs.pop(k, None)
                self.order.remove(k)

    def _schedule(self) -> None:
        with self.lock:
            active = [j for j in self.jobs.values() if j["phase"] not in ("queued", "done", "error")]
            local = sum(1 for j in active if not j["drive"])
            drive = sum(1 for j in active if j["drive"])
            for key in self.order:
                job = self.jobs[key]
                if job["phase"] != "queued":
                    continue
                if job["drive"] and drive >= 1:
                    continue
                if not job["drive"] and local >= self.LOCAL_AT_ONCE:
                    continue
                job["phase"] = "checksum"
                if job["drive"]:
                    drive += 1
                else:
                    local += 1
                threading.Thread(target=self._run, args=(job,), daemon=True, name=f"catalog-{key}").start()

    def _run(self, job: dict) -> None:
        try:
            self._fetch(job)
        finally:
            self._schedule()

    def _check(self, job: dict) -> None:
        """A file the user downloaded from the publisher's page: hash it, find the hash in the
        table the page publishes, then (for a Ventoy drive) copy it there like a download."""
        e, rel, drive, cancel, src = job["_e"], job["_rel"], job["drive"], job["_cancel"], job["check"]
        tmp = None
        try:
            table = page_hashes(_text(rel["page"]))
            if not table:
                raise RuntimeError(f"{rel['page']} lists no SHA-256 values; DiskWorks cannot check the file.")
            size = os.path.getsize(src)
            job.update({"phase": "hash", "size": size, "done": 0, "algo": "sha256", "sumSource": rel["page"]})
            h = hashlib.sha256()
            with open(src, "rb") as f:
                while True:
                    if cancel.is_set():
                        raise RuntimeError("Cancelled.")
                    b = f.read(8 << 20)
                    if not b:
                        break
                    h.update(b)
                    job["done"] += len(b)
            digest = h.hexdigest()
            label = table.get(digest)
            if not label:
                raise RuntimeError(f"{os.path.basename(src)} does not match any SHA-256 that {e['name']}'s page lists "
                                   f"({len(table)} values for version {rel.get('version') or '?'}). It may be an older release, another edition, or damaged.")
            job["matched"] = label
            path = src
            if drive:
                name = os.path.basename(src)
                dest = os.path.join(drive, name)
                olds = [os.path.realpath(os.path.join(drive, r)) for r in job.get("replaces") or []]
                if os.path.exists(dest) and os.path.realpath(dest) not in olds:
                    raise RuntimeError(f"{name} is already on the drive.")
                if size > shutil.disk_usage(drive).free:
                    raise RuntimeError(f"Not enough room on the drive: {name} needs {size / 2**30:.2f} GiB, {shutil.disk_usage(drive).free / 2**30:.2f} GiB is free.")
                tmp = os.path.join(drive, "." + name + ".dwpart")
                job.update({"phase": "download", "done": 0})
                h2 = hashlib.sha256()
                with open(src, "rb") as fi, open(tmp, "wb") as fo:
                    while True:
                        if cancel.is_set():
                            raise RuntimeError("Cancelled.")
                        b = fi.read(8 << 20)
                        if not b:
                            break
                        fo.write(b)
                        h2.update(b)
                        job["done"] += len(b)
                    job["phase"] = "flush"
                    fo.flush()
                    os.fsync(fo.fileno())
                if h2.hexdigest() != digest:
                    raise RuntimeError("The file changed while it was being copied; try again.")
                os.replace(tmp, dest)
                tmp = None
                self._drop_replaced(drive, olds, dest, e)
                rec = read_stick_record(drive)
                rec[e["id"]] = {"file": name, "rel": name, "version": rel.get("version"), "algo": "sha256", "digest": digest,
                                "source": rel["page"], "matched": label, "fetched": time.time()}
                write_stick_record(drive, rec)
                path = dest
            else:
                with self.index_lock:
                    idx = self.index()
                    idx[e["id"]] = {"path": src, "version": rel.get("version"), "algo": "sha256", "digest": digest, "source": rel["page"],
                                    "sumSource": rel["page"], "matched": label, "fetched": time.time()}
                    with open(self.index_file, "w", encoding="utf-8") as f:
                        json.dump(idx, f, indent=1)
            job.update({"phase": "done", "path": path})
            self.app.info(f"{os.path.basename(src)} matches {e['name']} ({label}) on {rel['page']}")
        except Exception as ex:
            job.update({"phase": "error", "error": str(ex)})
            self.app.info(f"{e['name']} check failed: {ex}")
        finally:
            if tmp:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def _fetch(self, job: dict) -> None:
        if job.get("check"):
            return self._check(job)
        e, rel, drive, cancel = job["_e"], job["_rel"], job["drive"], job["_cancel"]
        # a plain ISO goes straight onto the stick; a zip is fetched locally and only the
        # checked image inside it is unpacked onto the stick
        direct = bool(drive) and not e.get("member")
        d = drive if direct else downloads_dir()
        tmp = None
        try:
            algo, want, src = find_checksum(rel)
            if cancel.is_set():
                raise RuntimeError("Cancelled.")
            job.update({"phase": "download", "algo": algo, "sumSource": src})
            os.makedirs(d, exist_ok=True)
            dest = os.path.join(d, rel["name"])
            olds = [os.path.realpath(os.path.join(drive, r)) for r in job.get("replaces") or []] if drive else []
            if direct and os.path.exists(dest) and os.path.realpath(dest) not in olds:
                raise RuntimeError(f"{rel['name']} is already on the drive.")
            # hidden and not .iso while it is written: Ventoy never lists a half-written file
            tmp = os.path.join(d, "." + rel["name"] + ".dwpart") if direct else dest + ".part"
            h = hashlib.new(algo)
            with _get(rel["url"], timeout=60) as r, open(tmp, "wb") as f:
                job["size"] = int(r.headers.get("Content-Length") or 0) or None
                # an update keeps the old copy until the new one is checked: both must fit
                if direct and job["size"] and job["size"] > shutil.disk_usage(d).free:
                    raise RuntimeError(f"Not enough room on the drive: {rel['name']} needs {job['size'] / 2**30:.2f} GiB, "
                                       f"{shutil.disk_usage(d).free / 2**30:.2f} GiB is free.")
                while True:
                    if cancel.is_set():
                        raise RuntimeError("Cancelled.")
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    job["done"] += len(chunk)
                if direct:
                    job["phase"] = "flush"
                    f.flush()
                    os.fsync(f.fileno())
            if h.hexdigest() != want:
                raise RuntimeError(f"The download does not match {e['name']}'s published {algo.upper()} ({want[:16]}…); it was deleted.")
            os.replace(tmp, dest)
            tmp = None
            path = dest
            if e.get("member"):
                job["phase"] = "unpack"
                path = self._unpack(dest, e["member"], drive or d, cancel, sync=bool(drive), replaces=olds)
            if drive:
                self._drop_replaced(drive, olds, path, e)       # the new version is checked and in place
                if e.get("memdisk"):
                    note = ventoy_memdisk(drive, add=os.path.relpath(path, drive))
                    if note:
                        job["note"] = "Ventoy may need memdisk mode for it (F1 in its menu): " + note
                rec = read_stick_record(drive)
                rec[e["id"]] = {"file": os.path.basename(path), "rel": os.path.relpath(path, drive).replace(os.sep, "/"),
                                "version": rel["version"], "algo": algo, "digest": want, "source": rel["url"], "fetched": time.time()}
                write_stick_record(drive, rec)
                job.update({"phase": "done", "path": path})
                self.app.info(f"{e['name']} {rel['version']} downloaded onto the Ventoy drive and checked ({algo.upper()} from {src})")
                return
            with self.index_lock:
                idx = self.index()
                prev = idx.get(e["id"])
                idx[e["id"]] = {"path": path, "version": rel["version"], "keep": False, "algo": algo, "digest": want, "source": rel["url"], "sumSource": src, "fetched": time.time()}
                with open(self.index_file, "w", encoding="utf-8") as f:
                    json.dump(idx, f, indent=1)
            if prev and not job.get("keep"):
                self._drop_old(prev, keep={path, dest})
            job.update({"phase": "done", "path": path})
            self.app.info(f"{e['name']} {rel['version']} downloaded and checked ({algo.upper()} from {src})")
        except Exception as ex:
            job.update({"phase": "error", "error": str(ex)})
            self.app.info(f"{e['name']} download failed: {ex}")
        finally:
            if tmp:
                try:
                    os.remove(tmp)
                except OSError:
                    pass

    def _drop_old(self, prev: dict, keep: set) -> None:
        """After an update to this computer: remove the previous version DiskWorks downloaded
        (its image and its zip), only inside Downloads/DiskWorks."""
        base = os.path.realpath(downloads_dir())
        for p in {prev.get("path"), os.path.join(base, os.path.basename(urllib.parse.urlparse(prev.get("source") or "").path))}:
            if not p or os.path.realpath(p) in {os.path.realpath(k) for k in keep}:
                continue
            rp = os.path.realpath(p)
            if os.path.dirname(rp) == base and os.path.isfile(rp):
                try:
                    os.remove(rp)
                except OSError:
                    pass

    def _drop_replaced(self, drive: str, olds: list, new_path: str, e: dict) -> None:
        """After an update onto a stick: remove the copies it replaces (not the new file), and
        their auto_memdisk entries."""
        new = os.path.realpath(new_path)
        for o in olds:
            if o != new and os.path.isfile(o):
                os.remove(o)
                if e.get("memdisk"):
                    ventoy_memdisk(drive, remove=os.path.relpath(o, os.path.realpath(drive)))

    def _unpack(self, zpath: str, member_re: str, d: str, cancel: threading.Event, sync: bool = False, replaces: list | None = None) -> str:
        with zipfile.ZipFile(zpath) as z:
            ms = [m for m in z.infolist() if re.search(member_re, m.filename, flags=re.I) and not m.is_dir()]
            if not ms:
                raise RuntimeError(f"{os.path.basename(zpath)} does not contain the expected image.")
            m = max(ms, key=lambda x: x.file_size)
            # name it after the zip when the zip says what it is (mt86plus_9.00_x86_64.iso.zip ->
            # mt86plus_9.00_x86_64.iso, not the bare memtest.iso inside): the version stays visible
            # in Ventoy's menu and for updates
            zname = os.path.basename(zpath)[:-4]
            inner = os.path.basename(m.filename)
            name = zname if os.path.splitext(zname)[1].lower() == os.path.splitext(inner)[1].lower() else inner
            out = os.path.join(d, name)
            if sync and os.path.exists(out) and os.path.realpath(out) not in (replaces or []):
                raise RuntimeError(f"{os.path.basename(out)} is already on the drive.")
            part = os.path.join(d, "." + os.path.basename(out) + ".dwpart")
            try:
                with z.open(m) as src, open(part, "wb") as dst:     # zip's own CRC is checked at the end
                    while True:
                        if cancel.is_set():
                            raise RuntimeError("Cancelled.")
                        b = src.read(1 << 20)
                        if not b:
                            break
                        dst.write(b)
                    if sync:
                        dst.flush()
                        os.fsync(dst.fileno())
                os.replace(part, out)
            finally:
                if os.path.exists(part):
                    os.remove(part)
            return out

    # -- routes ---------------------------------------------------------------
    def handle_get(self, h, path: str, q: dict) -> bool:
        if path == "/api/catalog":
            drive = (q.get("drive") or [""])[0]
            h._json(self.listing(self.drive_check(drive) if drive else None))
            return True
        if path == "/api/catalog/identify":
            drive = self.drive_check((q.get("drive") or [""])[0])
            h._json({"files": identify_files(drive)})
            return True
        if path == "/api/catalog/state":
            h._json(self.state() | {"space": self.space()})
            return True
        return False

    def handle_post(self, h, path: str, body: dict) -> bool:
        if path == "/api/catalog/lookup":
            h._json(self.lookup(str(body.get("id") or ""), 600 if body.get("cached") else 0))
            return True
        if path == "/api/catalog/fetch":
            drive = self.drive_check(str(body["drive"])) if body.get("drive") else None
            ids = body.get("ids") if isinstance(body.get("ids"), list) else [body.get("id")]
            h._json(self.fetch_many([str(x) for x in ids if x], drive))
            return True
        if path == "/api/catalog/check":
            drive = self.drive_check(str(body["drive"])) if body.get("drive") else None
            src = str(body.get("path") or "")
            if not os.path.isfile(src):
                raise RuntimeError("Pick the ISO you downloaded.")
            self.fetch(str(body.get("id") or ""), drive, check_path=src)
            h._json(self.state())
            return True
        if path == "/api/catalog/keep":
            keep = bool(body.get("keep"))
            if body.get("drive"):
                drive = self.drive_check(str(body["drive"]))
                rel = str(body.get("rel") or "")
                p = os.path.realpath(os.path.join(drive, rel))
                if os.path.commonpath([os.path.realpath(drive), p]) != os.path.realpath(drive) or not os.path.isfile(p):
                    raise RuntimeError("That file is not on the drive.")
                set_keep(drive, rel, keep)
            else:
                eid = str(body.get("id") or "")
                with self.index_lock:
                    idx = self.index()
                    if eid not in idx:
                        raise RuntimeError("That download is not on this computer.")
                    idx[eid]["keep"] = keep
                    with open(self.index_file, "w", encoding="utf-8") as f:
                        json.dump(idx, f, indent=1)
            h._json({"ok": True, "keep": keep})
            return True
        if path == "/api/catalog/cancel":
            self.cancel(str(body["key"]) if body.get("key") else None)
            h._json(self.state())
            return True
        if path == "/api/catalog/clear":
            self.clear_finished()
            h._json(self.state())
            return True
        return False
