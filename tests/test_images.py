"""Boot the published Gentoo base images and derivatives."""

import asyncio
import os
import shlex
import uuid

import capnp
import pytest

from tests.boot_support import Console, firmware_check, guest_check, image_vm


@pytest.mark.integration
@pytest.mark.parametrize(
    ("uefi", "with_nic"),
    [(False, False), (True, False), (False, True)],
    ids=["bios", "uefi", "bios-with-nic"],
)
def test_minimal_boot(uefi, with_nic):
    image = os.environ.get("MINIMAL_IMAGE", "gentoo-musl-openrc-minimal:latest")
    asyncio.run(capnp.run(check_minimal_boot(image, uefi, with_nic)))


async def check_minimal_boot(image, uefi, with_nic):
    options = {"cpuCount": 1, "ram": "512M"}
    if with_nic:
        options["networkInterfaces"] = [{"network": "corvus"}]
    async with image_vm(image, uefi, **options) as vm:
        for second_boot in (False, True):
            await check_minimal_vm(vm, second_boot, with_nic, uefi)


async def check_minimal_vm(vm, second_boot, with_nic, uefi):
    await vm.start(wait=True)
    stream = await vm.serial_console()
    try:
        console = Console(stream)
        await console.wait_for(b"login:")
        await guest_check(vm, firmware_check(uefi))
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


IMAGE_CASES = [
    (f"gentoo-{flavor}-headless{suffix}", uefi, kind, init)
    for flavor, init in (("glibc-systemd", "systemd"), ("musl-openrc", "openrc"))
    for suffix, uefi, kind in (
        ("", False, "headless"),
        ("", True, "headless"),
        ("-cloudinit", True, "cloudinit"),
    )
] + [
    ("gentoo-glibc-systemd-builder", True, "builder", "systemd"),
    ("gentoo-musl-openrc-builder", True, "builder", "openrc"),
    ("corvus-test-node-base", False, "node-base", "systemd"),
    ("corvus-test-node-base", True, "node-base", "systemd"),
    ("corvus-test-node-full", False, "node-full", "systemd"),
]


def test_integration_matrix_covers_build_images():
    from build import BUILD_IMAGES

    assert {case[0] for case in IMAGE_CASES} | {
        "gentoo-rescue",
        "gentoo-musl-openrc-minimal",
    } == set(BUILD_IMAGES)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("image", "uefi", "kind", "init"),
    IMAGE_CASES,
    ids=[f"{image}-{'uefi' if uefi else 'bios'}" for image, uefi, _, _ in IMAGE_CASES],
)
def test_published_image(image, uefi, kind, init):
    asyncio.run(capnp.run(check_published_image(image, uefi, kind, init)))


async def wait_for_guest(vm, command, timeout):
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        result = await asyncio.wait_for(vm.guest_exec(command), timeout=30)
        if result.exit_code == 0:
            return
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError(f"Timed out waiting for {command}: {result}")
        await asyncio.sleep(2)


async def check_published_image(image, uefi, kind, init):
    options = {}
    if kind in ("builder", "cloudinit"):
        options["networkInterfaces"] = [{"network": "corvus"}]
    if kind in ("builder", "cloudinit"):
        marker = uuid.uuid4().hex
        options.update(
            cloudInit=True,
            cloudInitConfig={
                "userData": {
                    "hostname": "gentoo-integration",
                    "write_files": [
                        {"path": "/run/gentoo-integration", "content": marker}
                    ],
                }
            },
        )
    if kind == "builder":
        cache = os.environ.get("GENTOO_CACHE_DIR", "/data/corvus-cache")
        options["sharedDirs"] = [
            {
                "path": f"{cache}/portage/current/gentoo",
                "tag": "gentoo_repo",
                "readOnly": True,
            }
        ]
    if kind == "node-base":
        # The base image needs the virtiofs tag at boot. Any directory works
        # for checking the read-only mount and the relay.
        path = os.environ.get("CORVUS_TEST_NODE_BIN_DIR") or "/var/empty"
        options["sharedDirs"] = [{"path": path, "tag": "corvus_host", "readOnly": True}]

    async with image_vm(f"{image}:latest", uefi, **options) as vm:
        await asyncio.wait_for(vm.start(wait=True), timeout=240)
        stream = await vm.serial_console()
        console = Console(stream)
        reader = asyncio.create_task(console.capture_tail())
        try:
            await guest_check(vm, firmware_check(uefi))
            if init == "systemd":
                await wait_for_guest(vm, "systemctl is-active multi-user.target", 120)
            else:
                await wait_for_guest(vm, 'test "$(rc-status -r)" = default', 120)
            await guest_check(
                vm, "touch /etc/.gentoo-integration && rm /etc/.gentoo-integration"
            )
            if kind == "headless":
                await wait_for_guest(
                    vm,
                    "systemctl is-active sshd"
                    if init == "systemd"
                    else "rc-service sshd status",
                    60,
                )
            elif kind == "cloudinit":
                await wait_for_guest(
                    vm, "test -f /var/lib/cloud/instance/boot-finished", 180
                )
                await guest_check(
                    vm,
                    f'cloud-init status && test "$(hostname)" = gentoo-integration && test "$(cat /run/gentoo-integration)" = {marker}',
                )
            elif kind == "builder":
                await check_portage(vm)
            elif kind == "node-base":
                await guest_check(
                    vm,
                    "findmnt -rn -t virtiofs -S corvus_host -M /opt/corvus/bin -O ro && systemctl is-active corvus-tcp-relay",
                )
            else:
                await guest_check(
                    vm,
                    (
                        "portageq has_version / app-emulation/corvus &&\n"
                        "                    for binary in crv corvus corvus-netd corvus-nodeagent; do\n"
                        '                        "/usr/bin/$binary" --help >/dev/null || exit 1\n'
                        "                    done"
                    ),
                )
        except Exception as exc:
            tail = bytes(console.output)
            raise AssertionError(
                f"{exc}\n"
                f"Serial console tail: {tail!r}"
            ) from exc
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            await stream.close()


async def check_portage(vm):
    # Builder publication intentionally leaves the cached source tree off disk.
    await guest_check(vm, "mount -t virtiofs -o ro gentoo_repo /var/db/repos/gentoo")
    command = (
        "mkdir -p /var/tmp/gentoo-it/distfiles /var/tmp/gentoo-it/packages &&\n"
        "DISTDIR=/var/tmp/gentoo-it/distfiles PKGDIR=/var/tmp/gentoo-it/packages "
        "PORTAGE_TMPDIR=/var/tmp/gentoo-it LC_ALL=C "
        "emerge --ignore-default-opts --oneshot --usepkg=n --getbinpkg=n app-misc/hello\n"
        "echo $? > /var/tmp/gentoo-it/status"
    )
    await guest_check(
        vm,
        f"nohup /bin/sh -c {shlex.quote(command)} </dev/null >/var/tmp/gentoo-it.log 2>&1 &",
    )
    try:
        await wait_for_guest(vm, "test -s /var/tmp/gentoo-it/status", 900)
        await guest_check(
            vm,
            (
                'test "$(cat /var/tmp/gentoo-it/status)" = 0 &&\n'
                "            grep -F 'Compiling source' /var/tmp/gentoo-it.log &&\n"
                "            test \"$(LC_ALL=C /usr/bin/hello)\" = 'Hello, world!'"
            ),
        )
    except Exception as exc:
        logs = await asyncio.wait_for(
            vm.guest_exec("tail -c 4096 /var/tmp/gentoo-it.log"), timeout=30
        )
        raise AssertionError(
            f"Portage source build failed: {exc}\n"
            f"{logs}"
        ) from exc
