"""Corvus fixtures shared by the published-image tests."""

import asyncio
import os
import time
import uuid
from contextlib import asynccontextmanager

import yaml
from corvus_client import AsyncClient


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

    async def capture_tail(self):
        while (chunk := await self.stream.read()) is not None:
            self.output.extend(chunk)
            del self.output[:-4096]

    async def command(self, command, timeout=30):
        token = uuid.uuid4().hex
        # Split the marker in the command so terminal echo cannot match it.
        offset = len(self.output)
        await self.stream.write(
            f"({command}); printf '\\n%s%s:%s\\n' {token[:16]} {token[16:]} $?\r".encode()
        )
        await self.wait_for(f"{token}:0".encode(), offset, timeout=timeout)


def firmware_check(uefi):
    return f"test {'-d' if uefi else '! -d'} /sys/firmware/efi"


async def guest_check(vm, command):
    result = await asyncio.wait_for(vm.guest_exec(command), timeout=30)
    assert result.exit_code == 0, f"{command}: {result}"


@asynccontextmanager
async def image_vm(image, uefi, *, interface="virtio", **options):
    socket = os.environ.get("CORVUS_SOCKET")
    connection = (
        {"unix_socket": socket}
        if socket
        else {"host": os.environ.get("CORVUS_HOST", "127.0.0.1")}
    )
    async with AsyncClient(
        **connection, port=int(os.environ.get("CORVUS_PORT", "9876"))
    ) as client:
        try:
            disk = await (await client.disks.get(image)).show()
        except Exception as exc:
            raise RuntimeError(
                f"Cannot resolve registered test image {image}: {exc}"
            ) from exc
        name = f"gentoo-it-{uuid.uuid4().hex}"
        drives = [{"diskImage": disk.id, "interface": interface, "strategy": "overlay"}]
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
        template = await client.templates.create(
            yaml.safe_dump(
                {
                    "name": name,
                    "headless": True,
                    "cpuCount": 2,
                    "ram": "4G",
                    "guestAgent": True,
                    "drives": drives,
                    **options,
                }
            )
        )
        try:
            vm = await template.instantiate(name)
            try:
                yield vm
            except Exception as exc:
                firmware = "UEFI" if uefi else "BIOS"
                raise AssertionError(f"{image} ({firmware}, VM {name}): {exc}") from exc
            finally:
                await vm.delete(force=True)
        finally:
            await template.delete()
