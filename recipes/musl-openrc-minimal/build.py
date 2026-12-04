"""Build a standalone Gentoo musl/OpenRC serial-console guest."""

import os
import shutil
import subprocess
import time
from pathlib import Path

from imgkiln.core import BuildContext, BuildManager, ImageRecipe
from imgkiln.gentoo import (
    BootloaderStage,
    CachedRepositoryStage,
    CachedWorkspaceStage,
    ChrootEnvironmentStage,
    FinalizeStage,
    GentooStage,
    KernelStage,
    NativeBuilderProfileStage,
    PackageInstallStage,
    Settings,
    link,
    remove,
    validate_disk,
    write,
)
from imgkiln.gentoo.disk import mount_image, partition_device
from imgkiln.portage import PortageBackend

NAME = "gentoo-musl-openrc-minimal"
ASSETS = Path("/run/musl-openrc-minimal-assets")
CHECKERS = ("fsck", "fsck.*", "e2fsck")


def copy_asset(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ASSETS / source, destination)


class MinimalDisk(GentooStage):
    requires = frozenset({"repository"})
    produces = frozenset({"disk"})

    def validate(self, context):
        validate_disk(self.settings.disk)
        for tool in ("wipefs", "sgdisk", "partprobe", "mkfs.vfat", "mkfs.ext2"):
            if not shutil.which(tool):
                raise ValueError(f"Missing disk tool: {tool}")

    def execute(self, context):
        disk = self.settings.disk
        self.command(context, "wipefs", "-a", str(disk))
        self.command(context, "sgdisk", "--zap-all", str(disk))
        self.command(
            context, "sgdisk",
            "-n", "1:0:+1M", "-t", "1:ef02",
            "-n", f"2:0:+{self.settings.esp_size_mib}M", "-t", "2:ef00",
            "-n", "3:0:0", "-t", "3:8300", str(disk),
        )
        self.command(context, "partprobe", str(disk))
        bios, esp, root = (partition_device(disk, index) for index in (1, 2, 3))
        for _ in range(60):
            if all(partition.exists() for partition in (bios, esp, root)):
                break
            time.sleep(1)
        else:
            raise RuntimeError(f"Partition devices did not appear for {disk}")
        self.command(context, "mkfs.vfat", "-F", "12", "-n", "CORVUS-EFI", str(esp))
        self.command(context, "mkfs.ext2", "-F", "-L", "corvus-root", str(root))
        mount_image(self, context, disk)


class MinimalPackages(PackageInstallStage):
    requires = frozenset({"disk", "interfaces"})

    def install_system(self, context):
        copy_asset("portage/package.use", Path("/etc/portage/package.use/corvus-minimal"))
        copy_asset("portage/busybox.config", Path("/etc/portage/savedconfig/sys-apps/busybox"))
        self.packages(context, (
            "sys-apps/baselayout", *self.settings.system_atoms, "sys-apps/util-linux",
        ))
        # Keep the image-specific BusyBox configuration out of the shared binpkg cache.
        self.command(
            context, "emerge", "--ignore-default-opts", "--usepkg=n", "--getbinpkg=n",
            "--buildpkg=n", "sys-apps/busybox", ROOT=str(context.root),
        )


class MinimalConfiguration(GentooStage):
    requires = frozenset({"kernel"})
    produces = frozenset({"configured"})

    def execute(self, context):
        root = context.root
        applets = subprocess.check_output(
            ["chroot", str(root), "/bin/busybox", "--list"], text=True
        ).splitlines()
        missing = {"ash", "getty", "grep", "md5sum"} - set(applets)
        if missing:
            raise RuntimeError(f"BusyBox applets missing: {sorted(missing)}")
        for name in applets:
            path = root / "usr/bin" / name
            if not path.exists() and not path.is_symlink():
                link(path, "busybox")
        link(root / "bin/sh", "busybox")
        self.chroot(context, "/bin/sh", "-ec", 'test "$((1 + 1))" = 2 && command -v md5sum')
        passwd = root / "etc/passwd"
        write(passwd, "".join(
            line.rsplit(":", 1)[0] + ":/bin/ash\n" if line.startswith("root:") else line
            for line in passwd.read_text().splitlines(keepends=True)
        ))
        shadow = root / "etc/shadow"
        lines = shadow.read_text().splitlines(keepends=True) if shadow.exists() else []
        root_shadow = (ASSETS / "root-shadow.fragment").read_text()
        write(shadow, "".join(line for line in lines if not line.startswith("root:")) + root_shadow)
        shadow.chmod(0o600)
        for relative in ("etc/fstab", "etc/inittab", "bin/serial-shell"):
            copy_asset(f"root/{relative}", root / relative)
        (root / "root").mkdir(mode=0o700, exist_ok=True)
        (root / "bin/serial-shell").chmod(0o755)
        for level, services in (
            ("sysinit", ("devfs", "sysfs")),
            ("boot", ()),
            ("default", ()),
            ("shutdown", ("killprocs", "mount-ro")),
        ):
            directory = root / "etc/runlevels" / level
            directory.mkdir(parents=True, exist_ok=True)
            for entry in directory.iterdir():
                if entry.is_symlink():
                    entry.unlink()
            for service in services:
                self.chroot(context, "/sbin/rc-update", "add", service, level)
        context.artifacts["configured"] = root


