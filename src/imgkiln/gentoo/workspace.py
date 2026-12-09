"""Validate the builder and prepare shared caches."""

import fcntl
import importlib
import json
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import TypedDict

from ..core import BuildContext
from ..portage import PortageBackend
from ._validation import validate_disk
from .base import GentooStage
from .settings import Settings


class _BlockDevice(TypedDict, total=False):
    mountpoints: list[str | None] | None
    children: list["_BlockDevice"]


def validate_native_profile(context: BuildContext, settings: Settings) -> None:
    profile = Path("/etc/portage/make.profile").resolve()
    expected = "musl" if settings.libc == "musl" else "no-multilib/systemd"
    if expected not in str(profile):
        raise ValueError(f"Builder must use native amd64 {expected} profile")
    backend = PortageBackend(context.runner, Path("/"))
    if not all(backend.installed(atom) for atom in settings.system_atoms):
        raise ValueError("Builder libc/init does not match recipe")


class WorkspaceStage(GentooStage):
    """Validate the native builder and target disk, then prepare and lock caches.

    Mount the corvus-cache virtiofs share when needed and register its cleanup.
    """

    defer_native_validation = False
    scratch_directory = "/var/tmp"

    produces = frozenset({"workspace"})

    def validate(self, context: BuildContext) -> None:
        validate_disk(self.settings.disk)
        if os.geteuid() != 0:
            raise ValueError("Run inside a disposable Gentoo builder VM as root")
        importlib.import_module("portage")
        if os.uname().machine != "x86_64":
            raise ValueError("Builder must use amd64")
        if not self.defer_native_validation:
            validate_native_profile(context, self.settings)
        if self.settings.libc == "musl" and not shutil.which("glib-compile-schemas"):
            raise ValueError("Missing native installation hook: glib-compile-schemas")
        if context.root == Path("/") or context.root.is_symlink():
            raise ValueError("Target root must be a separate directory")
        if context.root.exists() and any(context.root.iterdir()):
            raise ValueError("Target mount directory must be empty")
        for tool in (
            "mount",
            "umount",
            "grub-install",
            "make",
            "gcc",
            "gemato",
            "gpg",
            "gpgconf",
            "getuto",
            "emerge",
            "emerge-webrsync",
            "portageq",
        ):
            if not shutil.which(tool):
                raise ValueError(f"Missing prerequisite: {tool}")
        disk = self.settings.disk.resolve()
        if not stat.S_ISBLK(disk.stat().st_mode):
            raise ValueError("Target disk must be a block device")
        # Reject every disk with a mounted filesystem, including the builder root.
        tree = json.loads(
            subprocess.check_output(
                ["lsblk", "--json", "--output", "PATH,MOUNTPOINTS", str(disk)],
                text=True,
            )
        )

        def mounted(device: _BlockDevice) -> bool:
            return any(device.get("mountpoints") or []) or any(
                mounted(child) for child in device.get("children", [])
            )

        if any(mounted(device) for device in tree["blockdevices"]):
            raise ValueError("Target disk or a descendant is mounted")

    def execute(self, context: BuildContext) -> None:
        # Provisioning transports may inherit umask 077. Directories created
        # before package merges must still be traversable by runtime users.
        previous_umask = os.umask(0o022)

        def restore_umask() -> None:
            os.umask(previous_umask)

        context.own(restore_umask, preserve_on_failure=False)
        if shutil.which("cloud-init"):
            try:
                self.command_string(context, "cloud-init status --wait")
            except subprocess.CalledProcessError as error:
                # cloud-init uses 2 for completed initialization with recoverable
                # warnings. Fatal initialization errors must still stop the build.
                if error.returncode != 2:
                    raise
                print("cloud-init completed with recoverable warnings", flush=True)
        context.root.mkdir(parents=True, exist_ok=True)
        if not self.settings.cache.is_mount():
            self.settings.cache.mkdir(parents=True, exist_ok=True)
            self.command(
                context,
                "mount",
                "-t",
                "virtiofs",
                "corvus-cache",
                str(self.settings.cache),
            )
            context.own(
                lambda: self.command(context, "umount", str(self.settings.cache)),
            )
        for relative in (
            "distfiles",
            f"packages/{self.settings.variant}",
            f"binhost/{self.settings.variant}",
            f"kernels/{self.settings.libc}-{self.settings.init}",
        ):
            (self.settings.cache / relative).mkdir(parents=True, exist_ok=True)
        lock = (self.settings.cache / "python-build.lock").open("a")
        fcntl.flock(lock, fcntl.LOCK_EX)
        context.own(lock.close, preserve_on_failure=False)
        scratch = Path(
            tempfile.mkdtemp(prefix="corvus-python-", dir=self.scratch_directory)
        )
        scratch.chmod(0o755)
        context.own(lambda: shutil.rmtree(scratch))
        context.artifacts["scratch"] = scratch
        context.artifacts["workspace"] = self.settings.cache


class CachedWorkspaceStage(WorkspaceStage):
    """Run workspace preflight before the native profile is mounted."""

    defer_native_validation = True


class NativeBuilderProfileStage(GentooStage):
    """Validate the native builder after the cached repository is mounted."""

    requires = frozenset({"cached-repository"})

    def execute(self, context: BuildContext) -> None:
        validate_native_profile(context, self.settings)
