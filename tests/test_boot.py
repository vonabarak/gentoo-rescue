"""Exercise the real GRUB menu and guest shell through Corvus."""

import asyncio
import os
import shlex
import time
import uuid
from contextlib import asynccontextmanager

import capnp
import pytest
import yaml
from corvus_client import AsyncClient

MEDIA = "/run/initramfs/rescue-media"
LOWER = "/run/initramfs/rescue-lower"
MENU = b"Gentoo rescue (copy to RAM)"


class Console:
    def __init__(self, stream):
        self.stream = stream
        self.output = bytearray()

    async def wait_for(self, needle, start=0, timeout=120):
        deadline = time.monotonic() + timeout
        while needle not in self.output[start:]:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError(f"Waiting for {needle!r}: {self.output[-4096:]!r}")
            try:
                chunk = await asyncio.wait_for(self.stream.read(), remaining)
            except asyncio.TimeoutError as exc:
                raise AssertionError(
                    f"Waiting for {needle!r}: {self.output[-4096:]!r}"
                ) from exc
            if chunk is None:
                raise AssertionError(f"Console closed: {self.output[-4096:]!r}")
            self.output.extend(chunk)

    async def command(self, command, timeout=30):
        token = uuid.uuid4().hex
        # Split the marker in the command so terminal echo cannot match it.
        offset = len(self.output)
        await self.stream.write(
            f"({command}); printf '\\n%s%s:%s\\n' {token[:16]} {token[16:]} $?\r".encode()
        )
        await self.wait_for(f"{token}:0".encode(), offset, timeout=timeout)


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
            yield console
        finally:
            await stream.close()
    finally:
        await vm.stop(wait=True, timeout_sec=45)


@asynccontextmanager
async def rescue_template():
    socket = os.environ.get("CORVUS_SOCKET")
    settings = (
        {"unix_socket": socket}
        if socket
        else {"host": os.environ.get("CORVUS_HOST", "127.0.0.1")}
    )
    async with AsyncClient(
        **settings, port=int(os.environ.get("CORVUS_PORT", "9876"))
    ) as client:
        disk = await client.disks.get(
            os.environ.get("RESCUE_IMAGE", "gentoo-rescue:latest")
        )
        image = await disk.show()
        name = f"rescue-it-{uuid.uuid4().hex}"
        template = await client.templates.create(
            yaml.safe_dump(
                {
                    "name": name,
                    "headless": True,
                    "cpuCount": 2,
                    "ram": "4G",
                    "drives": [
                        {
                            "diskImage": image.id,
                            "interface": "scsi",
                            "strategy": "overlay",
                        },
                        {
                            "diskImage": "ovmf-code",
                            "strategy": "direct",
                            "interface": "pflash",
                            "readOnly": True,
                        },
                        {
                            "diskImage": "ovmf-vars",
                            "interface": "pflash",
                            "strategy": "clone",
                        },
                    ],
                }
            )
        )
        try:
            yield template, name
        finally:
            await template.delete()


@pytest.mark.integration
@pytest.mark.parametrize("downs", [0, 1, 2], ids=["normal", "checksum", "copy-to-ram"])
def test_rescue_boot(downs):
    asyncio.run(capnp.run(check_boot(downs)))


async def check_boot(downs):
    async with rescue_template() as (template, name):
        vm = await template.instantiate(f"{name}-{downs}")
        try:
            await check_vm(vm, downs)
        finally:
            await vm.delete(force=True)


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


@pytest.mark.integration
@pytest.mark.parametrize(
    ("uefi", "with_nic"),
    [(False, False), (True, False), (False, True)],
    ids=["bios", "uefi", "bios-with-nic"],
)
def test_minimal_boot(uefi, with_nic):
    image = os.environ.get("MINIMAL_IMAGE")
    if not image:
        pytest.skip("Set MINIMAL_IMAGE to the published minimal image")
    asyncio.run(capnp.run(check_minimal_boot(image, uefi, with_nic)))


