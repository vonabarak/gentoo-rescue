# Imgkiln image builder

Imported from Imgkiln commit `92925c28eaddb7789807a48f17c4179cc2db68d0`.
See the [BSD-3-Clause notice](../src/imgkiln/LICENSE).

[`imgkiln`](../src/imgkiln/) is a reusable Python
library for building disk images from composable stages. Common work such as
partitioning, package installation, kernel compilation, and bootloader setup
lives in the library. Each image flavor owns a Python script that chooses its
packages, settings, and stage order. The package has no CLI or `main()` function.

The current implementation builds native amd64 Gentoo glibc/systemd and
musl/OpenRC images inside disposable Gentoo builder VMs. It uses Portage's Python
API for package queries and isolated `emerge` subprocesses for installation.
It does not use Catalyst.

## Architecture

The implementation separates execution, Portage access, and Gentoo stages:

| Module | Responsibility |
|---|---|
| [`core.py`](../src/imgkiln/core.py) | Stage contract, ordered recipes, execution, shared artifacts, subprocesses, and resource cleanup |
| [`portage.py`](../src/imgkiln/portage.py) | Installed-package queries, metadata, and package installation requests |
| [`gentoo/`](../src/imgkiln/gentoo/) | Native builder validation and concrete Gentoo image stages |

The Gentoo package exports its core stage classes through
[`gentoo/__init__.py`](../src/imgkiln/gentoo/__init__.py), so flavor
scripts can import them from `imgkiln.gentoo`. Its implementation is
split by responsibility:

| Module | Responsibility |
|---|---|
| [`settings.py`](../src/imgkiln/gentoo/settings.py) | Native flavor and build settings |
| [`base.py`](../src/imgkiln/gentoo/base.py) | Shared Gentoo stage operations |
| [`workspace.py`](../src/imgkiln/gentoo/workspace.py) | Builder validation, cache mounts, and locking |
| [`repository.py`](../src/imgkiln/gentoo/repository.py) | Signed Portage repositories and synchronization |
| [`disk.py`](../src/imgkiln/gentoo/disk.py) | Target partitioning, formatting, and mounts |
| [`mounts.py`](../src/imgkiln/gentoo/mounts.py) | Owned mount groups and private target runtime interfaces |
| [`packages.py`](../src/imgkiln/gentoo/packages.py) | Common package stage and glibc/musl bootstraps |
| [`kernel.py`](../src/imgkiln/gentoo/kernel.py) | Kernel builds and caching |
| [`systemd.py`](../src/imgkiln/gentoo/systemd.py) | glibc/systemd image configuration |
| [`openrc.py`](../src/imgkiln/gentoo/openrc.py) | musl/OpenRC image configuration |
| [`bootloader.py`](../src/imgkiln/gentoo/bootloader.py) | BIOS and UEFI GRUB installation |
| [`builders.py`](../src/imgkiln/gentoo/builders.py) | Reusable glibc builder preparation and verified musl stage3 bootstrap |
| [`cloudinit.py`](../src/imgkiln/gentoo/cloudinit.py) | Cloud-init configuration on existing headless images |
| [`finalize.py`](../src/imgkiln/gentoo/finalize.py) | Identity removal and image cleanup |

The exported file-writing, symlink, and guarded removal helpers live in
[`_files.py`](../src/imgkiln/gentoo/_files.py).

`BuildContext` carries the target root, `CommandRunner`, an artifact dictionary,
and owned resource callbacks. `ImageRecipe` holds stage instances in execution
order. `BuildManager.plan()` checks that earlier stages declare every required
artifact and returns the stage names. Planning checks ordering only; it does
not run stage validation or inspect disks.

`BuildManager.run()` checks the plan, calls every stage's `validate()` before
executing any stage, then runs `execute()` and `verify()` for each stage in order.
The default verification checks that declared outputs exist in
`context.artifacts`. Package installation also verifies the installed atoms.
The manager does not sort stages, resume builds, or persist artifact state.
An artifact is an in-memory value, such as a path or kernel filename, shared
between stages; it is separate from the disk image produced by the recipe.

`WorkspaceStage` uses umask `022` during execution so newly created runtime
directories remain accessible to non-root users even when the provisioning
transport starts with umask `077`. Cleanup restores the caller's original umask.

Resources registered through `context.own()` are released in reverse order.
Successful builds release guest resources before publication. Failed and
interrupted builds keep their mounts and files for inspection. Mounts stay in
the builder VM's main mount namespace. Only process-local state, such as the
shared cache lock and the caller's umask, is released or restored on failure.
`CommandRunner` terminates timed-out or interrupted command groups.

Repository refreshes switch the current cache pointer only after the new tree
is ready. Earlier generations remain available to retained build VMs that may
still have them mounted. Remove old generations explicitly after those VMs
are gone.

## Gentoo stages

A headless recipe can use this sequence with the package and configuration
stages for its flavor.

