"""Build a standalone Gentoo musl/OpenRC serial-console guest."""

import os
import shutil
import subprocess
import time
from pathlib import Path

from imgkiln.core import BuildContext, BuildManager, ImageRecipe
from imgkiln.gentoo import (
    BootloaderStage,
    ChrootEnvironmentStage,
    DeferredProfileWorkspaceStage,
    FinalizeStage,
    GentooStage,
    KernelStage,
    NativeBuilderProfileStage,
    PackageInstallStage,
    RepositoryStage,
    Settings,
    link,
    remove,
    validate_disk,
    write,
)
from imgkiln.gentoo.disk import mount_image, partition_device
from imgkiln.portage import PortageBackend, package_build_environment

NAME = "gentoo-musl-openrc-minimal"
ASSETS = Path("/run/musl-openrc-minimal-assets")


def copy_asset(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(ASSETS / source, destination)


class MinimalDisk(GentooStage):
    requires = frozenset({"repository"})
    produces = frozenset({"disk"})

    def validate(self, context):
        validate_disk(self.settings.disk)
        for tool in ("wipefs", "sgdisk", "partprobe", "mkfs.vfat", "mkfs.ext4"):
            if not shutil.which(tool):
                raise ValueError(f"Missing disk tool: {tool}")

    def execute(self, context):
        disk = self.settings.disk
        self.command(context, "wipefs", "-a", str(disk))
        self.command(context, "sgdisk", "--zap-all", str(disk))
        self.command(
            context,
            "sgdisk",
            "-n",
            "1:0:+1M",
            "-t",
            "1:ef02",
            "-n",
            f"2:0:+{self.settings.esp_size_mib}M",
            "-t",
            "2:ef00",
            "-n",
            "3:0:0",
            "-t",
            "3:8300",
            str(disk),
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
        self.command(context, "mkfs.ext4", "-F", "-L", "corvus-root", str(root))
        mount_image(self, context, disk)


class MinimalPackages(PackageInstallStage):
    requires = frozenset({"disk", "interfaces"})

    runtime_atoms = (
        "virtual/udev",
        "sys-apps/kmod",
        "net-dns/cares-tools",
        "sys-apps/coreutils",
        "sys-apps/findutils",
        "sys-apps/grep",
        "sys-apps/sed",
        "sys-apps/gawk",
        "app-alternatives/awk",
        "sys-apps/kbd",
        "sys-apps/shadow",
        "sys-process/procps",
        "sys-apps/iproute2",
        "net-misc/dhcpcd",
        "net-misc/openssh",
        "net-misc/socat",
        "app-admin/sysklogd",
        "app-misc/ca-certificates",
        "app-emulation/qemu-guest-agent",
        "sys-fs/dosfstools",
        "app-admin/doas",
        "app-crypt/tpm2-tools",
        "app-crypt/tpm2-tss",
        "sys-power/acpid",
        "sys-apps/diffutils",
        "sys-apps/pciutils",
        "sys-apps/lshw",
        "sys-boot/efibootmgr",
        "net-misc/iputils",
    )

    def install_system(self, context):
        copy_asset(
            "portage/package.use", Path("/etc/portage/package.use/corvus-minimal")
        )
        copy_asset(
            "portage/package.accept_keywords",
            Path("/etc/portage/package.accept_keywords/corvus-minimal"),
        )
        copy_asset(
            "portage/busybox.config", Path("/etc/portage/savedconfig/sys-apps/busybox")
        )
        self.packages(
            context,
            (
                "sys-apps/baselayout",
                *self.settings.system_atoms,
                "sys-apps/util-linux",
                "sys-fs/e2fsprogs",
                *self.runtime_atoms,
            ),
        )
        # Keep the image-specific BusyBox configuration out of the shared binpkg cache.
        self.command(
            context,
            "emerge",
            "--ignore-default-opts",
            "--jobs=1",
            "--usepkg=n",
            "--getbinpkg=n",
            "--buildpkg=n",
            "sys-apps/busybox",
            ROOT=str(context.root),
            **package_build_environment(),
        )

        for library in ("libstdc++.so.6", "libgcc_s.so.1"):
            source = Path(
                subprocess.check_output(
                    ["gcc", f"-print-file-name={library}"], text=True
                ).strip()
            )
            if not source.is_file():
                raise ValueError(f"Native compiler runtime is missing: {library}")
            destination = context.root / "usr/lib" / library
            shutil.copyfile(source, destination)
            destination.chmod(0o755)

    def verify(self, context):
        super().verify(context)
        backend = PortageBackend(context.runner, context.root)
        missing = [atom for atom in self.runtime_atoms if not backend.installed(atom)]
        if missing:
            raise RuntimeError(f"Missing runtime packages: {missing}")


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
        self.chroot(
            context, "/bin/sh", "-ec", 'test "$((1 + 1))" = 2 && command -v md5sum'
        )
        self.chroot_string(context, "/usr/sbin/lshw -version")
        self.chroot(
            context,
            "/bin/sh",
            "-ec",
            'test "$(readlink /bin/sh)" = busybox && command -v nslookup',
        )

        passwd = root / "etc/passwd"
        write(
            passwd,
            "".join(
                line.rsplit(":", 1)[0] + ":/bin/ash\n"
                if line.startswith("root:")
                else line
                for line in passwd.read_text().splitlines(keepends=True)
            ),
        )
        for relative in ("etc/fstab", "etc/inittab"):
            copy_asset(f"root/{relative}", root / relative)
        (root / "root").mkdir(mode=0o700, exist_ok=True)
        (root / "etc/acpi/events/default").unlink(missing_ok=True)
        (root / "etc/resolv.conf").unlink(missing_ok=True)
        for relative, mode in (
            ("etc/hosts", 0o644),
            ("etc/env.d/02locale", 0o644),
            ("etc/locale.conf", 0o644),
            ("etc/env.d/00timezone", 0o644),
            ("etc/resolv.conf", 0o644),
            ("etc/init.d/vsock-sshd", 0o755),
            ("etc/profile.d/runtime-path.sh", 0o644),
            ("etc/dhcpcd.conf", 0o644),
            ("etc/conf.d/dhcpcd", 0o644),
            ("etc/acpi/events/corvus-power-button", 0o644),
            ("etc/acpi/actions/corvus-power-button.sh", 0o755),
        ):
            copy_asset(f"root/{relative}", root / relative)
            (root / relative).chmod(mode)
        (root / "var/log").mkdir(parents=True, exist_ok=True)
        for relative in (
            "etc/rc.conf",
            "etc/conf.d/qemu-guest-agent",
            "etc/conf.d/sysklogd",
        ):
            with (root / relative).open("a") as stream:
                stream.write((ASSETS / "fragments" / relative).read_text())
        clock = root / "etc/conf.d/hwclock"
        write(
            clock,
            "\n".join(
                line
                for line in clock.read_text().splitlines()
                if not line.lstrip(" #\t").startswith("clock_hctosys=")
            )
            + (ASSETS / "fragments/etc/conf.d/hwclock").read_text(),
        )
        ssh = root / "etc/ssh/sshd_config"
        write(
            ssh,
            (ASSETS / "fragments/etc/ssh/sshd_config").read_text() + ssh.read_text(),
        )
        for level, services in (
            ("sysinit", ("devfs", "sysfs", "dmesg", "udev", "udev-trigger")),
            (
                "boot",
                (
                    "hwclock",
                    "modules",
                    "sysctl",
                    "fsck",
                    "hostname",
                    "bootmisc",
                    "root",
                    "loopback",
                    "localmount",
                    "sysklogd",
                ),
            ),
            ("default", ("dhcpcd", "sshd", "vsock-sshd", "qemu-guest-agent", "acpid")),
            ("shutdown", ("savecache", "killprocs", "mount-ro")),
        ):
            directory = root / "etc/runlevels" / level
            directory.mkdir(parents=True, exist_ok=True)
            for entry in directory.iterdir():
                if entry.is_symlink():
                    entry.unlink()
            for service in services:
                self.command(
                    context,
                    "chroot",
                    str(root),
                    "rc-update",
                    "add",
                    str(service),
                    str(level),
                )
        context.artifacts["configured"] = root


class MinimalBootloader(BootloaderStage):
    def get_kernel_args(self):
        return "root=/dev/vda3 rootfstype=ext4 ro net.ifnames=0 console=tty0 console=ttyS0,115200n8"


class MinimalFinalize(FinalizeStage):
    requires = FinalizeStage.requires | {"configured"}

    def reset_identity(self, context):
        super().reset_identity(context)
        shadow = context.root / "etc/shadow"
        lines = shadow.read_text().splitlines(keepends=True)
        # An invalid password hash permits SSH keys without a usable password.
        # Leave the last password change blank to avoid a forced password change.
        root_shadow = (ASSETS / "root-shadow.fragment").read_text()
        write(
            shadow,
            "".join(line for line in lines if not line.startswith("root:"))
            + root_shadow,
        )
        shadow.chmod(0o600)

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
            "app-emulation/cloud-init",
            "sys-libs/glibc",
            "sys-apps/systemd",
            "app-admin/sudo",
            "dev-lang/python",
            "dev-lang/rust",
            "dev-lang/rust-bin",
            "dev-lang/go",
        )
        unexpected = [atom for atom in forbidden if backend.installed(atom)]
        if unexpected:
            raise RuntimeError(f"Unexpected guest packages: {unexpected}")
        root = context.root
        (root / "etc/init.d/netmount").unlink(missing_ok=True)
        super().clean(context)
        for relative in (
            "var/lib/portage",
            "etc/portage",
            "var/db/pkg",
            "usr/include",
            "usr/src",
            "usr/share/doc",
            "usr/share/info",
            "usr/share/man",
        ):
            remove(root, relative)
        for directory in ("usr/lib", "usr/lib64"):
            for path in (root / directory).rglob("*"):
                if path.is_file() and path.suffix in (".a", ".la", ".pc"):
                    path.unlink()
        for directory in ("usr/share/locale", "usr/lib/locale"):
            for path in (root / directory).glob("*"):
                if path.name not in (
                    "en",
                    "C",
                    "C.utf8",
                    "C.UTF-8",
                ) and not path.name.startswith(("en_", "en@")):
                    remove(root, str(path.relative_to(root)))
        for pattern in ("System.map-*", "config-*"):
            for path in (root / "boot").glob(pattern):
                path.unlink()


if __name__ == "__main__":
    settings = Settings(
        name=NAME,
        libc="musl",
        init="openrc",
        disk=Path(os.environ.get("TARGET_DISK", "/dev/vdb")),
        cache=Path(os.environ.get("IMAGE_CACHE", "/mnt/corvus-cache")),
        kernel_config=Path(
            os.environ.get("KERNEL_CONFIG", "/run/corvus-kernel-config")
        ),
        esp_size_mib=1,
        use_binary=os.environ.get("USEPKG", "true") == "true",
        fetch_binary=os.environ.get("GETBINPKG", "true") == "true",
    )
    context = BuildContext(Path(os.environ.get("IMAGE_ROOT", "/mnt/sysroot")).resolve())
    recipe = ImageRecipe(
        [
            stage(settings)
            for stage in (
                DeferredProfileWorkspaceStage,
                RepositoryStage,
                NativeBuilderProfileStage,
                MinimalDisk,
                ChrootEnvironmentStage,
                MinimalPackages,
                KernelStage,
                MinimalConfiguration,
                MinimalBootloader,
                MinimalFinalize,
            )
        ]
    )
    manager = BuildManager()
    if os.environ.get("IMAGE_BUILD_PLAN") == "1":
        print("\n".join(manager.plan(recipe, context)))
    else:
        manager.run(recipe, context)
