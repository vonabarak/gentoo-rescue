"""Exercise the real GRUB menu and guest shell through Corvus."""

import asyncio
import os
from contextlib import asynccontextmanager

import capnp
import pytest

from tests.boot_support import Console, image_vm

MEDIA = "/run/initramfs/rescue-media"
LOWER = "/run/initramfs/rescue-lower"
MENU = b"Gentoo rescue (copy to RAM)"


@asynccontextmanager
async def boot(vm, downs):
    await vm.start(wait=True)
    try:
        stream = await vm.serial_console()
        try:
            console = Console(stream)
            await console.wait_for(MENU)
            await asyncio.sleep(0.4)
            for _ in range(downs):
                await stream.write(b"\x1b[B")
                await asyncio.sleep(0.35)
            await stream.write(b"\r")
            if downs == 1:
                await console.wait_for(b"Checking boot files against SHA256SUMS...")
            await console.wait_for(b"~ # ")
            await console.command("test -d /sys/firmware/efi")
            yield console
        finally:
            await stream.close()
    finally:
        await vm.stop(wait=True, timeout_sec=45)


@pytest.mark.integration
@pytest.mark.parametrize("downs", [0, 1, 2], ids=["normal", "checksum", "copy-to-ram"])
def test_rescue_boot(downs):
    asyncio.run(capnp.run(check_boot(downs)))


async def check_boot(downs):
    image = os.environ.get("RESCUE_IMAGE", "gentoo-rescue:candidate")
    async with image_vm(image, True, interface="scsi", guestAgent=False) as vm:
        await check_vm(vm, downs)


async def check_vm(vm, downs):
    if downs == 2:
        async with boot(vm, 0) as console:
            await console.command(
                "test -d /root/lost+found && echo rescue-marker > /root/.boot-test && sync"
            )
    async with boot(vm, downs) as console:
        await console.command(
            'test "$(id -u)" = 0 && '
            'test "$(findmnt -rn -o FSTYPE,VFS-OPTIONS -M / | cut -d, -f1)" = "overlay rw" && '
            f'test "$(findmnt -rn -o FSTYPE,VFS-OPTIONS -M {LOWER} | cut -d, -f1)" = "squashfs ro"'
        )
        await console.command(
            "test -s /root/packages.txt && grep -q '^Build datetime: .*Z$' /root/packages.txt"
        )
        if downs < 2:
            assert b"Boot file verification failed." not in console.output
            await console.command(
                'test "$(findmnt -n -o FSTYPE -M /root)" = ext4 && '
                "touch /root/.boot-write-test"
            )
            await console.command(
                "test -x /usr/local/sbin/rescue-update && "
                "! rescue-update --yes > /tmp/update-error 2>&1 && "
                "grep -Fq 'Boot using Gentoo rescue (copy to RAM)' /tmp/update-error"
            )
            if downs == 0:
                await check_rescue_chroot(console)
        else:
            await console.command(
                "grep -qw 'corvus.rescue.ram=1' /proc/cmdline && "
                f'test "$(findmnt -n -o FSTYPE -M {MEDIA})" = tmpfs && '
                'test "$(findmnt -n -o FSTYPE -M /root)" = tmpfs && '
                'test "$(cat /root/.boot-test)" = rescue-marker && '
                f"test ! -e /root/lost+found && test ! -e {MEDIA}/lost+found && "
                'carrier=$(blkid -L rescue-data) && test -b "$carrier" && '
                '! findmnt -n -S "$carrier" && '
                f"test -s {MEDIA}/vmlinuz && test -s {MEDIA}/initramfs.img && "
                f"test -s {MEDIA}/root.squashfs && test -s {MEDIA}/SHA256SUMS && "
                "touch /root/.boot-write-test"
            )
            await check_ram_update(console)


async def check_rescue_chroot(console):
    await console.command(
        (
            "set -e\n"
            "work=$(mktemp -d)\n"
            "loop=\n"
            "cleanup_chroot_test() {\n"
            "    if mountpoint -q /mnt/gentoo; then umount /mnt/gentoo; fi\n"
            '    if [ -n "$loop" ]; then losetup -d "$loop"; fi\n'
            '    rm -rf "$work"\n'
            "}\n"
            "trap cleanup_chroot_test EXIT\n"
            'truncate -s 64M "$work/root.img"\n'
            'loop=$(losetup --find --show "$work/root.img")\n'
            'mkfs.ext4 -q "$loop"\n'
            "mkdir -p /mnt/gentoo\n"
            'mount "$loop" /mnt/gentoo\n'
            "mkdir /mnt/gentoo/{proc,sys,dev,root}\n"
            "ldd /bin/bash | awk '{for (i=1; i<=NF; i++) if ($i ~ /^\\//) print $i}' > \"$work/libs\"\n"
            "cp -L --parents /bin/bash /mnt/gentoo\n"
            'while read -r lib; do cp -L --parents "$lib" /mnt/gentoo; done < "$work/libs"\n'
            "printf 'chroot fixture\\n' > /mnt/gentoo/marker\n"
            "check='[[ -f /marker && -r /proc/self/status && -d /sys/class && -c /dev/pts/ptmx ]]'\n"
            "printf '%s\\n' \"$check\" | rescue-chroot\n"
            "mountpoint -q /mnt/gentoo\n"
            "for dir in proc sys dev; do\n"
            '    if mountpoint -q "/mnt/gentoo/$dir"; then exit 1; fi\n'
            "done\n"
            "umount /mnt/gentoo\n"
            'printf \'%s\\n\' "$check" | rescue-chroot "$loop"\n'
            "if mountpoint -q /mnt/gentoo; then exit 1; fi"
        ),
        timeout=60,
    )


async def check_ram_update(console):
    await console.command(
        "carrier=$(blkid -L rescue-data) && mkdir -p /tmp/update-carrier && "
        'mount "$carrier" /tmp/update-carrier && '
        "rm /tmp/update-carrier/vmlinuz /tmp/update-carrier/SHA256SUMS "
        "/tmp/update-carrier/packages.txt && "
        "umount /tmp/update-carrier"
    )
    # Serve the RAM-boot files as a fixture while exercising actual disk mounts.
    await console.command(
        f"export UPDATE_FIXTURE={MEDIA}; "
        "curl() { local name=${!#} out head=0; name=${name##*/}; "
        'while (( $# )); do case "$1" in '
        "--output) shift; out=$1 ;; --head) head=1 ;; esac; shift; done; "
        'if (( head )); then printf "Content-Length: %s\\r\\n" '
        '"$(stat -c %s "$UPDATE_FIXTURE/$name")" > "$out"; '
        'else cp "$UPDATE_FIXTURE/$name" "$out"; fi && printf "200 0 0.01"; }; '
        "export -f curl; rescue-update --yes",
        timeout=120,
    )
    await console.command(
        'carrier=$(blkid -L rescue-data) && ! findmnt -n -S "$carrier" && '
        'mount -o ro "$carrier" /tmp/update-carrier && '
        f"cmp {MEDIA}/vmlinuz /tmp/update-carrier/vmlinuz && "
        f"cmp {MEDIA}/SHA256SUMS /tmp/update-carrier/SHA256SUMS && "
        f"cmp {MEDIA}/packages.txt /tmp/update-carrier/packages.txt && "
        'test "$(cat /tmp/update-carrier/.boot-test)" = rescue-marker && '
        "test ! -e /tmp/update-carrier/.boot-write-test && "
        "(cd /tmp/update-carrier && sha256sum --check SHA256SUMS) && "
        "umount /tmp/update-carrier",
        timeout=120,
    )
