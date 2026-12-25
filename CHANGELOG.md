# Changelog

All notable changes to DiskWorks. The version number is defined once, in
`diskworks.py` (`VERSION`), and read by the UI and `build.py`. Clicking the version
pill in the app shows the section below that matches the running version.

## 0.9.9 - 2026-12-25

- **A finished backup no longer notifies you.** Notifications are now for what you need to know:
  - the **first** backup of a job finishing (it can take hours, and it is when your files are safe
    for the first time);
  - a backup **failing**: once, not again at every retry, until it works again;
  - files that **could not be read**, when that first happens, not again at every backup.
  Before, a backup after plugging in the drive and every backup with a skipped file notified.
  The tray icon's tooltip and the backup's card still show the last and the next backup.

## 0.9.8 - 2026-12-10

- **No Windows pop-ups about the drive while DiskWorks rewrites it.** Reported: "Please insert a
  disk into USB Drive (E:)" in an empty Explorer window after imaging a thumb drive. That was
  Windows AutoPlay opening the stick the moment its contents changed. While DiskWorks writes an
  image, clones, tests or erases a drive, or installs Ventoy, AutoPlay is now switched off, and
  half a minute after the job your own AutoPlay settings are put back exactly as they were (also
  if DiskWorks is closed or killed in between: the next start restores them).
- DiskWorks' own look at an empty card reader or a just-wiped stick can no longer raise Windows'
  "there is no disk in the drive" box.
- The stick itself was written correctly in that report; only the pop-up was wrong.

## 0.9.7 - 2026-12-10

- **One click is enough when administrator rights are needed.** Starting an image write, a clone,
  a drive test, a restore onto a drive, opening a partition or applying disk changes while locked
  now asks for the rights and then carries on by itself. Before, you had to click the button a
  second time after approving.
- **Erasing a USB stick or memory card asks "Are you really sure?"** instead of making you type
  the drive's name. Cancel is the default button, so Enter never erases. Internal disks still have
  to be named by typing: choosing the wrong one there loses far more.
- Fixed: Format a drive (Backup) went on after the administrator prompt was declined.
- The Image tab now says how an image is written: always as a raw copy, sector by sector, which
  is what other tools call DD or raw mode. There is no other mode to choose.

## 0.9.6 - 2026-12-10