| Stage | Output artifact | Work |
|---|---|---|
| `WorkspaceStage` | `workspace` | Validate root privileges, native profile, tools, and unused target disk; mount and lock the shared cache |
| `RepositoryStage` | `repository` | Mount the host Gentoo tree read-only, configure Portage, and initialize binary package trust |
| `DiskStage` | `disk` | Partition, format, and mount the target disk |
| `ChrootEnvironmentStage` | `interfaces` | Mount target runtime interfaces and package inputs without sharing the builder's `/run` |
| `GlibcPackageInstallStage` or `MuslPackageInstallStage` | `system` | Bootstrap the base system, install flavor atoms, and write target Portage configuration |
| `KernelStage` | `kernel` | Reuse or build the kernel and modules |
| `SystemdConfigurationStage` or `OpenRCConfigurationStage` | `configured` | Configure filesystems, locale, networking, and boot services |
| `BootloaderStage` | `bootloader` | Install BIOS and UEFI GRUB |
| `FinalizeStage` | `image` | Remove identities and residue, lock root, and record metadata |

The full dependency chain is:

```text
workspace -> repository -> disk -> interfaces -> system -> kernel -> configured -> bootloader -> image
```

`DiskStage` destroys the target disk's contents and creates GPT partitions for
BIOS boot, a FAT EFI system partition, and an ext4 root. It mounts the root at
`context.root` and the EFI partition below `boot/efi`.

`PackageInstallStage` is an abstract base that creates a merged `/usr` layout,
installs a subclass's `atoms` tuple, retains the builder profile in the target's
Portage configuration, and verifies installed packages. Its concrete subclasses
implement the `install_system()` hook: `GlibcPackageInstallStage` bootstraps
glibc/systemd with temporary package USE overrides needed for an empty target
root; `MuslPackageInstallStage` bootstraps native musl/OpenRC system packages.

`KernelStage` installs kernel sources into the builder, compiles using the
provided configuration, and installs the kernel and modules into the target.
Its optional `cache_prefix` constructor argument changes the archive filename
prefix from `corvus-vm` while retaining the source revision and configuration digest.
`SystemdConfigurationStage` configures glibc locales and systemd networking,
DNS, SSH, QGA, and serial login. `OpenRCConfigurationStage` configures the
corresponding OpenRC services, dhcpcd, logging, C.UTF-8, and VSOCK forwarding to SSH.

`BootloaderStage` installs BIOS and removable UEFI GRUB. Its kernel entry expects
the runtime root at `/dev/vda3`, so the image must be the first virtio disk.
The kernel configuration must support that boot path without an initramfs.
`FinalizeStage` removes SSH host keys, clears machine identity and build residue,
locks root's password, records `/etc/corvus-image-info`, and flushes writes.
The manager then unmounts owned filesystems.

`PortageBackend` imports Portage lazily, allowing planning on a non-Gentoo host.
It queries installed-package databases and metadata through the Python API,
validates requested atoms, and delegates installation to `emerge` with the
requested `ROOT`. `InstallRequest` specifies atoms, root, and binary package
preferences. Installation invalidates cached query trees even on failure.
Dependency resolution, hooks, compilation, and merges remain owned by `emerge`.

The Corvus build node supplies the Gentoo repository through a read-only
virtiofs share. The repository stage validates its metadata before package
installation. The node operator is responsible for updating the tree.

Distfiles are shared across flavors; package
caches and binhosts are separated by Portage variant. Kernel archives live under
`kernels/` and are shared across flavors. Archive filenames use
`<prefix>-<source-version>-<config-sha256>.tar.gz`, with the revision included in
the source version. New builds populate the shared directory on cache misses.
Older builds can still use archives under `kernels/<libc>-<init>/`.
A shared `python-build.lock` serializes Python builds using the same cache.

## Use the library from a flavor script

Install Imgkiln in the Python environment that bundles the recipe. In the
builder VM, the archive supplies Imgkiln and Gentoo supplies Portage and
native tools. This minimal recipe shows the glibc composition interface.

```python
from pathlib import Path

from imgkiln.core import BuildContext, BuildManager, ImageRecipe
from imgkiln.gentoo import (
    BootloaderStage,
    ChrootEnvironmentStage,
    DiskStage,
    FinalizeStage,
    GlibcPackageInstallStage,
    KernelStage,
    RepositoryStage,
    Settings,
    SystemdConfigurationStage,
    WorkspaceStage,
)


class ServerPackages(GlibcPackageInstallStage):
    """Install the base system and packages for a small server flavor."""

    atoms = ("net-misc/openssh", "app-emulation/qemu-guest-agent")


settings = Settings(
    name="my-gentoo-server",
    disk=Path("/dev/vdb"),
    cache=Path("/mnt/image-cache"),
    kernel_config=Path("/run/image-kernel-config"),
)
context = BuildContext(root=Path("/mnt/sysroot").resolve())
recipe = ImageRecipe(
    stages=[
        stage(settings)
        for stage in (
            WorkspaceStage,
            RepositoryStage,
            DiskStage,
            ChrootEnvironmentStage,
            ServerPackages,
            KernelStage,
            SystemdConfigurationStage,
            BootloaderStage,
            FinalizeStage,
        )
    ]
)
manager = BuildManager()
print("\n".join(manager.plan(recipe, context)))
# Execute only as root inside the disposable native Gentoo builder VM:
# manager.run(recipe, context)
```

