"""Composable stages for native Gentoo image builds."""

from ._files import copy_asset, link, remove, write
from ._validation import validate_disk, validate_kernel
from .base import GentooStage
from .bootloader import BootloaderStage
from .disk import DiskStage, ExistingImageStage
from .finalize import FinalizeStage
from .kernel import KernelStage
from .mounts import ChrootEnvironmentStage
from .network import VdeNetworkConfigurationStage
from .openrc import OpenRCConfigurationStage
from .packages import (
    GlibcPackageInstallStage,
    MuslPackageInstallStage,
    PackageInstallStage,
)
from .postgresql import PostgreSQLInitializationStage
from .repository import CachedRepositoryStage, OverlayRepositoryStage, RepositoryStage
from .settings import Settings
from .systemd import SystemdConfigurationStage
from .workspace import CachedWorkspaceStage, NativeBuilderProfileStage, WorkspaceStage

__all__ = [
    "BootloaderStage",
    "CachedRepositoryStage",
    "CachedWorkspaceStage",
    "ChrootEnvironmentStage",
    "DiskStage",
    "ExistingImageStage",
    "FinalizeStage",
    "GentooStage",
    "GlibcPackageInstallStage",
    "KernelStage",
    "MuslPackageInstallStage",
    "NativeBuilderProfileStage",
    "OpenRCConfigurationStage",
    "OverlayRepositoryStage",
    "PackageInstallStage",
    "PostgreSQLInitializationStage",
    "RepositoryStage",
    "Settings",
    "SystemdConfigurationStage",
    "VdeNetworkConfigurationStage",
    "WorkspaceStage",
    "copy_asset",
    "link",
    "remove",
    "validate_disk",
    "validate_kernel",
    "write",
]
