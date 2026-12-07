# M5StickC Plus2 Bluetoothキーボード

M5StickC Plus2を管理用Windows PCへ直接ペアリングする、Bluetoothキーボード方式です。BLE中継プログラム、Tailscale経由の操作送信は不要です。

## 配線

ジョイスティックは **3.3V** で給電します。`+5V` 表記のピンをM5Stickの5Vへ接続しないでください。

| ジョイスティック | M5StickC Plus2 |
| --- | --- |
| GND | GND |
| +5V / VCC | 3.3V |
| VRx | GPIO 26 |
| VRy | GPIO 36 |
| SW | GPIO 0 |

GPIO 26/36/0 と3.3V/GNDを直接取り出せるブレークアウト配線を使用します。

> GPIO 0は起動モードにも関わるピンです。M5Stickの電源投入・再起動・書き込み中は、ジョイスティックを押し込まないでください。

## 割り当て

| 操作 | 送るキー | 展示画面での動作 |
| --- | --- | --- |
| ジョイスティック左右 | ← / → | 写真を前後へ移動 |
| ジョイスティック上下 | ↑ / ↓ | 一覧で行を移動 |
| ジョイスティック押下 | Enter | 一覧を開く／写真を選択 |

## 書き込みと接続

1. Arduino IDEでボードを **M5StickC Plus2** にします。
2. ライブラリマネージャーから `M5Unified` と **`NimBLE-Arduino`（作者: h2zero）** を追加します。
3. `ESP32 BLE Keyboard` は、ESP32 3系対応の[更新版](https://github.com/sakul-the-one/sakuls-ESP32-BLE-Keyboard)を `Code` → `Download ZIP` で取得し、「スケッチ」→「ライブラリをインクルード」→「.ZIP形式のライブラリを追加」から追加します。この更新版は `NimBLE-Arduino` を使用します。
   - すでに入れた旧版 `ESP32_BLE_Keyboard` は、Arduinoを閉じてから `Documents/Arduino/libraries/ESP32_BLE_Keyboard` を削除するか別の場所へ移動してください。旧版と更新版を共存させないでください。
4. [m5stick_ble_controller.ino](m5stick_ble_controller.ino) を書き込みます。
5. Windowsの「Bluetoothとデバイス」から **Reconstructed Controller** を追加します。キーボードとして接続されます。
6. 管理PCの展示画面をクリックしてフォーカスを置き、ジョイスティックで操作します。

M5Stick本体の画面とボタンは使いません。起動後に画面は自動で消灯します。接続状態はWindowsのBluetooth設定で確認してください。
