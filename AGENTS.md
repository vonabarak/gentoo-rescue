# Gentoo rescue agent guide

This repository builds a bootable Gentoo rescue USB image using installed Corvus.

## Project map

- `recipes/` contains reusable builder and headless recipes.
- `recipes/gentoo-rescue/` contains the rescue recipe and its assets.
  `rescue.yml` defines the Corvus build pipeline and VM templates.
- `build.py` composes the image recipe. `rescue_stages.py` implements the
  rescue-specific stages on top of `imgkiln`.
- `assets/grub/` holds the menu template. `assets/root/` mirrors paths in
  the target filesystem, including dracut hooks and systemd configuration.
- `scripts/` contains the host-side export, upload, and USB tools, including
  the shared `usb_media.py` module.

## Build conventions

- Always store file contents in asset files and copy or render them during the
  build. Use asset templates for files that need runtime values. Keep file
  contents out of code string literals so they are easier to read and review.
- Use the installed Corvus Python client and the in-tree builder at `src/imgkiln`.
  `scripts/build.py` owns orchestration and accepts `PYTHON` and `CORVUS_SHARE_DIR`
  overrides. Keep Make targets as documented single-command delegates.
- Prefer the registered `gentoo-glibc-systemd-builder:candidate` and fall back
  to `:latest`. Build it from a candidate or stable glibc cloud-init seed when
  neither builder tag exists.
  Keep dependency preparation separate from rescue image publication.

## Boot and USB invariants

- GRUB locates the ext4 carrier by UUID. Keep `vmlinuz`, `initramfs.img`,
  and `root.squashfs` consistent with the carrier's `SHA256SUMS`.
- Normal boot uses a read-only SquashFS with a volatile root overlay.
  Writable carrier storage provides persistent `/root`. RAM boot copies
  the carrier contents into tmpfs, skipping only its top-level `lost+found`.
  See [Disk and runtime](README.md#disk-and-runtime) and
  [Boot from RAM](README.md#boot-from-ram).
- The root-only USB tools use the first registered Corvus node's local
  `gentoo-rescue:latest` placement. Preserve the flash warning and cancellable
  10-second countdown. The offline updater verifies checksums, replaces only
  missing or changed payloads and manifests, and installs the manifest last
  when it changes. Preserve persistent home, the carrier UUID, and the ESP.
  Use disposable media for destructive tests. See
  [Initial USB installation](README.md#initial-usb-installation) and
  [Offline payload updates](README.md#offline-payload-updates).

## Verification

- Run `make test` for local regressions and `make plan` for build-stage changes.
- For boot changes, run `make test-integration` with a published image that
  contains the change. The serial-console tests cover normal boot, checksum
  verification, and copy to RAM. See [Validation](README.md#validation).
- `make check` checks for published Corvus outputs.

- Run `make format` and `make check-python` for Python changes.
- Keep failed or interrupted builder VMs and their mounted cache generations
  available for diagnosis. Release process-local resources and restore caller
  settings as needed. Use the VM's main mount namespace.