class MinimalBootloader(BootloaderStage):
    def execute(self, context):
        super().execute(context)
        config = context.artifacts["bootloader"]
        original = config.read_text()
        if original.count("rootfstype=ext4") != 1:
            raise RuntimeError("Unexpected Imgkiln GRUB root arguments")
        write(config, original.replace("rootfstype=ext4", "rootfstype=ext2 rw"))


class MinimalFinalize(FinalizeStage):
    def reset_identity(self, context):
        # The guest has no managed identities. Configuration locks root's password.
        pass

    def clean(self, context):
        backend = PortageBackend(context.runner, context.root)
        forbidden = (
            "app-shells/bash", 
            "sys-apps/portage", 
            "sys-devel/gcc", 
            "sys-devel/binutils",
            "sys-devel/make", 
            "dev-build/make", 
            "dev-util/pkgconf", 
            "llvm-core/clang", 
            "sys-fs/e2fsprogs",
            "sys-fs/dosfstools", 
            "net-misc/openssh", 
            "net-misc/dhcpcd",
            "app-emulation/cloud-init", 
            "app-emulation/qemu-guest-agent",
        )
        unexpected = [atom for atom in forbidden if backend.installed(atom)]
        if unexpected:
            raise RuntimeError(f"Unexpected guest packages: {unexpected}")
        root = context.root
        self.chroot(context, "/bin/busybox", "sh", "-ec",
                    "! /bin/busybox --list | /bin/busybox grep -Eq '^(e2fsck|fsck([.]|$))'")
        for pattern in CHECKERS:
            for path in (root / "usr/bin").glob(pattern):
                path.unlink()
        for service in ("fsck", "netmount"):
            (root / "etc/init.d" / service).unlink(missing_ok=True)
        super().clean(context)
        for relative in (
            "etc/portage", 
            "var/db/pkg", 
            "var/lib/portage", 
            "usr/include",
            "usr/src", 
            "usr/share/doc", 
            "usr/share/info", 
            "usr/share/man",
            # The guest's boot drivers and filesystem are built into the kernel.
            "usr/lib/modules",
        ):
            remove(root, relative)
        for path in (root / "usr/lib").rglob("*"):
            if path.suffix in (".a", ".la", ".pc"):
                path.unlink()
        for pattern in ("System.map-*", "config-*"):
            for path in (root / "boot").glob(pattern):
                path.unlink()


if __name__ == "__main__":
    settings = Settings(
        name=NAME, libc="musl", init="openrc",
        disk=Path(os.environ.get("TARGET_DISK", "/dev/vdb")),
        cache=Path(os.environ.get("IMAGE_CACHE", "/mnt/corvus-cache")),
        kernel_config=Path(os.environ.get("KERNEL_CONFIG", "/run/corvus-kernel-config")),
        esp_size_mib=1,
        use_binary=os.environ.get("USEPKG", "true") == "true",
        fetch_binary=os.environ.get("GETBINPKG", "true") == "true",
    )
    context = BuildContext(Path(os.environ.get("IMAGE_ROOT", "/mnt/sysroot")).resolve())
    recipe = ImageRecipe([stage(settings) for stage in (
        CachedWorkspaceStage, CachedRepositoryStage, NativeBuilderProfileStage,
        MinimalDisk, ChrootEnvironmentStage, MinimalPackages, KernelStage,
        MinimalConfiguration, MinimalBootloader, MinimalFinalize,
    )])
    manager = BuildManager()
    if os.environ.get("IMAGE_BUILD_PLAN") == "1":
        print("\n".join(manager.plan(recipe, context)))
    else:
        manager.run(recipe, context)
