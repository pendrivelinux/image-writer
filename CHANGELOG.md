# PendriveLinux Image Writer changelog

## 1.0
- First release, for Windows 10 and 11 and 64-bit Linux. One file to run, nothing to install.
- Writes `.img`, `.iso`, `.raw` and `.bin` disk images to USB drives and SD cards, also when compressed as `.xz`, `.gz`, `.bz2` or `.zip` (unpacked as they're written).
- Lists only USB drives and SD cards, never picks one for you, checks the drive again right before writing, and asks you to confirm the exact drive before erasing it.
- Reads the whole drive back after writing and compares it with the image.
- Checks a `SHA256SUMS` (or SHA512, SHA1, MD5) file next to the image automatically; the Checksum window shows all four checksums and checks one you paste.
- Warns before writing an ISO that isn't made for USB, such as a Windows installer, and points you to Universal USB Installer or YUMI.