- **Writing an image or ISO to a USB stick on Windows is sturdier.** Reported: "Writing
  PhysicalDrive1 at 0 failed: Incorrect function (Windows error 1)", with Windows asking to format
  the drive.
  - The stick's old partitions are removed before the image is written, so Windows has nothing on
    it to hold on to or to ask about while DiskWorks works. The same before a drive is tested or
    erased.
  - A write the drive refuses is tried again a few times before DiskWorks gives up.
  - When it still fails, the message says what the Windows error means and what to try (for error
    1: another USB port, then another stick; the stick is probably failing).
  - After an image is written, a partition Windows cannot read (a Linux installer's, for example)
    no longer keeps a drive letter. That letter is what made Windows ask "You need to format the
    disk". Partitions Windows can read keep theirs.

## 0.9.5 - 2026-12-08

- **Snapshot backups: open files are included, nothing is copied half-written.** A new option in a
  backup's Advanced settings, **Use a snapshot**:
  - *Windows*: a shadow copy (VSS) of the drive. Files another program holds open, such as an
    Outlook mailbox or a database, are backed up instead of skipped. Local NTFS drives.
  - *Linux*: an LVM snapshot of the volume (Ubuntu Server's default layout), when its volume group
    has free space.
  - Anything else (a plain ext4 partition, FAT, exFAT, a network share, a Mac) is copied plainly.
  The editor shows which method each folder gets, and why, before the backup runs.
- **Administrator approval is asked once**, when you first tick the option. After that, scheduled
  backups use snapshots without asking. *Remove the approval* takes the small snapshot tool off
  the computer again.
- Snapshots are removed when the backup ends, also when it fails or is skipped, and any left by a
  crash are removed the next time DiskWorks starts. If a snapshot runs out of room during a backup,
  that run stops and saves nothing rather than saving something incomplete.
- **Plain copies got more careful too**: a locked file is tried again a few times, and a file that
  changes while it is being copied is read again; one that never holds still is reported at the
  end of the run and read again next time.
- **Skip list: Skip files… and Skip a folder…** buttons pick what to leave out instead of typing
  it. Each is added as its full path and means exactly that file or folder.
- A running backup's progress bar now uses the width of its card, and shows the amount done, the
  speed and the time left when the window is wide enough.
- Fixed: pressing Skip while a large file was being read could record that file as complete, so
  the continued backup kept a cut-off copy of it.
- A shadow copy is the drive as it would be after a power cut: programs are not asked to save
  first. That is what Outlook or a database recovers from, but it is not the same as closing them.

## 0.9.4 - 2026-12-08

- **Restore a drive image straight onto a drive.** In a backup's Restore window, tick a drive
  image and press **Restore onto a drive…**: the image goes from the backup directly onto the
  drive you choose and is read back and verified. Before, it had to be saved as an .img file first
  and then written from the Image tab, which took the time and the free space twice. The image of
  a single partition goes into a partition you choose; the rest of that drive is not touched.
  The drive that runs the computer is never offered.
- **Fixed: a backup of a single partition's image said its drive was not connected** and never
  ran. Images of whole drives were not affected.
- **Encryption at a glance** (Disks tab): an encrypted partition shows a lock in its Status
  ("BitLocker on", "BitLocker locked", "LUKS locked", FileVault on a Mac), and its details have an
  *Encryption* line that also says "Not encrypted" when Windows reports that. On Windows this no
  longer needs Unlock. Read-only: DiskWorks does not switch encryption on or off.

## 0.9.3 - 2026-12-07

- **Space tab: network shares and any folder.** Mapped network drives (and mounted shares on Linux
  and macOS) are in the list by themselves; **Other folder or share…** takes a typed or pasted
  path such as `\\server\share\folder`, or a folder you browse to, and remembers the last
  eight. Both **Scan** and **Find duplicates** work on them.
- A network share has no Recycle Bin, so there *Move to Recycle Bin* is switched off (only *Delete
  permanently*), and duplicates are deleted for good after you type "delete" to confirm.
- A share that needs a sign-in: open it once in File Explorer, then use it in DiskWorks.

## 0.9.2 - 2026-12-06

- Everything listed under 0.9.1 (which was not published), with one fix found by the Windows
  build: the duplicate finder no longer lists a hard link (a second name of the same file) as a
  duplicate on Windows.

## 0.9.1 - 2026-12-06

- **Test or erase a drive** (Disks tab, a drive's actions):
  - *Read test*: reads every sector and lists what cannot be read; changes nothing.
  - *Capacity test*: fills the drive with a pattern and reads it back; catches counterfeit USB
    sticks and cards that hold less than they claim and says how much they really hold. Erases the
    drive.
  - *Secure erase* with zeros or random data, one full pass, read back to confirm.
  The drive that runs the operating system can only be read; erasing asks you to type the drive's
  name.
- **Find duplicates** (Space tab): files with identical contents on a drive or folder, largest
  saving first. Tick copies (or "all but the oldest of each") and move them to the Recycle Bin; one
  copy of every file always stays.
- **Small-file speed** (Speed tab): after the usual write and read test, a 4K random read and write
  test shows operations per second, which is what opening many small files or running programs
  depends on.

## 0.9.0 - 2026-12-06

- **Security: only DiskWorks itself can talk to DiskWorks.** A web page open in your browser could
  send commands to the running app (change settings, delete a backup, and while unlocked queue
  disk operations). Requests from any other site, from sandboxed pages and through look-alike
  host names are now refused and noted in the Log tab.
- **Clone a drive** (Image tab): copy one drive straight onto another, sector by sector, with
  read-back verification, for example when moving to a new SSD. The target must be at least as
  large; extra space stays unallocated for the Disks tab to use.
- **Drive health watch:** every 6 hours DiskWorks looks at each drive (Windows' own health status;
  S.M.A.R.T. details while unlocked) and shows an alert when one starts to need attention or is
  failing, once per change. Switch in Settings → Window.
- **Backups to cloud, SFTP and network shares finish faster:** the backup's size is kept as a
  running total and measured in full only once a day or after versions were removed, instead of
  listing everything stored after every backup.
- Backup cards are redrawn only when something on them changed, so a hover or an open menu is no
  longer interrupted every 10 seconds.
- Clean-up: unused styles and code removed; build actions updated.

## 0.8.22 - 2026-12-05

- A skipped backup that continues keeps its percentage (the first one included): skipped at 34 %,
  it starts again at 34 %, counting what was already stored as done. Speed and time left are
  worked out from the new reading only.

## 0.8.21 - 2026-12-05

- A backup's log under *Details* is folded behind **Log (n) ▸**; click it to open or fold it again.
- The header shows just the DiskWorks logo and name (the description line is gone).

## 0.8.20 - 2026-12-05

- After an update, *What's new* closes by itself after 30 seconds ("Closes in … s" in its title
  bar) unless you use it — move over it, scroll, click or type and it stays open. After an update
  made while DiskWorks was in the tray, the 30 seconds start when you open the window. Opened by
  hand (the version number), it stays until you close it.

## 0.8.19 - 2026-12-05

- **A skipped backup continues where it stopped**, the first one included. While a backup runs,
  DiskWorks keeps a checkpoint of the files whose data is completely stored (every minute, and when
  the backup is skipped, fails or DiskWorks closes); the next run takes those files from it without
  reading them again (unless they changed since) and counts only the rest in its progress. Its log
  says "Continuing where the last backup stopped: N files … were already stored". A drive image is
  read again from the start, but its parts already stored are not stored again.

## 0.8.18 - 2026-12-05

- The page is centred again: the room kept for a scrollbar was on the right only, which pushed the
  cards and header slightly left; it is now the same on both sides. The backup cards' inner spacing
  is even on both sides too.

## 0.8.17 - 2026-12-05

- **A backup is named after what it backs up** ("Downloads", "Downloads and 2 more"). Existing
  backups with an automatic "Downloads → Backups" name become "Downloads"; names you typed stay.
- **Compact backup cards:** one line with the name, its status (or the progress bar and % while it
  runs), *Details* and the icon buttons. What goes where, the schedule and history, the space bar,
  messages, progress and the log are under **Details**.
- **The window can be made much smaller** (down to 520 × 420): the header, tabs and pages adjust,
  and no page is wider than the window. Also fixed: the Image tab's four choices now go two per
  row on narrower windows, as intended.

## 0.8.16 - 2026-12-05

- **Each backup has its own log**, under **Details** on its card (every card has *Details* now, not
  only while it runs): when it ran and why, what it stored, skipped files, thinning, errors, setting
  changes — the last 60 entries, kept across restarts. While it runs, its progress shows above the
  log. The shared *Backup log* box at the bottom of the tab is gone.
- Backup messages that belong to no one backup (a restore from *Open a backup*, a failed schedule
  check, a deleted backup) go to the main **Log** tab; the individual backups' entries do not.

## 0.8.15 - 2026-12-05

- With no backups set up, the Backup tab shows no card, only its two buttons, which are now icons:
  **+** (New backup…) and a folder (Open a backup…), named on hover.

## 0.8.14 - 2026-12-05

- **Add a removed backup back.** A backup removed with its data kept goes to **Removed backups**
  (top of the Backup tab); *Add back* restores it exactly as it was — what, where, when, saved
  passwords and its versions — and it carries on where it left off.
- **Open a backup → Add as a backup on this computer**: a backup made on another computer (or
  removed earlier) becomes a backup here again, continuing in the same backup folder with its
  versions; what it backs up and its settings come from its newest version (each version now
  records its backup's settings, never passwords).
- The backup card's buttons are icons (back up now, pause / resume, restore, edit, more), with
  their names on hover. **Pause / resume** on the card turns that backup's schedule off and on;
  *Back up now* still works while it is paused. While a backup runs, the first icon skips it.

## 0.8.13 - 2026-12-05

- *Remove this backup job* and *Stop and delete this backup* are one item again, **Remove this
  backup…**, which asks whether to **keep the backed-up data** (the default; *Open a backup* can
  still restore from it) or **delete it too** (stops the backup if it is running; you type its name
  to confirm).

## 0.8.12 - 2026-12-05

- **Stop and delete a backup** (the backup's ⋯ menu): stops it if it is running, deletes every
  version stored at the destination (on a drive, SMB, SFTP or cloud storage) and removes it from the
  list, after you type its name to confirm. Only the backup's own folder is deleted; the files you
  backed up and anything else at the destination are not touched. With the destination drive
  unplugged nothing is deleted. *Remove this backup job* still keeps the data.

## 0.8.11 - 2026-12-05

- The top of the Backup tab is just its two buttons, *Open a backup…* and *New backup…* (the
  explanation stays in the empty state when there are no backups yet).
- A running backup shows a small progress bar and percentage next to its name; **Details** opens the
  full progress (files, new data, speed, time left, the file being read). While it runs, *Back up
  now* becomes **Skip this backup**. A backup that starts on its schedule switches its card over at
  once.

## 0.8.10 - 2026-12-05

- A running backup's progress (bar, files, speed, time left, the file being read and *Skip this
  backup*) now shows inside that backup's card instead of in a bar above all of them. Restores,
  checks and deletions started from a backup show there too; only a restore from *Open a backup*
  keeps the bar at the top.

## 0.8.9 - 2026-12-05

- When the next backup is less than 3 minutes away, its countdown goes to the second: "First backup
  in 2 min 05 s", "in 45 s", "now", on the backup's card and in the tray icon's tooltip.

## 0.8.8 - 2026-12-04

- A backup whose destination drive is unplugged now says so on its card (**Drive not connected**,
  "Plug in the destination drive …; the backup starts when it is connected") instead of repeating
  the error from its last attempt; that error shows again once the drive is back, and on hover.

## 0.8.7 - 2026-12-04

- **Fixed:** with DiskWorks in the tray (no window open), an unplugged backup drive was reported as
  "The backup is missing at the destination" instead of "The destination drive … is not connected",
  and plugging a drive in was not noticed, so *back up when the drive is connected* did not start.
  DiskWorks only refreshes its drive list while a window is open; the backup now checks which
  drives are attached every 20 seconds (on Windows the drive letters, which costs nothing),
  re-reads the drive list when that changes and before every backup, and treats a drive whose
  letter has gone as not connected.

## 0.8.6 - 2026-12-03

- Backup compression defaults to **Standard** (fastest) again. Backups that 0.8.5 set to *Smaller*
  on its own are switched back to Standard; *Smaller* and *Smallest* stay available under
  Advanced → Compression. Data already stored is not changed.

## 0.8.5 - 2026-12-03

- **Smaller backups.** Backups were already compressed (zstd, fast setting); new data is now
  compressed harder by default, about 10-15 % smaller again for documents, code and programs, still
  faster than a USB drive can write. *Advanced → Compression*: **Standard** (fastest, the old
  setting), **Smaller** (the new default) or **Smallest** (slow; worth it for cloud backups over a
  slow connection). Photos, videos and zip files are already compressed and stay about the same size.
- Each backup's card shows what it takes against the size of the files, e.g. "Uses 27.6 MB for
  82.4 MB of files (66% smaller)".

## 0.8.4 - 2026-12-03

- **Tray tooltip:** hover over the DiskWorks icon to see when the next backup runs ("Next backup:
  Documents → T7 in 1h 05m", "… when its drive is connected"), the progress of one that is running,
  and whether the last one failed.
- **An alert when a backup fails:** Windows shows an alert box (*Open DiskWorks to see the
  details?*), a Mac a system alert, Linux the desktop's own dialog (zenity / kdialog, else an urgent
  notification). It appears once per backup until that backup works again, not on every retry, and
  only when the backup's notifications are on (they are by default).

## 0.8.3 - 2026-12-03

- Backup wording: the Advanced section's button is now **Reset to defaults**, and the app no longer
  refers to another product by name when describing how old versions are kept (hourly, then daily,
  then weekly).

## 0.8.2 - 2026-12-03

- **Install updates automatically** (Settings → Updates, off unless you turn it on). A new
  version found by the update check is installed as soon as DiskWorks is idle — its window closed
  to the tray, and no backup, restore, check or disk job running or waiting — and DiskWorks
  starts again in the tray, with a notification that it was updated (*What's new* shows when you
  open it). With the window open it waits, so it never restarts while you are using it; Settings
  says what it is waiting for.

## 0.8.1 - 2026-12-03

- **Simpler backup setup.** A new backup asks only what to back up and where to. It runs like Time
  Machine: every hour and whenever the drive is connected, keeping every backup for 24 hours, daily
  ones for a month and weekly ones for as long as there is room; when the drive is full the oldest
  go first. A one-line summary says so; **Advanced ▸** opens schedule, versions, encryption, verify,
  skip list, drive images and the name (made up from source and destination if left empty), with
  *Reset to Time Machine settings*; a *custom* tag shows when anything differs.
- **The first backup starts by itself three minutes after you save** a new backup (no question
  asked); *Back up now* starts it at once.
- **A button for each external drive** under *To*, with its name, letter and free space; picking
  one also turns on "back up when the drive is connected".
- **Format a drive…** erases a drive and makes it one NTFS / exFAT (Windows), ext4 / exFAT / NTFS
  (Linux) or APFS / exFAT (Mac) volume named *Backups*, with the Disks tab's typed confirmation, and
  chooses it as the destination once it appears.
- **Storage limit:** *Use at most … GB on the destination* (Advanced). The oldest versions are
  removed to stay under it; locked versions and the newest are kept.
- **Destination space bar** on each backup: this backup, other used space and free space of the
  destination drive (live when the drive is attached; network and cloud: as at the last backup).
- **Skip instead of Cancel:** *Skip this backup* stops the running backup and waits for the next
  scheduled time (it used to start again straight away when the drive was connected); the card
  shows *Skipped*.
- Time left is shown as `1h 23m` once it is over an hour (backups and the Image tab).
- The backup log is folded away under *Backup log ▸* unless you open it.

## 0.8.0 - 2026-12-03

- **DiskWorks can now be installed on Windows.** `DiskWorks-<version>-win64-setup.exe` installs it
  for your Windows account only (no administrator password needed) under
  `%LOCALAPPDATA%\Programs\DiskWorks`, with a Start menu entry, an optional desktop shortcut and an
  uninstaller in *Settings → Apps*. The installer can tick *Start with Windows* for you (on by
  default, since scheduled backups run while DiskWorks is running). Installed, DiskWorks starts
  faster (nothing is unpacked at every start) and *Start with Windows* keeps working whatever
  happens to the file you downloaded.
- **Moving over from the single .exe:** *Settings → Install DiskWorks* downloads the installer,
  checks it against its published SHA-256, closes this copy and runs it. Settings, backup jobs and
  logs are shared, so nothing needs to move; afterwards the old .exe can be deleted.
- **Updates of an installed DiskWorks** download the new installer and run it silently: it waits
  for DiskWorks to close, replaces the program, keeps your choices (shortcuts, Start with Windows)
  and starts DiskWorks again. The portable .exe is still published and still updates itself.
- Updating is refused while a backup is running (it would be interrupted).
- **Fixed (backups on Windows):** a backup could fail with "Permission denied" when the same data
  appeared twice in one run (duplicate files, empty regions of a drive image): two upload threads
  wrote the same piece at once and Windows refused the second. Each piece is now written once,
  and a write that Windows (or an antivirus scanner) briefly blocks is retried.
- Uninstalling removes the program, its shortcuts and its *Start with Windows* entry; your
  settings and backup jobs stay in `%LOCALAPPDATA%\DiskWorks`, and backups at their destinations
  are never touched.

## 0.7.0 - 2026-12-03

- **New Backup tab.** Back up files, folders, everything on a drive, or a whole drive image to:
  - **a folder or another drive** (a USB drive is recognised even when it gets a different letter),
    a mapped drive or `\\server\share`, or your OneDrive / Dropbox / Google Drive folder;
  - **a network share (SMB)** with its user name and password;
  - **an SFTP server**, with a password or key file (DiskWorks remembers the server's identity and
    refuses to connect if it changes);
  - **cloud storage**: Amazon S3, Backblaze B2, Wasabi, Cloudflare R2, MinIO and other
    S3-compatible services.
- **Versions, like Time Machine.** Every backup is a version you can restore from. Only what
  changed is stored again: unchanged files are not even re-read, a changed file stores only its
  changed parts, and a drive image stores only the parts of the drive that changed. You choose how
  many to keep — every version for 24 hours, one a day for 30 days, one a week for 52 weeks, one a
  month (or forever), and a maximum number. Lock a version to keep it no matter what.
- **When it runs:** every hour (or 2, 4, 6, 12 hours), daily or weekly at a set time, only when
  you click *Back up now*, and — for a drive — **when you plug it in**. A backup missed while the
  computer was off runs as soon as possible. Scheduled backups run while DiskWorks is open or in
  the tray; turn on *Start with Windows* so they run after you sign in.
- **Encryption** with a password (AES-256); without it the backup cannot be read, file names
  included. **Verify** reads back everything written and checks it; *Check the backup* and
  *Verify every byte* re-check later. **Skip lists** leave out `*.tmp`, `node_modules` or any
  name or path you add.
- **Restore** any version: browse its folders, tick files or folders (or a drive image), and put
  them back where they were (keeping both, replacing, or skipping files that are there) or into
  another folder. **Open a backup** restores from a backup made on another computer.

## 0.6.0 - 2026-12-02

- **New look: "Sunset".** The DiskWorks icon is now an orange-to-pink tile, everywhere: the
  window, the tray, the taskbar, and — for the first time — the `.exe` and the Mac app (they
  had the packaging tool's default icon until now). The app's accent colour follows: pink
  links and highlights, and the orange-to-pink gradient on the main buttons, the selected
  tab, mode cards, filters and progress bars. Warnings stay amber and dangerous actions red.
- **Tray menu: Start with Windows and Close to tray**, each with a check mark when on.
  *Start with Windows* (*Start at login* on Linux and macOS) starts DiskWorks quietly in the
  tray when you sign in; click the icon to open it. *Close to tray* is the existing "keep
  running in the tray when the window is closed" setting. Both are in Settings → Window too.
- New `--tray` start option (used by the sign-in entry): starts hidden in the tray, or shows
  the window where there is no tray.

## 0.5.15 - 2026-12-02

- **Multiboot USB: Ventoy's options fold away when the stick is up to date.** With the newest
  Ventoy already on the stick, the panel shows one line — *✓ Ventoy 1.1.12 is on … and up to
  date* — and *Update all ISOs*; the release details, *Reinstall boot files* and *Start over*
  are behind **Ventoy options ▸** (and *Hide Ventoy options* folds them again). A stick
  without Ventoy, or with an older one, still shows everything.

## 0.5.14 - 2026-12-02

- **Downloads list: the size of each download** is shown beside its button, with the version
  (e.g. *26.04.1 · 2.73 GiB*). DiskWorks asks the publisher's server for the size without
  downloading anything; when a server does not say, it shows *size ?*.
- The buttons now just say **Download** or **Update** and are all the same width; the version
  moved out of the button, next to the size.

## 0.5.13 - 2026-12-02

- **Drive space at the top of *Downloads…*:** used, free and total, with a bar (amber from
  85 % full, red from 95 %). Opened from a Ventoy stick it shows the stick; opened from *Write
  an image* it shows the disk that holds `Downloads/DiskWorks`. It follows running downloads
  and deletions.

## 0.5.12 - 2026-12-02

- **Keep is now a lock** right after each product's name (in the stick's ISO list and in
  *Downloads…*), instead of a switch in its own column on the right: **green and locked** = the
  file is kept when its update is downloaded; **amber and open** = the update replaces it.
  Click the lock to change it. For a file DiskWorks does not recognise, the lock comes first.

## 0.5.11 - 2026-12-02

- **Fix (updating ISOs on a stick):** an update replaced only one copy of a product — the
  newest one on the stick. An older copy beside it (e.g. an Ubuntu 20.04.2 next to the Ubuntu
  that was updated) stayed behind and kept showing a newer version. An update now replaces
  **every** copy of the product on the stick that is not switched to *Keep*, once the new one
  has been downloaded and checked.
- Older copies already left on a stick say so in the ISO list (*older copy — the newest … is
  also on the drive*), and **Remove older copies (n)** deletes them in one go (copies switched
  to *Keep* stay).

## 0.5.10 - 2026-12-02

- **Fix (updates):** the update check also asks GitHub for its latest release directly. GitHub's
  release list — the only thing DiskWorks read before — left 0.5.9 out for over half an hour
  after it was published (while GitHub's "latest release" already named it), so 0.5.8 kept
  saying it was up to date. A release found that way is checked like any other (full release,
  this platform's file, SHA-256).

## 0.5.9 - 2026-12-02

- **New: TrueNAS** in *Downloads…* → *Operating systems*:
  - **TrueNAS Community Edition**, the newest stable release (25.10.8 today), as linked from
    TrueNAS' download page. It moves to the next release by itself once TrueNAS publishes it.
  - **TrueNAS (beta / release candidate)**, the newest preview build (27.0.0-RC.1 today),
    for trying the next release.
  - Both are checked against the SHA-256 TrueNAS publishes beside each ISO, and an older
    TrueNAS ISO on a stick shows its update like the others.
- Releases are built one after another: a new release no longer cancels the one still being
  built (that left 0.5.6 and 0.5.7 as unfinished pre-releases on GitHub).

## 0.5.8 - 2026-12-02

- **The stick's ISO list is split into sections:** *Bootable utilities*, *Operating systems*,
  *Gaming* and *Not recognised*, each with its number of files, their size and how many have
  updates. Click a section heading to collapse or expand it; DiskWorks remembers it.
- **Update all** now sits right after *Add ISO…* (before *Downloads…*) in the stick's toolbar.

## 0.5.7 - 2026-12-02

- **Delete several ISOs from a Ventoy stick at once.**
  - The stick's ISO list has a tick box on every file (and one in the heading to select them
    all) and **Delete selected (n)**.
  - In *Downloads…* opened from a stick, the tick boxes also select items that are on the
    drive, and **Delete from drive (n)** deletes their files. A ticked item that can also be
    updated still counts for *Download selected*; each button says how many it acts on.
  - One confirmation lists the files first. Deleting also clears the file's Keep switch and
    DiskWorks' record of it (and its Ventoy memdisk entry). Deleting waits while a copy or
    download onto the stick is running.

## 0.5.6 - 2026-12-02

- **Update all ISOs on the main Multiboot USB panel:** next to the Ventoy update button,
  *Update all ISOs (n)* updates every ISO on the stick that has a newer release (each one
  checked, then replacing the old one unless it is switched to Keep). It says when everything
  is already the newest, or while DiskWorks is still asking the publishers.
- **Downloads list: filters and sections.** Filter by type (*Bootable utilities*,
  *Operating systems*, *Gaming*), by status (*Updates available*, *Not on the drive* /
  *Not downloaded*) and by name (search box). *Download all* and *Update all* act on what the
  filter shows. Click a section heading to collapse or expand it (*collapse all* /
  *expand all*); DiskWorks remembers which sections are collapsed.
- **Gaming has its own section** — Pop!_OS, CachyOS and Bazzite were listed at the very
  bottom of *Operating systems*, below Windows 11, where they were easy to miss.
- **Fix:** after the ISO list had refreshed a few times, one click on some buttons of the
  Multiboot USB panel (e.g. *Update Ventoy*) could act more than once.

## 0.5.5 - 2026-12-02

- **New: gaming distributions** in *Downloads…*: Pop!_OS (Intel / AMD and NVIDIA builds),
  CachyOS (desktop and handheld editions) and Bazzite (desktop, NVIDIA, and Deck for
  handhelds and living-room PCs). Also **Kali Linux** and **Clonezilla Live**. Each comes
  from its publisher and is checked against the publisher's own SHA-256. Bazzite uses one
  file name for every build, so its version is the date of the build.
- **Acronis and Macrium Reflect rescue media:** neither vendor publishes a rescue ISO to
  download; you make one with their app's Rescue Media Builder. Their rows link to the vendor
  and *Add the ISO you made…* puts it on the stick.
- Not added: **SteamOS** (Valve publishes the Steam Deck recovery images without checksums)
  and **Nobara** (its download server does not list its files).
- **The ISOs on a stick say what they are.** The stick's ISO list has a *What it is* column:
  DiskWorks recognises each file by DiskWorks' own record, by its file name, or — for a renamed
  file — by the volume label inside the ISO, then looks up the newest release at the publisher
  and shows **✓ newest** or **newer: …** with an **Update** button, plus **Update all**.
  Files DiskWorks does not know get a *find it on the web* link.
- **Keep, per ISO** (replaces 0.5.3's "Keep old versions" checkbox): a switch on each ISO on
  the stick, and on each download in the list. A file switched to *Keep* stays when its update
  is downloaded; otherwise the update replaces it once the new one has been checked. The
  switches are saved on the stick (`ventoy/diskworks-keep.json`), so they travel with it.

## 0.5.4 - 2026-12-02

- **Multiboot USB:** *Add ISO…*, *Downloads…* and *Refresh* now sit at the top of the
  stick's ISO list instead of below it, together with the copy progress, so they stay in
  reach however many ISOs are on the stick.

## 0.5.3 - 2026-12-02

- **New: operating systems.** *Downloads…* (Write mode and the Ventoy view) now lists
  operating systems beside the utilities: Ubuntu Desktop and Server (newest LTS), Debian
  (network installer, Live GNOME, Live KDE), Fedora Workstation and KDE, Linux Mint
  (Cinnamon), Arch Linux, openSUSE Tumbleweed, Rocky Linux and AlmaLinux (minimal), and
  Proxmox VE. Like the utilities, each comes from its publisher, is checked against the
  publisher's own SHA-256, can be downloaded several at a time, and shows when a newer
  release is out.
- **Windows 11:** *Microsoft's download page* opens Microsoft's page, where you download the
  ISO; *Check a downloaded ISO…* then checks it against the SHA-256 table Microsoft publishes
  there (e.g. "English 64-bit") and puts it on the Ventoy stick. A newer Windows 11 release is
  shown the same way. (DiskWorks does not download Windows itself.)
- **Keep old versions when updating:** a switch in the downloads list. On, an update adds the
  newest beside the version you have (on the stick and on this computer); off, it replaces it
  once the new one is checked, as before.
- **Fix: Memtest86+ download.** 9.00 renamed its file (`mt86plus_9.00_x86_64.iso.zip`), so
  the name DiskWorks expected had no checksum. File names are now taken from the
  publisher's own checksum list instead of being predicted. The image is saved as
  `mt86plus_9.00_x86_64.iso` (not a bare `memtest.iso`), and on a Ventoy stick it is added to
  Ventoy's `auto_memdisk` list, because Ventoy only boots it in memdisk mode on BIOS PCs.
- Removing a file from a Ventoy stick also removes it from that list and from DiskWorks'
  record on the stick.
- Lookups retry once when a mirror drops the connection.

## 0.5.2 - 2026-12-02

- **Several utilities at once.** The utilities list has a tick box on every row and
  **Download selected**, **Download all** and **Update all**. Each row shows its own progress
  and Cancel, and *Cancel all* stops the lot. Downloads to this computer run three at a time;
  downloads onto a Ventoy stick run one after another, so each ISO stays in one piece on
  the stick (Ventoy cannot boot some ISOs that are split up) — the stick's write speed is the
  limit either way.
- **Updates for utilities you already have.** Each row says which version you have and
  whether a newer one is out.
  - On this computer: *Update to …* downloads and checks the new version, then removes the
    old one from `Downloads/DiskWorks`.
  - On a Ventoy stick: *Update to … on the drive*. The new version is written and checked
    first; only then is the old file removed, so a failed or cancelled update leaves the old
    one working. DiskWorks keeps a small record of what it put on the stick
    (`ventoy/diskworks.json`, ignored by Ventoy) and also recognises utilities you copied
    there yourself by their file names.
- On a Ventoy stick the button is now **Utilities…** (download and update).

## 0.5.1 - 2026-12-02

- **New: download utilities straight onto a Ventoy stick.** *Download a utility…* on a
  Ventoy drive now has **Download to the drive** for every utility that boots from Ventoy
  (GParted Live, SystemRescue, Rescuezilla, ShredOS, netboot.xyz, Memtest86+, FreeDOS
  LiveCD). The file goes straight onto the stick, is checked there against the publisher's
  checksum, and only then appears in Ventoy's menu; a download that fails the check, is
  cancelled or does not fit is removed from the stick. Zipped utilities are fetched to this
  computer and only the checked image inside is put on the stick. Utilities already on the
  stick are marked.
- **Fix (Multiboot USB):** swapping USB sticks showed the previous stick's Ventoy (and its
  *Update* button) for the new one. Windows gives the next stick in the same slot the same
  disk number, and DiskWorks remembered what it had read by that number. It now remembers it
  per physical drive and its partitions, so a different stick is always read afresh.
- **Fix (Image tab):** plugging in or removing a drive now shows in the drive list within a
  few seconds; before, the list only refreshed when you switched modes.

## 0.5.0 - 2026-12-01

- **New: Multiboot USB (Ventoy)** — a fourth mode on the Image tab. Put
  [Ventoy](https://github.com/ventoy/Ventoy) on a USB stick, then just copy ISO files onto it
  and pick one from a menu when the stick boots.
  - DiskWorks looks up Ventoy's latest release on GitHub, downloads it when you ask and
    checks it against the release's published SHA-256.
  - **Install** erases the stick and writes Ventoy (MBR by default, GPT if you prefer) with an
    empty exFAT partition for your ISOs.
  - **Update** brings the Ventoy on a stick up to the newest release and leaves your ISOs
    alone.
  - Works the same on Windows, Linux and macOS: DiskWorks writes Ventoy's own boot files
    itself, so Ventoy's installer is not needed (it has no macOS version).
- **ISOs on the stick:** see every ISO / IMG / WIM / VHD on a Ventoy drive with the free
  space, **Add ISO…** (copied with progress and a SHA-256), **Remove**, and open the stick's
  partition if it is not mounted.
- **New: bootable utilities, like Rufus.** *Utilities…* in *Write an image* and *Add a
  utility…* on a Ventoy stick offer FreeDOS, Memtest86+, GParted Live, SystemRescue,
  Rescuezilla, ShredOS, Super Grub2 Disk and netboot.xyz. Each comes straight from its
  publisher, is checked against the checksum the publisher publishes (DiskWorks refuses a
  download it cannot check), and lands in `Downloads/DiskWorks`.
- **Fix:** with no USB stick plugged in, the Image tab said to tick *Show all disks* but did
  not show the box.

## 0.4.5 - 2026-11-13

- **Fix (Drive health):** *Unlock and read* now shows the health data after you allow the
  administrator prompt. It asked for the data before the unlocked helper had finished
  starting, found DiskWorks still locked and showed *Unlock and read* again, so a second
  click was needed. It now waits until the unlock has really finished (the button says
  "Waiting for permission…" meanwhile) and says so if the prompt was cancelled.
- The *Locked · Unlock* pill turns to *Unlocked* as soon as the unlock finishes, instead of
  up to six seconds later.

## 0.4.4 - 2026-11-13

- **Fix:** switching tabs no longer nudges the page sideways. Tabs long enough to scroll
  (Disks, Speed) showed a scrollbar and the others did not, so the page was 15 pixels
  narrower on some tabs than on others. The scrollbar's space is now always kept, so every
  tab lines up the same.

## 0.4.3 - 2026-11-13

- **Fix (Windows update):** the previous version's `DiskWorks.old.exe` was left beside the
  new one. Windows keeps the old file locked until the one-file launcher of the old
  DiskWorks has exited, which happens a moment after the app inside it, so the single
  delete attempt at start-up failed. The new version now waits for that launcher too, and
  keeps retrying the delete in the background for two minutes. A leftover from an earlier
  update is removed the same way, including the `DiskWorks.old-<number>.exe` name used when
  an older `.old.exe` was still in the way.

## 0.4.2 - 2026-11-13

Updates and the tray now follow the same standard as LinkTest.
- **Settings** (the new cog button next to About) holds the options, instead of About:
  *Updates* (the state, what changed, *Check for updates*, *Update DiskWorks*, and *Check for
  updates when DiskWorks starts and every 30 minutes*) and *Window* (*Minimize to the tray*,
  *Keep running in the tray when the window is closed*, and *Quit DiskWorks*).
- **Update now** button next to the version, pulsing brighter/darker whenever an update is
  waiting; one click updates (it turns into "Updating…"). DiskWorks now checks GitHub every
  30 minutes while it runs as well as at launch, so the button shows up soon after a release.
- Clicking the version opens What's new and checks for updates straight away; the result
  sits at the top with *Check for updates* and *Update now*.
- The launch prompt (*Update now* / *Skip for now*) appears once per launch, in one window,
  even after a reload.
- **Close to tray** (optional, off by default): closing the window keeps DiskWorks running in
  the tray. A window comes back from the tray the way it went in, maximized or not, and a
  minimized window's parked position (-32000) is no longer saved.
- The tray menu is *Open DiskWorks*, *Update DiskWorks* (with the new version when one is
  waiting) and *Quit DiskWorks*; the icon gets an amber dot while an update waits. macOS has
  no tray icon: the Dock keeps DiskWorks, as with LinkTest.

## 0.4.1 - 2026-11-13

- **Fix (Linux, macOS):** a window that reopened where a disconnected monitor used to be
  now moves back onto a screen. The check always failed on these platforms because
  pywebview's screen list is a proxy that only pretends to be a function; DiskWorks now
  reads it as the list it is. (Windows was not affected.)
- First release published to test the online update from 0.4.0.

## 0.4.0 - 2026-11-13

- **Update DiskWorks online.** Every time DiskWorks starts it asks GitHub for the newest
  release; when there is one it shows what changed since your version and asks **Update
  now** or **Skip for now** (skipping asks again at the next launch). *Check for updates*
  (About, the tray icon's menu, or the version pill) does the same on demand. *Update now*
  downloads this platform's build, checks its SHA-256 against the
  one published with it, puts it in place of the running DiskWorks and restarts into it; the
  release notes open after the restart. Nothing is changed if the download or the check
  fails. A disk job in progress blocks the update. When an update is waiting, the version
  pill reads *Update to …* and the tray icon gets an amber dot. The launch check can be
  turned off in About (*Check for updates when DiskWorks starts*). Running from source, it
  tells you to `git pull` instead.
- **System tray.** A DiskWorks icon in the tray (the menu bar on a Mac) while it runs, like
  SNMPathy's: *Open DiskWorks*, a status line (version, unlocked, a running job, an update),
  *Minimize to tray*, *Check for updates… / Update to …*, *Quit DiskWorks*. With
  *Minimize to tray* on (the default, also in About), minimizing the window hides it into the
  tray; clicking the icon or starting DiskWorks again brings it back. Quit refuses while a
  disk job runs. On a Linux desktop without a tray (GNOME without the AppIndicator
  extension) there is no icon and minimizing works as before.
- **Builds for all three platforms on GitHub.** `.github/workflows/release.yml` (replaces
  `build-mac.yml`) builds Windows, Linux and macOS for every push to `main`, runs the unit
  checks and a headless start on each, and publishes `DiskWorks-<v>-win64.exe`,
  `DiskWorks-<v>-linux-x86_64` and `DiskWorks-<v>-mac-arm64.zip` with `.sha256` files on
  the release `v<v>`, which becomes the latest release once all three are in. The Mac build
  moved to GitHub's `macos-15` runner (macOS 14 runners are retired), and the Windows build
  fetches 7-Zip 25.01 from 7-Zip's versioned GitHub release (the unversioned 7-zip.org link
  now serves a newer build, which the pinned checksum rightly refused).

## 0.3.3 - 2026-10-05

- **macOS build alongside every build.** PyInstaller cannot make a Mac app on Windows or
  Linux, so a GitHub workflow (`.github/workflows/build-mac.yml`, now `release.yml`) now builds
  `DiskWorks.app` on an Apple Silicon Mac runner for every push to `main`: it runs the
  macOS unit checks, builds with `build-mac.sh`, starts the app headless to check it, and
  attaches `DiskWorks-<version>-mac-arm64.zip` to the release `v<version>`.
- `python build.py` on Windows or Linux now also fills `dist/mac-arm64/`: the Mac app for
  this version when GitHub has finished building it, the source zip, and
  `BUILD-ON-MAC.txt` with steps both for running the ready-made app (including getting past
  the "unidentified developer" block) and for compiling it yourself on a Mac.
  `--no-mac` skips this.

## 0.3.2 - 2026-10-05

- **Space:** click the middle of the rings to go back up one folder, the way DaisyDisk does.
  Inside a folder the centre shows an ↑ arrow and highlights on hover; at the top of the
  scan it does nothing. The **Up** button is now shown only in the Treemap view.

## 0.3.1 - 2026-10-05

- **Space:** free space is now hidden by default in both the rings and the treemap, so the
  picture shows only what is on the drive. Tick **Show free space** above the picture to
  bring it back at a drive's root; the choice is remembered.

## 0.3.0 - 2026-10-04

- **Disks: Drive health (S.M.A.R.T.).** Right-click a disk (or use its Actions strip) →
  *Drive health*. DiskWorks reads the drive's self-monitoring data and sums it up as
  **Good**, **Caution** or **Bad** with the reasons spelled out, then shows the figures:
  temperature, time powered on, power cycles, total written, life used, reallocated /
  pending / uncorrectable sectors (or spare capacity and media errors on NVMe), the full
  attribute table with current / worst / threshold / raw, the NVMe health log, the
  self-test history, and a *Run short self-test* button. *Copy report* puts it all on the
  clipboard. Reading needs Unlock (the drive is asked directly); nothing is changed on the
  disk. A chip on the disk bar and in the detail pane remembers the last verdict.
  Sources: smartctl (smartmontools 7.5, now bundled on Windows and Linux; `brew install
  smartmontools` on a Mac), with fallbacks to Windows' storage reliability counters and
  the WMI failure-prediction attribute block, and to `diskutil`'s SMART status on macOS.
- **Space: treemap view (WizTree style).** A *Rings / Treemap* switch above the picture.
  The treemap tiles the folder being viewed: folders are frames with a name strip and their
  contents drawn inside (four levels deep, tiles too small to see are summed), files are
  coloured by what they are (video, pictures, music, archives, documents, code, programs
  and system files, disk images, databases) with a legend. Hover for size and share, click
  a folder's name strip or double-click to open it, click a file to tick it. Free space is
  part of the picture at a drive's root, as in the rings.
- **Space: largest files and file types.** Two new sections under the picture: the 200
  largest files anywhere in the scan (tickable for Move to Trash / Delete, click to jump to
  the folder) and the totals per file type with share bars. Version suffixes such as
  `.so.1` do not count as a type.
- Linux: `partx` and `smartctl` join the bundled tools (`fetch-helpers.py linux-tools`);
  Windows: `fetch-helpers.py win64` unpacks `smartctl.exe` from the smartmontools installer
  (SHA-256 pinned) next to 7-Zip. Both are optional: without them the health panel says
  what it could not read.

## 0.2.2 - 2026-09-22

- **Fix (Linux, operations):** after a partition-table write the engine now checks that the
  kernel actually picked the table up. On some kernels the re-read request succeeds without
  registering the new partitions (seen with loop devices on Linux 6.18), so
  `/dev/<disk>p1` never appeared and the format step failed with "did not appear". When the
  kernel's partition count differs from the table's, the helper runs `partx -u` (per-partition
  add / remove / resize), then `partprobe`, and logs both counts. Nothing runs when they agree.
  `partx` joins the bundled util-linux tools.
- **Fix (Linux, operations):** the helper's safety check before each step ("the disks changed
  since the plan was made") compared against the raw `lsblk` view, which has no partition-table
  type where no udev database exists (containers, minimal systems) and therefore refused every
  step on such a disk. It now compares against the same refined view the window planned on.
- Verified in a Linux container (root, loop disks, Python 3.14): 17 operation steps in three
  queues (GPT table, create ext4 / exFAT, label, shrink ext4, check, delete, FAT32 format,
  zero-wipe), the imaging round trip (raw write + verify, `.img.zst` backup + manifest +
  verify, sparse raw backup) and the ext4 access ladder (mount, list, unmount).

## 0.2.1 - 2026-09-22

- **Fix (Speed):** testing the Windows system drive (C:) failed with "Access is denied".
  Windows does not let a normal user create a file at the root of C:, so the test file
  is now placed in a writable folder on the chosen drive — your Temp folder or home
  folder when they live on that drive, else the drive root, else a `DiskWorks-speedtest`
  folder — and the status line says where. The file is still removed afterwards.
- The project is now a git repository (`.gitignore` keeps builds, bundled tools, caches
  and machine-specific fixtures out).

## 0.2.0 - 2026-09-11

- **Unlock pill:** a padlock icon shows the state at a glance — closed while locked
  ("Locked · Unlock"), open once unlocked, dotted while the prompt is up. The same
  icon marks locked partitions and locked actions instead of an emoji.
- **Disks:** resize by dragging. A partition that can grow into the free space to its
  right, or shrink, gets a grip on its right edge; drag it and a label follows with the
  new size and the change; release to queue the resize, Esc cancels. One pending
  resize per partition (a new drag replaces the old one). The Resize dialog stays for
  exact numbers; both produce the same operation.
- **Speed tab** (new): a Blackmagic-style disk speed test. Writes a temporary file to
  the chosen drive and reads it back with the operating-system cache switched off
  (Windows `FILE_FLAG_NO_BUFFERING`, Linux `O_DIRECT`, macOS `F_NOCACHE`), repeats
  until stopped, shows live dials, a run history with averages and a "Will it work?"
  table of common video formats. The test file is removed afterwards.
- **Space tab** (new): DaisyDisk-style rings of what uses a drive or folder. Click a
  slice or a row to look inside, tick files or folders and move them to the Recycle
  Bin / Trash (or delete them for good after typing "delete"), or reveal them in the
  file manager. Only items inside the scanned folder can be removed; system folders
  are refused.
- **Access:** the read-only browser is here, built on **7-Zip** (bundled on Windows
  and Linux, `brew install 7zip` on a Mac): list folders and files with sizes and
  dates on any partition 7-Zip can read — APFS, HFS+, ext2/3/4, NTFS, FAT, UDF, ISO —
  and copy files or folders out to a chosen folder with progress. Mac partitions are
  now handled on Windows and Linux: HFS+ read-only through the Linux kernel driver,
  APFS through `apfs-dkms` where installed, the browser everywhere. Where only a
  commercial driver adds write access (Paragon HFS+ / APFS for Windows, MacDrive,
  Paragon extFS / NTFS for Mac, Tuxera) the ladder names it with its website; nothing
  is installed.
- **macOS:** DiskWorks builds and runs on a Mac (Apple Silicon or Intel): the Disks
  view through `diskutil`, Unlock through the standard administrator prompt,
  operations through `diskutil partitionDisk / addPartition / eraseVolume /
  resizeVolume / apfs resizeContainer / rename / verifyVolume`, imaging on
  `/dev/rdiskN`, the Access ladder for NTFS (built-in read-only, ntfs-3g through
  macFUSE) and ext (ExtendFS / ext4fuse), Speed and Space. Build with
  `./build-mac.sh`; `MACOS.md` has the steps, the first-start prompts and a smoke
  checklist. The port was written and unit-checked on Windows against recorded
  `diskutil` output; its first run on Mac hardware is still to come.
- **Linux:** HFS+ can be created and checked with the bundled `mkfs.hfsplus` /
  `fsck.hfsplus`; 7-Zip (`7zz`) is bundled.
- **Fix:** a speed-test read pass no longer truncates the file it is about to read.

## 0.1.1 - 2026-09-11

- **Disks:** right-click a partition, unallocated space or a disk (in the bars or the
  volume table) for its options — the same operations as before plus shortcuts to
  **Open in Windows / Linux…** (Access tab) and **Back up…** / **Write an image to
  this disk…** (Image tab). Locked entries show why.
- **Disks:** the detail card now starts with an **Actions** strip right under the
  title, and the details are laid out in tiles across the whole card instead of one
  narrow column.
- **Disks:** the disk that runs this computer is hidden by default; **Show system
  disks** in the toolbar brings it back (every launch starts hidden).
- **Fix:** the New-partition dialog offered a size that could exceed the free space
  (it rounded the gap to whole MiB, and a partition ending at the very end of a disk
  was not aligned). Sizes are now limited to the 1 MiB-aligned maximum that fits —
  the same limit Windows applies — and typed values snap back into range. Unallocated
  space is reported with that usable size.
- **Fix:** the Image tab's default backup file name could repeat itself when the
  backup mode was opened from the Disks tab; the detail pane no longer lists a drive
  letter twice.

## 0.1.0 - 2026-09-11

First runnable build, Windows and Linux.

- **Disks:** Disk-Management-style view — a volume table plus one proportional bar
  per disk with unallocated space hatched; disk and partition detail panes (type
  GUIDs with names, offsets, sector alignment, BitLocker state, protection reasons);
  live refresh when drives come and go. Viewing never needs administrator rights.
- **Unlock:** one administrator prompt (UAC / polkit) starts a small helper process
  for the rest of the session; the window itself never runs elevated. Once unlocked,
  partitions Windows calls "Unknown" are identified from their own signature (ext4,
  btrfs, xfs, LUKS, swap, …) and BitLocker status is shown.
- **Operations (GParted-style queue):** create, delete, format (NTFS, exFAT, FAT32,
  FAT16, ext2/3/4, xfs, btrfs, f2fs, swap; ReFS where the edition allows), label,
  drive letter, resize (grow / shrink with the true minimum measured first), check,
  new partition table (GPT / MBR), wipe. Changes queue up and preview in the bars;
  **Apply** runs them with live progress; **Show commands** lists exactly what will
  run. System, EFI, Reserved, Recovery, BitLocker, LUKS and RAID/LVM partitions are
  protected; the running system volume allows only resize / label / check.
- **Image:** write raw images and hybrid ISOs (also `.gz` / `.xz` / `.zst` / `.bz2`
  compressed, fixed VHD) to a removable drive with read-back verification; back a
  disk or one partition up to a sparse `.img` or a zstd `.img.zst` with a JSON
  manifest (checksum, layout); restore a backup; verify a file against a drive.
  Windows installation ISOs are recognised and explained (ISO mode comes later).
- **Access:** for a partition this computer cannot open by itself, the ladder shows
  what applies — built into the OS, an installed driver, attach to WSL (Windows;
  with the removable-flash and boot-disk exclusions explained), driver install
  offers and the read-only browser (both marked as coming later) — and opens it
  with one click: drive letter on Windows, kernel-driver mount or the bundled
  ntfs-3g on Linux, `wsl --mount` for Linux filesystems on fixed disks.
- **Log:** every command with exit code, timing and output; saveable.
- **Self-contained:** the Linux binary carries 53 partition and filesystem tools
  (util-linux, gdisk, e2fsprogs, xfsprogs, btrfs-progs, ntfs-3g, dosfstools,
  exfatprogs, f2fs-tools, fatresize, cryptsetup) with their libraries; the Windows
  binary needs only what ships with Windows. Nothing is downloaded at run time.
- Not yet: partition move, Windows-install ISO mode, FAT32 above 32 GiB on Windows,
  the in-app read-only browser, driver installers (see `REQUIREMENTS.md`).

## 0.0.1 - 2026-09-11

- Architecture and requirements documents written (`ARCHITECTURE.md`,
  `REQUIREMENTS.md`); no code yet.
- Decisions recorded: name DiskWorks; unprivileged window plus one elevated helper
  per session; Storage cmdlets on Windows and sfdisk on Linux as the partition
  engines; Linux tools bundled in the binary; foreign filesystems handled by a
  ladder that ends in an offer to install an open-source driver; imaging in the
  first build = raw/hybrid-ISO writing, Windows install ISO mode, backup and
  restore to compressed sparse images.