async def check_minimal_boot(image, uefi, with_nic):
    socket = os.environ.get("CORVUS_SOCKET")
    connection = (
        {"unix_socket": socket}
        if socket
        else {"host": os.environ.get("CORVUS_HOST", "127.0.0.1")}
    )
    async with AsyncClient(
        **connection, port=int(os.environ.get("CORVUS_PORT", "9876"))
    ) as client:
        name = f"minimal-it-{uuid.uuid4().hex}"
        disk = await client.disks.get(image)
        drives = [
            {
                "diskImage": (await disk.show()).id,
                "interface": "virtio",
                "strategy": "overlay",
            },
        ]
        if uefi:
            drives.extend(
                [
                    {
                        "diskImage": "ovmf-code",
                        "interface": "pflash",
                        "strategy": "direct",
                        "readOnly": True,
                    },
                    {
                        "diskImage": "ovmf-vars",
                        "interface": "pflash",
                        "strategy": "clone",
                    },
                ]
            )
        config = {
            "name": name,
            "headless": True,
            "cpuCount": 1,
            "ram": "512M",
            "guestAgent": True,
            "drives": drives,
        }
        if with_nic:
            config["networkInterfaces"] = [{"network": "corvus"}]
        template = await client.templates.create(yaml.safe_dump(config))
        try:
            vm = await template.instantiate(name)
            try:
                for second_boot in (False, True):
                    await check_minimal_vm(vm, second_boot, with_nic)
            finally:
                await vm.delete(force=True)
        finally:
            await template.delete()


async def check_minimal_vm(vm, second_boot, with_nic):
    await vm.start(wait=True)
    stream = await vm.serial_console()
    try:
        console = Console(stream)
        await console.wait_for(b"login:")
        check = console.output.index(b"Checking local filesystems")
        remount = console.output.index(b"Remounting root filesystem read/write")
        assert check < remount
        check_output = console.output[check:remount]
        assert b"corvus-root:" in check_output or b"/dev/vda3:" in check_output
        assert b"syntax error" not in console.output
        command = (
            'test "$(readlink /bin/sh)" = busybox &&\n'
            '            test "$(rc-status -r)" = default &&\n'
            "            test -d /sys/class && test -c /dev/pts/ptmx &&\n"
            "            grep -Eq '(^| )net[.]ifnames=0( |$)' /proc/cmdline &&\n"
            "            grep -Eq '^[^ ]+ / ext4 rw[, ]' /proc/mounts &&\n"
            '            test "$(blockdev --getsize64 /dev/vda2)" = 1048576 &&\n'
            '            test "$(blkid -s TYPE -o value /dev/vda2)" = vfat &&\n'
            '            test "$(blkid -s TYPE -o value /dev/vda3)" = ext4 &&\n'
            "            grep -q '^root:[*]::' /etc/shadow &&\n"
            "            grep -Eq '^/dev/vda3 / ext4 defaults 0 1$' /etc/fstab &&\n"
            "            rc-service fsck status &&\n"
            "            ! findmnt -rn -S /dev/vda2 &&\n"
            "            ! id corvus &&\n"
            "            test ! -e /home/corvus &&\n"
            "            command -v doas &&\n"
            "            test ! -e /etc/doas.conf &&\n"
            '            test "$(hostname)" != corvus-test-vm &&\n'
            "            test -f /etc/ssh/ssh_host_ed25519_key &&\n"
            "            sshd -T | grep -Fix 'authenticationmethods publickey' &&\n"
            "            sshd -T | grep -Eix 'permitrootlogin (prohibit-password|without-password)' &&\n"
            "            test ! -e /root/.ssh/authorized_keys &&\n"
            "            command -v nslookup &&\n"
            "            lshw -version &&\n"
            "            for tool in fsck e2fsck fsck.ext4 mkfs.ext4; do\n"
            '                command -v "$tool" || exit 1\n'
            "            done &&\n"
            "            for tool in bash emerge gcc ld make; do\n"
            '                if command -v "$tool"; then exit 1; fi\n'
            "            done"
        )
        result = await vm.guest_exec(f"/bin/sh -ec {shlex.quote(command)}")
        assert result.exit_code == 0, result
        if with_nic:
            command = (
                "rc-service dhcpcd status &&\n"
                "                for attempt in 1 2 3 4 5 6 7 8 9 10; do\n"
                "                    if ip -4 -o addr show dev eth0 scope global | grep -q ' inet '; then\n"
                "                        exit 0\n"
                "                    fi\n"
                "                    sleep 1\n"
                "                done\n"
                "                exit 1"
            )
        else:
            command = (
                'test "$(ls /sys/class/net)" = lo &&\n'
                "                ! pgrep -x dhcpcd &&\n"
                '                if rc-service dhcpcd status; then exit 1; else test "$?" -eq 3; fi'
            )
        result = await vm.guest_exec(f"/bin/sh -ec {shlex.quote(command)}")
        assert result.exit_code == 0, result
        marker = "test -f /root/.boot-test" if second_boot else "touch /root/.boot-test"
        assert (await vm.guest_exec(marker)).exit_code == 0
        await vm.stop(wait=True, timeout_sec=45)
    finally:
        await stream.close()
