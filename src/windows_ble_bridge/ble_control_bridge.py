"""M5StickのBLE通知を、Tailscale経由で生成PCの展示操作APIへ中継する。"""

import asyncio
import json
import os
from urllib import request

from bleak import BleakClient, BleakScanner
from dotenv import load_dotenv


load_dotenv()

DEVICE_NAME = "Reconstructed Controller"
SERVICE_UUID = "2e8d2ca0-0b50-4c7a-a3c2-2dfe4cc01101"
COMMAND_UUID = "2e8d2ca1-0b50-4c7a-a3c2-2dfe4cc01101"
SERVER_URL = os.getenv("EXHIBITION_SERVER_URL", "").rstrip("/")
API_TOKEN = os.getenv("CONTROLLER_API_TOKEN", "")
COMMANDS = {
    ord("L"): "left",
    ord("R"): "right",
    ord("U"): "up",
    ord("D"): "down",
    ord("P"): "press",
    ord("B"): "back",
}


def post_action(action):
    data = json.dumps({"action": action}).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if API_TOKEN:
        headers["Authorization"] = f"Bearer {API_TOKEN}"
    api_request = request.Request(
        f"{SERVER_URL}/control/input",
        data=data,
        headers=headers,
        method="POST",
    )
    with request.urlopen(api_request, timeout=5) as response:
        response.read()


async def find_controller():
    return await BleakScanner.find_device_by_filter(
        lambda device, advertisement: (
            device.name == DEVICE_NAME
            or SERVICE_UUID.lower() in {
                uuid.lower() for uuid in (advertisement.service_uuids or [])
            }
        ),
        timeout=15,
    )


async def run():
    if not SERVER_URL:
        raise RuntimeError("EXHIBITION_SERVER_URL is not set. Configure it in .env.")
    while True:
        device = await find_controller()
        if device is None:
            print("M5Stickを探しています…")
            await asyncio.sleep(2)
            continue
        print(f"接続: {device.name} ({device.address})")
        try:
            async with BleakClient(device) as client:
                def on_command(_, data):
                    if not data or data[0] not in COMMANDS:
                        return
                    action = COMMANDS[data[0]]
                    print(f"操作: {action}")
                    asyncio.create_task(asyncio.to_thread(post_action, action))

                await client.start_notify(COMMAND_UUID, on_command)
                while client.is_connected:
                    await asyncio.sleep(1)
        except Exception as error:
            print(f"BLE接続エラー: {error}")
            await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(run())
