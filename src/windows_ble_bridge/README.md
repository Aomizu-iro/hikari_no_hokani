# 展示管理Windows用 BLE 中継

M5StickのBLE通知を受け、Tailscale経由で画像生成PCへ送ります。

リポジトリ直下の `.env.example` を `.env` にコピーし、
`EXHIBITION_SERVER_URL` に生成PCのTailscale IPまたはLAN IPを設定します。

```powershell
py -m pip install -r requirements.txt
py ble_control_bridge.py
```

生成PCで `CONTROLLER_API_TOKEN` を設定した場合は、展示管理PCの `.env` にも同じ値を設定します。
