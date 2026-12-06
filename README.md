# DiskWorks

DiskWorks is a disk and partition manager for people who would rather not open a
terminal. It shows your drives the way Windows Disk Management does and offers the
detailed operations of GParted, on Windows, Linux and macOS, from one window.

**Status: see `CHANGELOG.md`** (Windows x64 and Linux x86_64 built and tested here; macOS Apple Silicon
builds with `./build-mac.sh`, see `MACOS.md` — not yet run on a Mac). See
`ARCHITECTURE.md` for how it is built, `REQUIREMENTS.md` for what it must do, what is
done and what was deliberately left out, and `CHANGELOG.md` for releases.

**Windows download:** `DiskWorks-<version>-win64-setup.exe` from the latest release installs
DiskWorks for your account (no administrator password; Start menu, uninstaller, optional *Start
with Windows*); `DiskWorks-<version>-win64.exe` is the same program as one portable file.
Build the installer with `python build.py --installer` (needs Inno Setup 6).

Run from source: `python diskworks.py` (needs `pip install -r requirements.txt` for the
native window; `--browser` works with the standard library alone). Build:
`python build.py` on Windows, `python build.py --wsl --linux-only` for the Linux binary
(after `python3 fetch-helpers.py linux-tools` inside WSL has collected the bundled tools);
`python fetch-helpers.py win64` fetches 7-Zip and smartctl for the Windows build; on a Mac `./build-mac.sh`. The Mac app is also built automatically on GitHub for every push to `main` and attached to the release `v<version>`; `build.py` on Windows or Linux downloads it into `dist/mac-arm64/` together with the source kit and `BUILD-ON-MAC.txt` (how to use it, and how to build it on a Mac yourself).

| Tab | What it does |
|---|---|
| **Disks** | Every disk as a bar, every partition as a segment, unallocated space hatched. Select a partition or a disk to see its details. Queue changes (create, delete, format, resize, move, label, flags, drive letter, table type), preview the result, then Apply. **Drive health** reads a disk's S.M.A.R.T. data and sums it up as Good, Caution or Bad, with temperature, hours, wear, bad sectors and a short self-test. |
| **Image** | Write an image or a bootable ISO to a USB drive (like Rufus), back up a disk or partition to a compressed image, restore it later, verify what was written. Download bootable utilities (FreeDOS, Memtest86+, GParted Live, SystemRescue and more) straight from their publishers, checked against the publishers' checksums. **Multiboot USB:** install or update [Ventoy](https://github.com/ventoy/Ventoy) on a stick, then add and remove ISOs on it; Ventoy's own boot files are fetched from its GitHub releases when needed. |
| **Access** | When Windows or Linux cannot open a partition by itself (ext4 on Windows, NTFS on a bare Linux box), DiskWorks works through the ways to make it readable and writable from the operating system and tells you which one it used. |
| **Speed** | A Blackmagic-style disk speed test: sequential write and read with the cache off, live dials, a run history and a table of which video formats the drive can sustain. |
| **Space** | DaisyDisk-style rings or a WizTree-style treemap of what fills a drive or folder, the largest files anywhere in the scan and the totals per file type; click into folders, move files to the Recycle Bin / Trash or delete them, reveal them in the file manager. |
| **Backup** | Back up files, folders, drives or whole drive images to another drive, a network share (SMB), an SFTP server or S3-compatible cloud storage, every hour / day / week or when the drive is plugged in. Every backup is a version: only changes are stored again, older versions are thinned out over time (hourly, daily, weekly), a password encrypts it, and any version can be browsed and restored. |
| **Log** | Every command the app ran, with its output. |

**Self-contained, online only for updates.** Everything DiskWorks needs is inside the one
executable: the partition and filesystem tools on Linux, the Windows-side helpers,
and the drivers it may offer to install. The only time it goes online is to check for and
install an update from GitHub: at each launch and every 30 minutes while it runs (a newer
version is offered with *Update now* / *Skip for now*, and a pulsing *Update now* button sits
next to the version), and when you ask (*Check for updates* in Settings, What's new, or the
tray menu). Settings turns the automatic checks off. No telemetry.

**Updates and the tray.** GitHub builds Windows, Linux and macOS binaries for every version
(`.github/workflows/release.yml`; the Mac app in `mac.yml`, added when a macOS runner is free)
and publishes them on the release `v<version>`. DiskWorks
shows what is new, downloads its own platform's binary, checks its SHA-256, replaces itself
and restarts. On Windows and Linux a DiskWorks icon sits in the system tray while it runs
(Open / Update / Quit); minimizing the window hides it there, and closing can too. The options
are in **Settings** (the cog next to About), to the same standard as LinkTest.

**Current version:** see `CHANGELOG.md`. Once code exists the version lives once in
`diskworks.py` (`VERSION`) and is shown in the app's header; clicking it opens the
release notes for that version.

Related projects with the same conventions: `../LinkTest` (network toolbox).