For musl, use `Settings(libc="musl", init="openrc", ...)`, subclass
`MuslPackageInstallStage`, and substitute `OpenRCConfigurationStage`.
The VM must match the flavor: amd64 musl/OpenRC or amd64 no-multilib systemd/glibc.
This is a native build, not a cross-compilation interface. Execution changes
builder Portage configuration and erases the selected target disk, so it belongs
inside the disposable VM. The mount directory must initially be empty, and the
target disk and its descendants must have no mounted filesystems.

## Extend a recipe

Subclass `Stage` for generic work or `GentooStage` for access to `settings`,
`command()`, and `packages()`. Declare `requires` and `produces`, implement
`execute(context)`, and publish each declared output in `context.artifacts`.
Put prerequisite checks in `validate()` that do not depend on outputs from
earlier stages, since all validation runs before execution. Override `verify()`
for stronger output checks and call `super().verify(context)` to retain the
artifact check. Register owned resources as soon as they are acquired.

`command(context, *argv)` and `chroot(context, *argv, input=None)` accept
separate arguments, preserving spaces without quotation. Prefer these for
paths, argument sequences and nested option strings. `command_string()` and
`chroot_string()` accept a single terminal-style string, parsed with
`shlex.split`, for fixed commands and validated identifiers. Neither invokes a
shell. For example:

```python
self.command(context, "fstrim", str(context.root))
self.command_string(context, f"wipefs -a {disk}")
```

Disk names must be direct `/dev/<name>` paths containing only ASCII letters,
digits, dots, underscores, plus signs and hyphens, starting with a letter or
digit. Nested aliases are not supported. Kernel identifiers are validated
before constructing artifact paths. Arbitrary filesystem paths may contain
spaces; pass them as separate arguments instead of restricting their names.

Environment overrides remain keyword arguments to `command()`; `chroot()`
accepts optional `input=bytes` for stdin.

For example, insert this stage between configuration and bootloader installation:

```python
from imgkiln.core import BuildContext
from imgkiln.gentoo import GentooStage


class SiteConfiguration(GentooStage):
    """Add a site-specific issue banner after the base configuration."""

    requires = frozenset({"configured"})
    produces = frozenset({"site-configured"})

    def execute(self, context: BuildContext) -> None:
        banner = context.root / "etc/issue"
        banner.write_text("Managed Gentoo server\n")
        context.artifacts["site-configured"] = banner
```

Explicit stage order determines execution. If a later custom stage must depend
on this output, declare `site-configured` in that stage's `requires`.
Subclass the abstract `PackageInstallStage` and implement `install_system()` for
a new bootstrap. To extend an existing bootstrap, subclass
`GlibcPackageInstallStage` or `MuslPackageInstallStage` and call its implementation
before adding behavior.

### Gentoo extension points

- `Settings.esp_size_mib` defaults to 512; `kernel_args` defaults to an empty
  tuple of literal tokens. Overlay recipes can set `kernel_config=None` because
  only `KernelStage` requires a source configuration.
- `Mounts` owns successful mount acquisitions and releases them in reverse order.
  `ChrootEnvironmentStage` never binds the builder's `/run`; target commands do
  not access its init-system sockets. Build scratch stays on the helper disk.
- `GentooStage.chroot()` runs individual commands with builder Portage variables
  removed. It accepts stdin bytes for SQL and password configuration, using the
  same timeout and process-group handling as other commands.
- `InstallRequest` supports `noreplace`, `usepkg_exclude`, `reinstall_atoms` and
  a helper `tmpdir`. Package queries still use Portage's Python API; installs
  still run through isolated `emerge` subprocesses.
- `PackageInstallStage.configure_portage()` copies package policy and normalizes
  target cache locations. Overlay subclasses can call it without bootstrapping.
- `FinalizeStage.reset_identity()`, `clean()` and `metadata()` are customization
  hooks. Finalization retires chroot mounts before cleanup; deletion rejects
  symlink ancestors and mounted subtrees so shared cache contents survive.
  `write`, `link` and `remove` are available from the Gentoo package for flavor
  scripts.

- `OverlayRepositoryStage` accepts a recipe asset root, relative Portage
  configuration paths, and ordered overlay names. It installs the policy in the
  builder before mounting the host Gentoo tree, then syncs the named overlays.
- `PostgreSQLInitializationStage` accepts a Gentoo slot, an in-image binary
  directory, a builder-side SQL file, and the database name to publish as an
  artifact. Run it after installing PostgreSQL and preparing the chroot interfaces.
- `VdeNetworkConfigurationStage` accepts a recipe asset root, relative config
  paths, and systemd unit names. `copy_asset` is also available for recipe stages
  that copy individual files into the target.

## Bundle a recipe

Run this from the Gentoo Rescue checkout with paths to the recipe and archive.

```sh
python3 -I -S src/imgkiln/bundle.py path/to/build.py path/to/build.pyz
```

Bundle creation is deterministic for identical source files. Complete image
builds also depend on repository state, packages, and build timestamps.
Use `--include-module filename.py` for each sibling Python module the recipe
imports. These modules are included only in the bundle that names them.
