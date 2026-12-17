# PendriveLinux Image Writer

A free, open-source tool that writes a disk image to a USB drive or SD card: [PendriveLinux OS](https://pendrivelinux.com/os/), a Linux ISO, a Raspberry Pi image, or any other bootable `.img` or `.iso`, compressed or not. For Windows and Linux; a Mac version is on the way.

**Download and user guide: [pendrivelinux.com/image-writer](https://pendrivelinux.com/image-writer/)**

<img src="https://pendrivelinux.com/wp-content/uploads/pendrivelinux-image-writer-ready.webp" alt="PendriveLinux Image Writer ready to write: step 1 shows a Debian ISO that matches its published checksum, step 2 a 32 GB SanDisk Ultra USB drive, and step 3 a Write to SanDisk Ultra (E:) button" width="520">

## Easy as 1, 2, 3

1. **Image**: select an `.img`, `.iso`, `.raw` or `.bin` file, also compressed as `.xz`, `.gz`, `.bz2` or `.zip`. A checksum file next to the image (`SHA256SUMS` and the like) is checked straight away.
2. **USB drive**: only USB sticks and SD cards are listed, never internal disks, and nothing is selected for you.
3. **Write**: the button names the drive, a last check shows exactly what will be erased, and after writing the whole image is read back and compared.

It also warns when an ISO can't start a computer from USB, as with Windows installer ISOs: use [Universal USB Installer](https://pendrivelinux.com/universal-usb-installer-easy-as-1-2-3/) for those. Nothing is installed on the computer.

## Screenshots

| When it starts | One last check |
|---|---|
| <img src="https://pendrivelinux.com/wp-content/uploads/pendrivelinux-image-writer-start.webp" alt="The Image Writer when it starts: no image selected, and a pulsing dot next to Waiting for a USB drive" width="400"> | <img src="https://pendrivelinux.com/wp-content/uploads/pendrivelinux-image-writer-confirm.webp" alt="The Erase this drive? check: the drive's name, size and letter in a red box, and an Erase and Write button that only turns on after ticking I've checked" width="400"> |
| **While it writes** | **The Checksum window** |
| <img src="https://pendrivelinux.com/wp-content/uploads/pendrivelinux-image-writer-writing.webp" alt="The Image Writer while writing: a progress bar, the speed, the time left and a Stop button" width="400"> | <img src="https://pendrivelinux.com/wp-content/uploads/pendrivelinux-image-writer-checksum.webp" alt="The Checksum window: SHA-256, SHA-512, SHA-1 and MD5 with Copy buttons, and a pasted checksum that matches" width="400"> |

## Download and run

Get the latest version, with its checksums, from the [download section](https://pendrivelinux.com/image-writer/#download).

| System | File | First run |
|---|---|---|
| Windows 10/11 | `pendrivelinux-image-writer-1.0-windows.exe` | Windows asks for administrator rights. If SmartScreen shows "Windows protected your PC", click **More info**, then **Run anyway**. |
| Linux (x86_64) | `pendrivelinux-image-writer-1.0-linux-x86_64` | Make it runnable (`chmod +x`, or Properties > Permissions), then double-click it. It asks for your password when you click Write. |
| macOS 11+ (coming: not released yet) | `pendrivelinux-image-writer-1.0-macos-arm64.zip` (Apple silicon) or `-x86_64.zip` (Intel) | Unzip it. Because it isn't signed and notarized: on macOS 14 and older, **right-click the app and choose Open**; on macOS 15 Sequoia and newer, open it once, then go to **System Settings > Privacy & Security** and click **Open Anyway**. It asks for your password when you click Write. |

When it's done:
- **Windows** may offer to "format" the drive. Click **Cancel**; it isn't broken, Windows just can't read Linux drives.
- **macOS** may say "The disk you attached was not readable". Click **Eject**.

## Which tool?

| | Image Writer | Universal USB Installer |
|---|---|---|
| What it does | Copies one image onto the whole drive, exactly | Puts several ISOs on one drive, with a guided setup and a boot menu |
| Best for | PendriveLinux OS, Raspberry Pi and SD card images, Linux ISOs | Windows installers, Linux ISOs and repair tools on one drive |
| The drive afterwards | Holds the image only | Room for more ISOs |

Want PendriveLinux OS next to your other tools on one drive? Install it with Universal USB Installer, which gives it its own partition.

## Command line (for testing)

```
pendrivelinux-image-writer --list                 # the drives it would offer, as JSON
pendrivelinux-image-writer --info IMAGE           # image size, type, ISO check, published checksum
pendrivelinux-image-writer --checksum IMAGE       # SHA-256, SHA-512, SHA-1 and MD5 of the file
pendrivelinux-image-writer --checksum IMAGE HASH  # compare: exit code 0 if it matches, 1 if not
pendrivelinux-image-writer --version
pendrivelinux-image-writer --selftest             # show the disclaimer and the window, close after 3 s (nothing saved)
```

## Building

Each system builds its own version. PyInstaller can't cross-build.

- **Linux:** `sudo apt install python3-tk python3-venv`, then `./build-linux.sh`. Build on the oldest Linux you want to support, for example Debian 11 or Ubuntu 22.04. The file runs there and on anything newer.
- **Windows:** install Python 3.12 from python.org, then run `build-windows.bat`.
- **macOS:** install Python 3.12 from python.org, then run `./build-macos.sh`.

The result lands in `release/`.

### No Mac? Use GitHub Actions

Push this folder to a GitHub repository. `.github/workflows/build.yml` builds all four versions (Linux, Windows, Mac Apple silicon, Mac Intel). It also tests each one end to end by writing an image to a real virtual disk and reading it back:

- **Linux:** a mounted loop device.
- **Windows:** a VHD with a drive letter.
- **macOS:** a RAM disk.

It also opens the real window on each system. Get the builds from the run's **Artifacts**: the **release** artifact holds all of them with a `SHA256SUMS` file, ready to upload to pendrivelinux.com. Builds aren't attached to GitHub releases.

The workflow runs on GitHub's hosted runners: on every change to `main`, on every `v*` tag, and from **Actions > build > Run workflow**.

### Tests

```
python3 -m unittest discover -s tests -v          # as root on Linux, this also writes to a mounted loop device
```

For test runs only, these environment variables are available:
- `PLX_TEST_DRIVES=1` also lists loop devices, VHDs and RAM disks.
- `PLX_TEST_DISK=diskN` names a RAM disk on macOS.
- `PLX_TEST_FILE=path` writes to a file instead of a drive.

## Signing (optional, later)

Unsigned builds work, but show the warnings above.
- **Windows:** removing SmartScreen's warning needs a code-signing certificate.
- **macOS:** removing the warning needs an Apple Developer ID ($99/year), `codesign` with the hardened runtime, and notarization with `notarytool`. Since macOS 15 Sequoia an unsigned app can only be opened through System Settings > Privacy & Security > Open Anyway, so signing matters much more on the Mac than on Windows.

## Safety rules in the code

- **What gets listed:** only removable or USB drives. Never the system or boot disk, and never a disk holding `/`, `/boot`, `/run/live/medium` or swap in use.
- **Re-check before writing:** the drive is checked again right before writing. The tool refuses if the image file is stored on that same drive, or if the drive is too small.
- **Nothing mounted:**
  - Linux: unmounts every partition, then opens the disk exclusively, so the system can't remount it during the write.
  - Windows: locks and dismounts every volume.
  - macOS: `diskutil unmountDisk`.
- **Administrator rights:**
  - Linux and macOS: only the small writing step runs as administrator (`pkexec` / macOS password prompt). The window runs as you.
  - Windows: the program runs elevated.
- **Read-back check:** everything written is read back and compared (SHA-256).

## The look

Two themes, the same on every system:
- **Light:** white background, the icon's amber for the one main button, and red only for erasing.
- **Dark:** the PendriveLinux site's colours: navy background (`#071d39`), navy panels (`#102b4d`), pale text (`#e5edf6`), and gold (`#efbd39`) for the step badges and the Write button. Erasing stays red, with white text on the Erase button and a lighter red for warning text, so it reads well on navy.

**Theme: System · Light · Dark** at the bottom of the window picks one. **System** is the default: it follows the computer's light/dark setting, and switches when that setting changes while the program is open.
- **Windows 10/11:** Settings > Personalization > Colors > "Choose your app mode". The title bar turns dark too.
- **Linux:** the desktop's color scheme, read through the desktop portal (GNOME 42+, KDE Plasma 5.24+), or else GNOME's `color-scheme` setting, KDE's colour scheme, or a GTK theme named `…-dark`.
- **macOS:** Appearance (Light/Dark), including the title bar.

Every text colour meets WCAG AA contrast (4.5:1) against what it sits on in both themes; `tests/` checks this.

The buttons are drawn by the program, so they look the same on Windows, macOS and Linux. Text uses each system's own font.

The step badges are pictures in `assets/` (`badge1-3.png`, `-dim` for steps not reached yet, `badge-done.png`, and a `-dark` version of each for the dark theme), at normal size and @2x for high-DPI screens. To restyle them, run `python3 tools/make-art.py [FONT.ttf]` (needs Pillow). They're drawn in Archivo Black (SIL Open Font License); only the pictures ship, not the font.

The theme and the "Don't show this again" choice are stored in `%LOCALAPPDATA%\PendriveLinux Image Writer\settings.json` on Windows, `~/Library/Application Support/PendriveLinux Image Writer/settings.json` on macOS, and `~/.config/pendrivelinux-image-writer/settings.json` on Linux.

## How it was made

PendriveLinux Image Writer was developed by Pendrive Linux with AI assistance (Claude, by Anthropic). Changes are reviewed, tested by the automatic tests in `tests/` and then built and tested on Windows and Linux before release.

## Bug reports and feedback

This repository doesn't take issues or pull requests. For bug reports and feedback, please use the [official Image Writer page](https://pendrivelinux.com/image-writer/). More free tools at [pendrivelinux.com](https://pendrivelinux.com/).

## License

GNU General Public License, version 2 or any later version (GPL-2.0-or-later), the same as Universal USB Installer. See `LICENSE`. `assets/Copying.txt` is what the disclaimer's "View full license" shows: the no-warranty notice, the credits for third-party parts, and the full license text.
