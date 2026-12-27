# Gentoo rescue USB image

## Downloads

- Full USB image ([gentoo-rescue.raw](https://gentoo-rescue.v7k.me/gentoo-rescue/latest/gentoo-rescue.raw)) and its [SHA-256 checksum](https://gentoo-rescue.v7k.me/gentoo-rescue/latest/gentoo-rescue.raw.sha256)
- Offline updates ([vmlinuz](https://gentoo-rescue.v7k.me/gentoo-rescue/latest/vmlinuz), [initramfs.img](https://gentoo-rescue.v7k.me/gentoo-rescue/latest/initramfs.img), and [root.squashfs](https://gentoo-rescue.v7k.me/gentoo-rescue/latest/root.squashfs)) and their [SHA256SUMS manifest](https://gentoo-rescue.v7k.me/gentoo-rescue/latest/SHA256SUMS)

Browse all files in the [public download directory](https://gentoo-rescue.v7k.me/).

## Build

Build all ten images in Corvus, run the local and integration tests, and
publish the nine public images to the download server.

```sh
python3 scripts/build.py
```

Run the release workflow on the first Corvus node with access to its local
image files and the download server. Plain `make` runs the same workflow.
Register the `corvus` SSH key for the local full test-node image and configure
the [integration test prerequisites](#validation). Uploads start after both
test suites pass. The default workflow runs `doas eix-sync` before building
and `crv disk cleanup --all` after every upload succeeds. For unattended
runs, configure noninteractive `doas` authorization for `eix-sync`.

Use `make build` to build all ten images with the current image policy or
`make rebuild` to build all ten with the `overwrite` policy. To build the
2 GiB rescue disk and its templates, run `make build-image IMAGE=gentoo-rescue`. Use
`python3 scripts/build.py check` to check the registered rescue disk and templates.

Install [Corvus](https://github.com/vonabarak/corvus) with the Python client
and use the same Python environment for the development requirements.
Install the development dependencies from the rescue checkout:

```sh
python -m pip install -r requirements-dev.txt
```

The [Imgkiln image builder](docs/image-builder.md) is included in this checkout and
in the executable recipes sent to Corvus.
Put `crv` on PATH and point `CORVUS_SHARE_DIR` at the shared Corvus files containing
`yaml/check-images.sh`. The default is `/usr/share/corvus`. For a binary release, use the
extracted release root and install the bundled Corvus wheel.
Dependency checks use Bash and jq. Publishing uses SSH, SCP, curl, and qemu-img. The Corvus host needs the
`corvus` network, registered `ovmf-code` and `ovmf-vars` images, and a writable
`GENTOO_CACHE_DIR` for virtiofs. Use `PYTHON=/absolute/path/to/python` to select
the interpreter.

Every build needs an existing Gentoo repository on its Corvus build node.
The bake VM mounts `/var/db/repos/gentoo` read-only by default. Set
`GENTOO_PORTAGE_TREE=/absolute/path` for Make or the release workflow, pass
`--host-portage-tree /absolute/path` to `scripts/build.py build`, or use
`--var host_portage_tree=/absolute/path` with direct `crv build` calls.
Use the root of a trusted Gentoo repository and finish syncing it before
starting a build. The node must be able to read the selected directory.
Existing `GENTOO_CACHE_DIR/portage` generations can be deleted once older
builders that use them have been retired.

### Building on an 8 GiB host

The default bake VM uses 5 GiB RAM and two vCPUs. Run one build or boot
test VM at a time and keep host swap enabled. The defaults were sized for an
8 GiB host with 10 GiB of swap. Stop idle retained builders before the next
run, keeping their disks for diagnosis.

Set `BAKE_RAM` and `BUILD_JOBS` to override the default 5 GiB allocation and
two compiler jobs. The corresponding direct `crv build` variables are
`bake_ram` and `build_jobs`. Portage builds one package at a time. Allow disk
space for the builder overlay, package scratch space and caches, and output
images. The full Corvus recipe also needs 4 GiB for temporary guest swap.
Cold source builds can take several hours.

### Corvus Gentoo test nodes

`corvus-test-node-base` layers the nested VM tooling, PostgreSQL, VDE networking,
and integration services over the glibc/systemd headless image. Publish its
QCOW2 and checksum before refreshing the Corvus integration image. Corvus
imports the base and adds its local test account and SSH key via
`make image IMAGE=corvus-test-node`.

```sh
python3 scripts/build.py build corvus-test-node-base
python3 scripts/build.py upload corvus-test-node-base
```

For development with Corvus executables preinstalled, build the full image
locally. The build registers a Cloud-init runtime template using the same name.
Register the `corvus` SSH key before building the full image. The template attaches the
configured `GENTOO_CACHE_DIR` as a virtiofs package cache.

```sh
python3 scripts/build.py build corvus-test-node-full
crv template instantiate corvus-test-node-full my-corvus-dev
```

Use `make plan IMAGE=corvus-test-node-base` or
`make plan IMAGE=corvus-test-node-full` to inspect the build stages.

### Rescue image

The package installation root defaults to a directory at `/mnt/sysroot`
on the bake VM's system disk. Allow free space there for the uncompressed
installation and build scratch files. On a larger host, use
`make build-image IMAGE=gentoo-rescue RESCUE_TMPFS=true BAKE_RAM=24G` to stage
the installation in a 16 GiB tmpfs. This option requires at least 20 GiB of
usable guest RAM. The direct Corvus variable is `rescue_tmpfs`.

The build reports the compressed root filesystem size and available ext4 space.
First writable boot expands storage to the USB stick's capacity.

Rescue builds prefer `gentoo-glibc-systemd-builder:candidate` and fall back
to `gentoo-glibc-systemd-builder:latest`. When neither exists, the build script
creates a candidate builder from the matching cloud-init seed, preferring
`:candidate` and falling back to `:stable`. Rescue builds default to
`IMAGE_POLICY=update`, skipping publication
when the rescue recipe is unchanged. Package selection uses the unmasked
**stable amd64** packages from the host tree with the stable systemd profile.
Builds publish new versions to `:candidate`. Corvus also moves its automatic
`:latest` alias, so Corvus integration fixtures select `:stable`. Changes within the host tree do not trigger a build; use
`IMAGE_POLICY=overwrite` to force an image build. Explicit policy overrides still work.
`make ensure` fills missing rescue outputs. Run
`python3 scripts/build.py rebuild gentoo-rescue` to force a new rescue image
using the registered builder, creating the builder if it is missing. Compatible package caches speed up installation; packages
may be compiled from source when the selected version is unavailable as a binary.

Rescue verifies downloaded binary packages using Portage’s trust configuration.
Unsigned locally built packages remain usable in the trusted shared cache.

The registered glibc/systemd builder provides native tools and caches. Rescue
builds the latest stable amd64 Gentoo sources in the 6.18 series using the full
configuration in `recipes/gentoo-rescue/assets/kernel/rescue-amd64.config`. It includes linux-firmware
and a generic, non-hostonly dracut initramfs. The recipe checks required hardware
options, boot drivers, and SquashFS/OverlayFS support before publication.
The configuration starts from Gentoo's 6.18 amd64 distribution kernel and
enables drivers also found in the LiveCD, including Cadence USB3 PCI and GPIB.

Kernel archives are stored in `kernels/` under the shared cache. They use the
`gentoo-rescue` prefix for the hardware kernel and `corvus-vm` for the VM kernel.
Filenames include the source version and the configuration SHA-256. The first
build of each matching kernel populates the shared cache. Older archives stay
in their original directories for older builds.

In `recipes/gentoo-rescue/`, `build.py` composes the stages in `rescue_stages.py` with the shared builder
stages. The bundle includes the recipe-local module. The YAML uploads
`assets/` as a directory. Files under `assets/root/` mirror their destinations
in the target root filesystem. The other asset directories hold shared
systemd drop-ins, Portage policy, and the GRUB template. The build fills in
the carrier UUID in that template and generates the payload checksum manifest.

## Rescue utilities

The image includes BIOS and UEFI GRUB repair tools, FSArchiver, Borg, rclone,
XFS dump and restore, and the QEMU disk utilities `qemu-img` and `qemu-nbd`.
Network tools include `socat`, `iperf3`, `nmap`, `dig`, `smbclient`, and
`mount.cifs`. Hardware diagnostics include `dmidecode`, `lsscsi`, `sg_inq`,
`hdparm`, `lshw`, `hwinfo`, `ipmitool`, `memtester`, and `picocom`.

To enable multipath for the current session, configure `/etc/multipath.conf`
for the intended disks, then run:

```sh
rm /etc/udev/rules.d/56-multipath.rules
udevadm control --reload
systemctl unmask multipathd.service multipathd.socket
systemctl start multipathd.service
multipath -ll
```

## Disk and runtime

| GPT partition | Size | Format | Use |
| --- | --- | --- | --- |
| 1 | 1 MiB | BIOS boot | BIOS GRUB |
| 2 | 64 MiB | FAT32 | Removable UEFI GRUB; normally unmounted |
| 3 | Remaining space | ext4, `rescue-data` | Kernel, initramfs, compressed root and persistent home |

The ESP holds `/EFI/BOOT/BOOTX64.EFI`, `/grub/grub.cfg` and both GRUB
module sets. Its menu waits 300 seconds, reports kernel/initramfs loading and
searches the ext4 UUID. Select **Gentoo rescue (verify boot files)**
to check every file listed in `SHA256SUMS` before GRUB loads Linux. The list
covers the kernel, initramfs and SquashFS. A failed check cancels that boot entry. The ext4 partition contains:

```text
vmlinuz
initramfs.img
root.squashfs
packages.txt
SHA256SUMS
```

The build records its UTC timestamp, the compiled kernel release, and all
installed Gentoo package versions in `packages.txt`, with one package and
version per line. The `rescue-update` preview shows the kernel release when
it differs between inventories or is newly recorded.
It appears at `/root/packages.txt` on writable and copy-to-RAM boots.

A custom generic dracut module mounts this partition under
`/run/initramfs/rescue-media`, mounts the squashfs file read-only through a loop
device, and supplies a tmpfs OverlayFS for `/`. These mounts survive switch-root.
A small, versioned shutdown initramfs inside the squashfs lets dracut release
them in dependency order without unpacking the boot archive's hardware firmware
into RAM again. The carrier is mounted
read-write when possible, otherwise read-only with journal replay disabled.
`/root` binds the ext4 partition root only if writable,
with free blocks/inodes and a successful synchronized write probe. Otherwise it
is an empty tmpfs; fallback never unmounts the carrier backing the running root.
Changes elsewhere, including installed packages and configuration, vanish on reboot.
Carrier corruption that prevents reading the kernel or squashfs can prevent boot.

On writable boot, `rescue-grow` validates the boot UUID, ext4 label, parent disk
and exact three-partition GPT layout before extending partition 3 and its ext4
filesystem. It retries filesystem growth on later boots, including after partial
growth. Failures do not prevent home fallback or console login. Other disks are
never selected for expansion. Read-only media skip expansion and persistent home.

The bake template uses 8 CPUs. The build compresses the staging tree with
XZ SquashFS (1 MiB blocks, 2 GiB compressor memory limit) and writes the
result to the target ext4 partition.

Local consoles log in automatically as root; the root password is locked. Use
only where unrestricted local root access is appropriate. SSH starts automatically;
install a public key in `/root/.ssh/authorized_keys` for root login. SSH host keys
persist under `/root/.ssh/host-keys` and are generated on first boot.
The default locale is `C.UTF-8`, and `en_US.UTF-8` is available for SSH clients
that forward their locale settings.

Local Linux virtual consoles use the Terminus font. Logins open a plain shell.
Run `neofetch` to display system information or `tmux` to start a tmux session.
The system-wide tmux configuration starts CMatrix after 10 minutes of
inactivity in an attached session. Press any key to return to the session.

GPM starts at boot. With a supported mouse, drag with the left button to
select text and middle-click to paste on a Linux virtual console. The image
also includes `tree`, `lnav`, `rg`, and `fzf` for browsing directories, reading
logs, searching text, and fuzzy selection.

NetworkManager provides wired DHCP and automatically reconnects saved Wi-Fi
profiles. To connect and save a Wi-Fi network without a GUI:

```sh
nmcli --ask device wifi connect "YOUR_SSID"
```

Profiles and their passwords are stored in plain text in root-only files under
`/root/.config/NetworkManager/system-connections`. When persistent home is
unavailable, profiles, authorized keys, and host keys are temporary or absent;
the SSH host identity changes on each such boot.

QEMU guest-agent is enabled for VM testing.
Recovery disks are not mounted automatically; swap, RAID assembly and LVM
activation require explicit commands. Filesystem repair, partitioning, data
recovery, encryption, RAID/LVM, device diagnostics, networking and archive tools
are installed, including `mc`, `htop`, `strace`, `jq`, `yq`, `tmux`, `rar`,
`ncdu`, `lsof`, `exfatprogs`, and `mtr`. The `yq` command is the jq-based
YAML processor. No graphical desktop or ZFS is included.

Requires x86-64, BIOS or UEFI with Secure Boot disabled. Start with 4 GiB RAM;
2 GiB is the minimum target and available RAM limits volatile writes. There is
no persistent system overlay. Initial installation replaces the stick; subsequent
updates replace the three payload files and their checksums offline.

## Boot from RAM

Select **Gentoo rescue (copy to RAM)** to copy the `rescue-data` files into
tmpfs, including the kernel, initramfs, compressed root, and home dotfiles.
The copy skips the top-level `lost+found` directory. The USB is safe to remove
once the login prompt or shell appears. Home starts with the USB's SSH keys
and network profiles. Session changes disappear at reboot.

The copy must fit within half of physical RAM and leave at least 1 GiB of
boot-time available memory. It can take several minutes on a slow drive.
If RAM preparation fails, check `journalctl -u rescue-root.service` from
the emergency shell, or reboot and select **Gentoo rescue**.

## Export rescue payloads

Run this command with the Corvus Python client installed in the selected Python
environment and with access to the Corvus daemon.

```sh
make export
```

Use `PYTHON=/absolute/path/to/python` to select an environment.
Set `CORVUS_SOCKET` for a Unix socket or `CORVUS_HOST` and `CORVUS_PORT` for
TCP. TCP uses the Python client's default TLS configuration.

The first Corvus node must have the published `gentoo-rescue:candidate` image
and be able to instantiate the `gentoo-rescue-export` template.
The export command registers the helper using the candidate glibc headless disk.
The exporter attaches the rescue image read-only to a temporary VM, downloads
the boot files and the package inventory when present, verifies the boot
payload checksums, and deletes the VM. It writes the files to
`build/gentoo-rescue/`. Set `OUTPUT_DIR=/absolute/path` to override the
destination. Use a fresh output directory when exporting an older image
to avoid retaining a report from a previous export.

## Publish public downloads

Run `make upload` on the first Corvus node with read access to the local
`gentoo-rescue:candidate` raw image and access to the exporter VM template.
The command writes the update files and image checksum to `OUTPUT_DIR`
(default `build/gentoo-rescue`). The local `script` command from util-linux
keeps SCP progress visible in captured logs.

The configured SSH account on `gentoo-rescue.v7k.me` needs write access to
`/var/www/public`. Uploads stage and verify the complete release before
publishing it at `/<image>/<UTC datetime>/`. Each image has its own directory.
After verification on the server, the publisher atomically switches the
`latest` symlink and removes the previous timestamped release. The public
rescue URL is `/gentoo-rescue/latest/`. Rebuild older images to generate the
package inventory before uploading.

## Build and publish reusable Gentoo images

```sh
python3 scripts/build.py build gentoo-glibc-systemd-builder
python3 scripts/build.py build gentoo-glibc-systemd-headless
python3 scripts/build.py rebuild gentoo-glibc-systemd-headless-cloudinit
python3 scripts/build.py upload gentoo-glibc-systemd-headless
```

Use the corresponding `gentoo-musl-openrc-*` selectors for musl/OpenRC.

`gentoo-musl-openrc-minimal` is a 1 GiB BIOS/UEFI VirtIO image with a
writable ext4 root and a 1 MiB FAT12 ESP. OpenRC checks the root filesystem
before remounting it writable. The guest includes e2fsprogs and leaves the ESP
unmounted and unchecked.
It boots with `net.ifnames=0` to keep traditional interface names such as `eth0`.
OpenRC starts a serial login prompt on `ttyS0`. The image provides DHCPv4,
SSH over TCP and VSock, the QEMU guest agent, and ACPI shutdown. Root has no
usable password. SSH permits root login with an authorized public key.
Derivatives provision their own login accounts and public keys. SSH generates
host keys on first boot. The guest omits Bash, Portage, and the toolchain.
UEFI boot targets OVMF with Secure Boot disabled.
The build registers the headless `gentoo-musl-openrc-minimal` VM template.
It uses UEFI, one vCPU, 512 MiB of RAM, and a per-VM writable overlay.

```sh
make build-image IMAGE=gentoo-musl-openrc-minimal
make plan IMAGE=gentoo-musl-openrc-minimal
make upload-image IMAGE=gentoo-musl-openrc-minimal
python3 -m pytest -m integration -k minimal
crv template instantiate gentoo-musl-openrc-minimal minimal-vm
```

The default build refreshes both plain headless images, then builds both
cloud-init variants and rescue. It refreshes the builders before building the
minimal image, the shared test-node base, and the local full test-node image.
Each builder requires its matching candidate or stable headless cloud-init seed.
On a host without those tags, run `make -C yaml/gentoo` from the Corvus checkout
to import the verified public images as `:stable`. Each headless variant uses
the matching builder. The cloud-init variant uses the
plain image as its base. A single-image build prepares missing buildable
prerequisites and registers the result in Corvus.
Run uploads on the first Corvus node, where the registered QCOW2 files are
readable. Use `python3 scripts/build.py upload --all` to publish all nine registered
candidate images, including after a failed upload. Corvus retains the backing chain for
derived images. Keep each backing version while a registered image or VM depends on it. For downloads,
the publisher flattens backed QCOW2 images into temporary standalone copies.
The publisher exposes the disk and its
SHA-256 manifest under `/<image>/latest/`.

## Initial USB installation

Run on the first registered Corvus node with the local placement of
`gentoo-rescue:latest`. The write command requires root and uses the same
Corvus connection settings as the exporter. Pass those settings to the
process running under sudo if your installation uses a custom connection.
A separate export is unnecessary.

Use the whole unmounted USB device. Check its path before running:

```sh
sudo make usb-write DEVICE=/dev/disk/by-id/usb-…
```

All files on the drive will be replaced. Press Ctrl+C during the 10-second
countdown to cancel. The command reads the written image back to verify it.
The first writable boot expands storage to use the remaining device capacity.

## Enter a Gentoo installation

Run `rescue-chroot /dev/DEVICE` as root to mount a Gentoo root filesystem at
`/mnt/gentoo` and enter it. For a fresh installation, mount the target and
extract stage3 first. If you need a specific subvolume or a separate `/usr`,
mount those before running `rescue-chroot` without arguments. Activate or
unlock any required storage first and configure DNS in the target if needed.

The helper makes `/proc`, `/sys`, and `/dev` available in the chroot. Its mounts
are private to the session and disappear when it ends. Mounts you prepared
before running the helper remain in place.

## Update from a RAM boot

Boot **Gentoo rescue (copy to RAM)**, connect to the network, and leave or
reinsert the original USB drive. Run `rescue-update` from the root shell.
If the USB payloads and checksum manifest match the published checksums,
the script reports that the USB is up to date and exits. Otherwise it shows
the package inventory comparison and asks for confirmation, even if the
package inventories match. Use
`rescue-update --yes` to skip the prompt. To use another server or release
directory, pass `--source` with its HTTPS base URL:

```sh
rescue-update --source https://mirror.example.org/rescue/ --yes
```

The source must provide `SHA256SUMS`, `packages.txt`, and the three boot payloads.
If the installed updater still uses the old server root URL, run
`rescue-update --source https://gentoo-rescue.v7k.me/gentoo-rescue/latest` for
the first update.
To upgrade a USB whose updater expects `packages.md`, use the offline update
procedure below with a current export.

The USB needs room to stage every changed payload while keeping the existing
files. A normal writable boot can expand the rescue partition on a larger drive.
The update leaves the running RAM session alone. Reboot after it succeeds.
If replacement is interrupted, rerun the command before rebooting.

## Offline payload updates

Run `make export` to prepare the update files. Then boot another OS if
you are running from the rescue USB, unmount all partitions on it, and run:

```sh
sudo make usb-update DEVICE=/dev/disk/by-id/usb-…
```

The updater reads `build/gentoo-rescue/` by default. Set `OUTPUT_DIR` on
both Make commands to use a different directory, or pass `--source DIR`
when invoking `scripts/update_usb.py` directly.

The updater verifies the exported payload checksums, stages changed files,
and installs the checksum manifest last. It refreshes `packages.txt`
when the export includes it. With a legacy export, an existing report
remains a snapshot of the release that supplied it. The updater preserves
other persistent home files, the carrier UUID, and the existing ESP and GRUB menu. Leave enough free space
for the staged files. If the update is interrupted, rerun the command before
booting. To change the GRUB menu or migrate an older disk layout, back up home,
flash the current image, and restore home to the ext4 partition root.

## Validation

```sh
make check-python
make test
make test-integration
```

Use `make format` to apply Ruff and the multiline string formatter.
Install the development requirements in the selected Python environment.
Integration tests boot disposable overlays of all ten registered images.
They use `CORVUS_SOCKET` or `CORVUS_HOST` and `CORVUS_PORT`, and require
`ovmf-code` and `ovmf-vars` for UEFI. The cloud-init and builder cases and the
minimal DHCP case use the `corvus` network. Builder VMs mount the configured
`GENTOO_PORTAGE_TREE` tree (default `/var/db/repos/gentoo`) read-only and need access to a
Gentoo source mirror. The node-base boot tests mount `/var/empty` from the VM
host as a read-only virtiofs share. Set `CORVUS_TEST_NODE_BIN_DIR` to use
a different directory on the VM host.

The release workflow tests the registered `:candidate` images. For standalone
integration runs, set `RESCUE_IMAGE` or `MINIMAL_IMAGE` to select a different
registered version.
To run one image, use its name in a pytest selection, for example
`python3 -m pytest -m integration -k gentoo-glibc-systemd-builder`.

The runtime regression checks simulate healthy, absent, read-only, full,
inode-exhausted and I/O-failing storage, plus failed binds/remounts/unmounts.
They check empty home fallback without unmounting the carrier, and validate GRUB
and initramfs generator output. They do not substitute for boot tests.

The squashfs layout has passed QEMU boots with BIOS/virtio, BIOS/SATA,
UEFI/NVMe and UEFI/USB. Checks covered expansion of a compact image to 16 GiB,
idempotent reboots, persistent home, volatile `/etc`, and clean shutdown through
dracut's exit environment. A read-only USB boot with 2 GiB RAM used an empty
temporary home and left the complete disk hash unchanged.
An offline update from a separately built image preserved the destination's
different filesystem UUID, ESP hash and existing home files; payload checksums
and an offline ext4 check passed afterward. The updated disk booted through BIOS
and read-only UEFI/USB with 2 GiB RAM.

For each release, build through the real recipe and check staging capacity and bake
memory. Boot BIOS and UEFI with virtio, SATA, NVMe and USB storage. Verify squashfs
is read-only, `/` is writable OverlayFS, `/root` is the ext4 partition root,
the ESP stays unmounted, `/etc` changes vanish and home persists. Boot whole-media
read-only with 2 GiB RAM and compare the complete disk hash before/after.

Flash a compact export onto a larger disposable disk; verify GPT/partition and
filesystem expansion, persistent home, idempotent reboots, and offline payload
updates preserving UUID, ESP and home. Check full/inode-exhausted/read-only/I/O
fallback and interrupted growth/update recovery. Check clean shutdown unmounts
before hashing writable media. Confirm unrelated swap, RAID and LVM disks stay
inactive. Physical USB, keyboard, Ethernet and Wi-Fi tests must be recorded
separately from QEMU checks; the earlier layout was tested on physical hardware.
