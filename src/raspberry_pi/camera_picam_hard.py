import base64
import binascii
import io
import math
import os
import signal
import struct
import subprocess
import sys
import threading
import time
from typing import Optional

from dotenv import load_dotenv

load_dotenv()

try:
    import cv2
except Exception:  # pragma: no cover
    cv2 = None

try:
    import numpy as np
except Exception:  # pragma: no cover
    np = None

try:
    import requests
except Exception:  # pragma: no cover
    requests = None

try:
    from PIL import Image, ImageDraw, ImageFont, ImageOps, UnidentifiedImageError
except Exception:  # pragma: no cover
    Image = None
    ImageDraw = None
    ImageFont = None
    ImageOps = None
    UnidentifiedImageError = Exception

try:
    from picamera2 import Picamera2
except Exception:  # pragma: no cover
    Picamera2 = None

try:
    import board
except ImportError:  # pragma: no cover
    board = None

try:
    import digitalio
except ImportError:  # pragma: no cover
    digitalio = None

try:
    from adafruit_rgb_display import st7789
except ImportError:  # pragma: no cover
    st7789 = None

try:
    from gpiozero import Button, LED
except ImportError:  # pragma: no cover
    Button = None
    LED = None

try:
    import adafruit_ahtx0
except ImportError:  # pragma: no cover
    adafruit_ahtx0 = None

try:
    import adafruit_bmp280
except ImportError:  # pragma: no cover
    adafruit_bmp280 = None

try:
    from adafruit_extended_bus import ExtendedI2C
except ImportError:  # pragma: no cover
    ExtendedI2C = None

PIN_BUTTON = 17
# 電源ボタン。ハードウェアI2Cは無効化済みのため、GPIO3（物理ピン5）を使う。
PIN_POWER_BUTTON = 3
PIN_LED_READY = 27
PIN_LED_DONE = 22
# 振動モーター駆動用NチャネルMOSFETのゲート（GPIO4／物理ピン7）。
PIN_VIBRATION = 4
# TFTのLED端子をPチャネルMOSFETでハイサイド駆動する。
# GPIO26（物理ピン37）をLowにするとMOSFETがONとなり、バックライトが点灯する。
PIN_BACKLIGHT = 26
PIN_CS = getattr(board, "D8", 8) if board is not None else 8
PIN_DC = getattr(board, "D24", 24) if board is not None else 24
PIN_RESET = getattr(board, "D25", 25) if board is not None else 25

# パネルを右へ90度回転して横向き（320x240）で使う。
# 左を正方形のプレビュー／生成画像、右を情報欄にする。
DISPLAY_WIDTH = 320
DISPLAY_HEIGHT = 240
IMAGE_SIZE = 240
IMAGE_X = 0
IMAGE_Y = (DISPLAY_HEIGHT - IMAGE_SIZE) // 2
PANEL_X = IMAGE_X + IMAGE_SIZE
PANEL_WIDTH = DISPLAY_WIDTH - PANEL_X

# ST7789へ直接転送する際のネイティブ座標。パネルそのものは 240x320 のため、
# 横向きの論理画面は送信直前に回転してこのサイズへ戻す。
PANEL_NATIVE_WIDTH = 240
PANEL_NATIVE_HEIGHT = 320

button = Button(PIN_BUTTON, pull_up=True, bounce_time=0.1) if Button is not None else None
power_button = (
    Button(PIN_POWER_BUTTON, pull_up=True, bounce_time=0.1) if Button is not None else None
)
led_ready = LED(PIN_LED_READY) if LED is not None else None
led_done = LED(PIN_LED_DONE) if LED is not None else None
vibration = LED(PIN_VIBRATION, initial_value=False) if LED is not None else None
# 起動直後は物理High（MOSFET OFF）としておき、初期化が終わってから点灯する。
backlight = (
    LED(PIN_BACKLIGHT, active_high=False, initial_value=False)
    if LED is not None
    else None
)

try:
    from max30102 import MAX30102, MAX30102Error
except ImportError:  # pragma: no cover
    MAX30102 = None
    MAX30102Error = RuntimeError

# I2Cセンサーは初回読み取り時に初期化する。未接続でもカメラ処理を止めない。
i2c = None
aht20_sensor = None
bmp280_sensor = None
max30102_sensor = None
last_bpm = 65.0
last_bpm_valid = False
last_sound = 42.0
last_sound_dbfs = -96.0
last_sensor_snapshot: dict[str, Optional[float]] = {}
# ソフトウェアI2Cは複数スレッドから同時に触れないようにする。
sensor_io_lock = threading.Lock()
sensor_monitor_stop = threading.Event()
SENSOR_DISPLAY_UPDATE_SECONDS = 2.0
# 脈拍は1回約8秒かけて安定化させ、通常時は15秒ごとに新しい測定を始める。
# 必要なら環境変数 BPM_DISPLAY_UPDATE_SECONDS で調整できる。
BPM_DISPLAY_UPDATE_SECONDS = float(os.getenv("BPM_DISPLAY_UPDATE_SECONDS", "15"))
# 原因切り分け用。0にするとバックグラウンドのセンサー監視を停止する。
LIVE_SENSOR_MONITOR = os.getenv("LIVE_SENSOR_MONITOR", "1").strip().lower() not in {
    "0", "false", "no", "off"
}
LIVE_AUDIO_MONITOR = os.getenv("LIVE_AUDIO_MONITOR", "1").strip().lower() not in {
    "0", "false", "no", "off"
}
LIVE_BPM_MONITOR = os.getenv("LIVE_BPM_MONITOR", "1").strip().lower() not in {
    "0", "false", "no", "off"
}
# arecordは1秒間の録音を行うため、Pi 3A+のプレビュー中は間隔を空ける。
AUDIO_DISPLAY_UPDATE_SECONDS = float(os.getenv("AUDIO_DISPLAY_UPDATE_SECONDS", "10"))
# この作品の既定構成: ICS43434はカード番号に依存しない名前指定、
# センサーはソフトウェアI2Cバス3。
# 必要なら環境変数で個別に上書きできる。
I2S_CAPTURE_DEVICE = os.getenv("I2S_CAPTURE_DEVICE", "hw:CARD=ics43434,DEV=0")
# ICS43434はモノラルマイクだが、このics43434オーバーレイのALSA PCMは
# ステレオ（2ch）として公開される。必要な場合のみ環境変数で変更できる。
I2S_CAPTURE_CHANNELS = int(os.getenv("I2S_CAPTURE_CHANNELS", "2"))
SENSOR_I2C_BUS = int(os.getenv("SENSOR_I2C_BUS", "3"))

disp = None
if board is not None and digitalio is not None and st7789 is not None:
    cs_pin = digitalio.DigitalInOut(PIN_CS)
    dc_pin = digitalio.DigitalInOut(PIN_DC)
    reset_pin = digitalio.DigitalInOut(PIN_RESET)
    spi = board.SPI()
    disp = st7789.ST7789(
        spi,
        cs=cs_pin,
        dc=dc_pin,
        rst=reset_pin,
        width=240,
        height=320,
        baudrate=60000000,
    )

if disp is not None:
    disp.write(0x21)
else:
    print("SPIディスプレイを初期化できませんでした。配線と関連ライブラリを確認してください。")

if backlight is not None:
    backlight.on()

WINDOWS_SERVER_URL = os.getenv("WINDOWS_SERVER_URL", "http://127.0.0.1:5000/generate")
API_TOKEN = os.getenv("GENERATION_API_TOKEN")
CONNECT_TIMEOUT = 5
READ_TIMEOUT = 300
MAX_BASE64_LENGTH = 30 * 1024 * 1024

# 会場の照明ではオート露出の結果、色が淡く見えることがあるため、標準より
# 少しだけ彩度とコントラストを上げる。値は libcamera の通常値 1.0 を基準に
# 環境変数で調整できるようにしておく。
CAMERA_SATURATION = float(os.getenv("CAMERA_SATURATION", "1.25"))
CAMERA_CONTRAST = float(os.getenv("CAMERA_CONTRAST", "1.05"))

picam2 = None
camera_preview_running = False
if Picamera2 is not None:
    picam2 = Picamera2()
    config = picam2.create_preview_configuration(main={"size": (320, 240), "format": "RGB888"})
    picam2.configure(config)
    picam2.set_controls({
        "Saturation": CAMERA_SATURATION,
        "Contrast": CAMERA_CONTRAST,
    })
    picam2.start()
    camera_preview_running = True

POWER_SHORT_PRESS_SECONDS = 1.2
POWER_SHUTDOWN_HOLD_SECONDS = 3.0
mode = "PREVIEW"
trigger_shot = False
is_busy = False
running = True
latest_frame = None
pending_shot_frame = None
frame_lock = threading.Lock()
power_press_started: Optional[float] = None
power_toggle_requested = False
shutdown_requested = False


def led_on(target) -> None:
    if target is not None:
        target.on()


def led_off(target) -> None:
    if target is not None:
        target.off()


def shutter_haptic() -> None:
    """シャッター受理を短い振動で知らせる。"""
    if vibration is None:
        return
    vibration.on()
    time.sleep(0.07)
    vibration.off()


def enter_standby() -> None:
    """Piは動かしたまま、カメラと表示だけを休止する。"""
    global camera_preview_running, latest_frame, mode, trigger_shot, pending_shot_frame

    trigger_shot = False
    pending_shot_frame = None
    if picam2 is not None and camera_preview_running:
        picam2.stop()
        camera_preview_running = False
    latest_frame = None
    if disp is not None:
        disp.fill(0x0000)
    led_off(led_ready)
    led_off(led_done)
    if backlight is not None:
        backlight.off()
    mode = "STANDBY"
    print("カメラを待機モードにしました。電源ボタン短押しで復帰します。")


def leave_standby() -> None:
    """待機モードからカメラプレビューへ復帰する。"""
    global camera_preview_running, latest_frame, mode

    try:
        if picam2 is not None and not camera_preview_running:
            picam2.start()
            camera_preview_running = True
        latest_frame = None
        if backlight is not None:
            backlight.on()
        mode = "PREVIEW"
        led_on(led_ready)
        print("カメラを復帰しました。")
    except Exception as exc:
        mode = "STANDBY"
        if backlight is not None:
            backlight.off()
        print(f"カメラを復帰できません: {exc}")


def on_power_button_pressed() -> None:
    """電源ボタンの押下時刻を記録し、同時長押しを判定できるようにする。"""
    global power_press_started, trigger_shot, pending_shot_frame

    power_press_started = time.monotonic()
    # シャッターを先に押してから電源ボタンを押した場合も、同時長押しを優先する。
    if not is_busy:
        with frame_lock:
            trigger_shot = False
            pending_shot_frame = None


def on_power_button_released() -> None:
    """短押しなら待機／復帰の切替要求にする。"""
    global power_press_started, power_toggle_requested, shutdown_requested

    if power_press_started is not None:
        held_seconds = time.monotonic() - power_press_started
        if not shutdown_requested and held_seconds <= POWER_SHORT_PRESS_SECONDS:
            power_toggle_requested = True
    power_press_started = None
    shutdown_requested = False


def request_system_shutdown() -> None:
    """限定sudo権限でOSを安全に停止する。"""
    global shutdown_requested

    shutdown_requested = True
    print("電源＋シャッターの長押しを検出しました。OSをシャットダウンします。")
    led_off(led_ready)
    led_off(led_done)
    if backlight is not None:
        backlight.off()
    try:
        result = subprocess.run(
            ["sudo", "-n", "/usr/sbin/poweroff"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            print(
                "OSをシャットダウンできません。"
                "sudoersにpoweroffの許可を設定してください。"
                f" {detail}"
            )
    except Exception as exc:
        print(f"OSシャットダウン要求に失敗しました: {exc}")


def handle_power_controls() -> None:
    """電源ボタン短押しと、電源＋シャッター同時長押しを処理する。"""
    global power_toggle_requested

    if (
        power_button is not None
        and button is not None
        and power_button.is_pressed
        and button.is_pressed
        and power_press_started is not None
        and not shutdown_requested
        and time.monotonic() - power_press_started >= POWER_SHUTDOWN_HOLD_SECONDS
    ):
        request_system_shutdown()
        return

    if not power_toggle_requested:
        return

    power_toggle_requested = False
    if is_busy:
        print("撮影処理中のため、処理完了後に電源ボタンを押してください。")
    elif mode == "STANDBY":
        leave_standby()
    else:
        enter_standby()


def send_frame_fast(display, raw_bytes: bytes) -> None:
    """ST7789へ直接ピクセルバッファを高速転送する。"""
    if display is None or raw_bytes is None:
        return

    display.write(0x2A, struct.pack(">HH", 0, PANEL_NATIVE_WIDTH - 1))
    display.write(0x2B, struct.pack(">HH", 0, PANEL_NATIVE_HEIGHT - 1))
    display.write(0x2C)

    chunk_size = 4096
    for i in range(0, len(raw_bytes), chunk_size):
        display.write(None, raw_bytes[i : i + chunk_size])


_display_fonts: dict[int, object] = {}


def get_display_font(size: int):
    """日本語フォントがあれば優先し、なければPillow標準フォントを使う。"""
    if ImageFont is None:
        return None
    if size in _display_fonts:
        return _display_fonts[size]

    font_paths = (
        os.getenv("DISPLAY_FONT", ""),
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    )
    for path in font_paths:
        if path and os.path.exists(path):
            try:
                font = ImageFont.truetype(path, size)
                _display_fonts[size] = font
                return font
            except OSError:
                continue
    font = ImageFont.load_default()
    _display_fonts[size] = font
    return font


def draw_side_panel(canvas, panel_mode: str, prompt: str = "") -> None:
    """右側の細い情報欄へセンサー値または生成プロンプトを描く。"""
    if ImageDraw is None:
        return

    draw = ImageDraw.Draw(canvas)
    # 右欄は80px幅なので、文字を小さめにして必ず欄内へ収める。
    title_font = get_display_font(10)
    body_font = get_display_font(9)
    draw.rectangle((PANEL_X, 0, DISPLAY_WIDTH, DISPLAY_HEIGHT), fill=(10, 14, 18))
    draw.line((PANEL_X, 0, PANEL_X, DISPLAY_HEIGHT), fill=(105, 115, 125), width=1)

    def text_width(text: str, font) -> float:
        """フォントの実際の描画幅を返す（英字と日本語の幅の差を考慮）。"""
        try:
            return draw.textlength(text, font=font)
        except AttributeError:
            left, _, right, _ = draw.textbbox((0, 0), text, font=font)
            return right - left

    def centered_x(text: str, font) -> int:
        """80pxの右欄内で文字列を中央揃えにする。"""
        return max(PANEL_X + 2, int(PANEL_X + (PANEL_WIDTH - text_width(text, font)) / 2))

    def wrap_to_pixel_width(text: str, font, max_width: int) -> list[str]:
        """実際のピクセル幅で折り返す。可能な限り単語の切れ目を優先する。"""
        lines: list[str] = []
        for paragraph in text.splitlines() or [text]:
            current = ""
            for char in paragraph:
                candidate = current + char
                if not current or text_width(candidate, font) <= max_width:
                    current = candidate
                    continue

                # 英文は直前の空白で折り返し、CJKなど空白のない文章は文字単位で折る。
                if " " in current:
                    before, after = current.rsplit(" ", 1)
                    if before:
                        lines.append(before)
                        current = after + char
                    else:
                        lines.append(current)
                        current = char
                else:
                    lines.append(current)
                    current = char
            lines.append(current.rstrip() or "")
        return lines

    if panel_mode == "prompt":
        # 結果表示中は右欄をプロンプト専用にする。文字数に応じて文字を
        # 少しずつ小さくし、見出しを置かずに本文へ全高を割り当てる。
        prompt_text = prompt or "(no prompt)"
        chosen_font = body_font
        chosen_lines = [prompt_text]
        line_height = 11
        for font_size in (10, 9, 8, 7, 6):
            candidate_font = get_display_font(font_size)
            candidate_lines = wrap_to_pixel_width(prompt_text, candidate_font, PANEL_WIDTH - 6)
            candidate_line_height = font_size + 2
            max_lines = (DISPLAY_HEIGHT - 6) // candidate_line_height
            chosen_font = candidate_font
            chosen_lines = candidate_lines
            line_height = candidate_line_height
            if len(candidate_lines) <= max_lines:
                break

        max_lines = (DISPLAY_HEIGHT - 6) // line_height
        if len(chosen_lines) > max_lines:
            # 通常の生成プロンプトは最小6pxで収まる。極端に長い場合だけ末尾を省略する。
            chosen_lines = chosen_lines[:max_lines]
            if chosen_lines:
                chosen_lines[-1] = "..."

        used_height = len(chosen_lines) * line_height
        y = max(3, (DISPLAY_HEIGHT - used_height) // 2)
        for line in chosen_lines:
            draw.text((centered_x(line, chosen_font), y), line, font=chosen_font, fill=(235, 235, 235))
            y += line_height
        return

    draw.text((PANEL_X + 4, 8), "SENSOR", font=title_font, fill=(245, 245, 245))
    sensor = last_sensor_snapshot

    def value(key: str, suffix: str, digits: int = 0) -> str:
        raw = sensor.get(key)
        if raw is None:
            return "--"
        return f"{raw:.{digits}f}{suffix}"

    lines = (
        ("T", value("temp", "C", 1)),
        ("H", value("humid", "%", 0)),
        ("P", value("pressure", "", 0)),
        ("S", value("sound_dbfs", "dB", 0)),
        ("HR", value("bpm", "", 0)),
    )
    # 項目名と値を一行にまとめ、下端へはみ出さないようにする。
    y = 32
    for label, reading in lines:
        draw.text((PANEL_X + 4, y), label, font=body_font, fill=(125, 205, 235))
        draw.text((PANEL_X + 22, y), reading, font=body_font, fill=(245, 245, 245))
        y += 25


def compose_display_frame(image, panel_mode: str = "sensor", prompt: str = ""):
    """左の正方形画像と右の情報欄を一枚の表示フレームにまとめる。"""
    if Image is None or np is None:
        return image

    if isinstance(image, Image.Image):
        source = image.convert("RGB")
    else:
        source = Image.fromarray(np.asarray(image, dtype=np.uint8), "RGB")

    if ImageOps is not None:
        resampling = getattr(Image, "Resampling", Image)
        fitted = ImageOps.fit(source, (IMAGE_SIZE, IMAGE_SIZE), method=resampling.LANCZOS)
    else:
        fitted = source.resize((IMAGE_SIZE, IMAGE_SIZE))

    canvas = Image.new("RGB", (DISPLAY_WIDTH, DISPLAY_HEIGHT), (0, 0, 0))
    canvas.paste(fitted, (IMAGE_X, IMAGE_Y))
    draw_side_panel(canvas, panel_mode, prompt)
    return np.asarray(canvas)


def draw_frame_to_disp(frame, swap_rb: bool = False) -> None:
    """RGB画像をST7789に描画する。

    ネガポジ反転のようなビット反転は行わず、RGB565 への変換とチャンネル順の
    調整のみを行う。表示器の色が反転して見える場合は、ここでのチャンネル順か
    画面回転だけを調整する。
    """
    if disp is None or frame is None:
        return
    if np is None:
        return

    frame = np.asarray(frame, dtype=np.uint8)
    if frame.ndim != 3 or frame.shape[2] != 3:
        return

    # 論理画面（320x240）を右へ90度回した状態で、ST7789本来の
    # 240x320座標へ送る。rotationプロパティと直接転送を混在させると
    # 横縞・白帯が出るため、回転はここだけで行う。
    if frame.shape[:2] == (DISPLAY_HEIGHT, DISPLAY_WIDTH):
        frame = np.rot90(frame, 3)
    if frame.shape[:2] != (PANEL_NATIVE_HEIGHT, PANEL_NATIVE_WIDTH):
        return

    # 画面側が BGR を期待する場合だけチャンネル順を入れ替える。
    # ここでビット反転（~frame）を入れると、白黒が逆転してネガになる。
    if swap_rb:
        frame = frame[:, :, ::-1]

    frame = ~frame    

    r = (frame[:, :, 0].astype(np.uint16) >> 3)
    g = (frame[:, :, 1].astype(np.uint16) >> 2)
    b = (frame[:, :, 2].astype(np.uint16) >> 3)
    rgb565 = ((r << 11) | (g << 5) | b).astype(np.uint16)
    raw_bytes = rgb565.byteswap().tobytes()
    send_frame_fast(disp, raw_bytes)


def draw_preview_to_disp(frame) -> None:
    """ライブ映像を左の正方形領域へ描き、右に直近のセンサー値を出す。"""
    composed = compose_display_frame(frame, panel_mode="sensor")
    draw_frame_to_disp(composed, swap_rb=True)


def display_image_on_spi(image_data: bytes, prompt: str = "") -> None:
    """生成画像をSPI表示またはローカル保存へ出力する。"""
    if Image is None:
        print("Pillow が未導入のため、画像を保存のみ行います。")
        with open("output_from_windows.jpg", "wb") as fp:
            fp.write(image_data)
        return

    with Image.open(io.BytesIO(image_data)) as source:
        source.load()
        img = source.convert("RGB")

    img.save("output_from_windows.jpg", quality=90)
    # 画面全体の回転は draw_frame_to_disp() で一度だけ行う。
    # 個別に回転すると、プレビュー／生成画像だけが横向きになる。

    if disp is None:
        print(f"Displaying image to debug file: size={img.size}, mode={img.mode}")
        return

    frame_array = compose_display_frame(img, panel_mode="prompt", prompt=prompt)
    # Pillowからの生成画像はRGB順のまま表示器へ渡す。
    draw_frame_to_disp(frame_array, swap_rb=False)


def initialize_i2c_sensors() -> None:
    """AHT20/BMP280を初期化する。MAX30102とI2Cバスを共有する。"""
    global i2c, aht20_sensor, bmp280_sensor
    if board is None:
        print("AHT20/BMP280: boardライブラリがありません。adafruit-blinkaを導入してください。")
        return
    if adafruit_ahtx0 is None:
        print("AHT20: ライブラリがありません。requirements-pi.txtを導入してください。")
        return
    if adafruit_bmp280 is None:
        print("BMP280: ライブラリがありません。requirements-pi.txtを導入してください。")
        return
    if i2c is None:
        if SENSOR_I2C_BUS == 1:
            i2c = board.I2C()
        elif ExtendedI2C is not None:
            i2c = ExtendedI2C(SENSOR_I2C_BUS)
        else:
            print(
                "AHT20/BMP280: adafruit-extended-busがありません。"
                "requirements-pi.txtを導入してください。"
            )
            return
    try:
        if aht20_sensor is None:
            aht20_sensor = adafruit_ahtx0.AHTx0(i2c)
        if bmp280_sensor is None:
            bmp280_sensor = adafruit_bmp280.Adafruit_BMP280_I2C(i2c)
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"AHT20/BMP280: 初期化失敗: {exc}")


def read_sound_level() -> Optional[tuple[float, float]]:
    """ICS43434から相対音量(%)とデジタル音量(dBFS)を返す。"""
    command = [
        "arecord", "-D", I2S_CAPTURE_DEVICE, "-t", "raw", "-f", "S32_LE",
        "-c", str(I2S_CAPTURE_CHANNELS), "-r", "48000", "-d", "1",
    ]
    try:
        result = subprocess.run(command, capture_output=True, check=True, timeout=3)
        if not result.stdout:
            print("ICS43434: 音声データが0バイトでした。録音デバイス設定を確認してください。")
            return None
        # ICS43434は24-bitデータを32-bitフレームで出力する。
        sample_count = len(result.stdout) // 4
        if sample_count == 0:
            return None
        samples = struct.iter_unpack("<i", result.stdout[: sample_count * 4])
        rms = (sum(sample[0] ** 2 for sample in samples) / sample_count) ** 0.5
        ratio = min(1.0, rms / 2_147_483_647)
        # 0 dBFSはデジタル信号の最大値。無音は-96 dBFSとして扱う。
        dbfs = max(-96.0, 20.0 * math.log10(max(ratio, 1e-12)))
        return round(ratio * 100.0, 1), round(dbfs, 1)
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode("utf-8", errors="replace").strip()
        print(f"ICS43434: 音声入力を取得できません: {detail or exc}")
        return None
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        print(f"ICS43434: 音声入力を取得できません: {exc}")
        return None


def get_sensor_data(
    measure_bpm: bool = True,
    read_sound: bool = True,
    verbose: bool = True,
) -> dict:
    """AHT20/BMP280、ICS43434、必要時のみMAX30102から値を取得する。"""
    global aht20_sensor, max30102_sensor, last_bpm, last_bpm_valid, last_sound, last_sound_dbfs
    global last_sensor_snapshot
    initialize_i2c_sensors()

    temp, humid, pressure = 20.0, 50.0, 1013.25
    if aht20_sensor is not None:
        for attempt in range(3):
            try:
                if aht20_sensor is None:
                    initialize_i2c_sensors()
                if aht20_sensor is None:
                    raise RuntimeError("AHT20を再初期化できませんでした")
                temp = float(aht20_sensor.temperature)
                humid = float(aht20_sensor.relative_humidity)
                break
            except (OSError, RuntimeError) as exc:
                print(f"AHT20: I2C読み取り失敗 ({attempt + 1}/3): {exc}")
                # AHT20は応答失敗後に再初期化すると回復する場合がある。
                aht20_sensor = None
                time.sleep(0.25)
                initialize_i2c_sensors()
        else:
            print("AHT20: 3回再試行しましたが読めないため、直近の既定値を使用します。")
    if bmp280_sensor is not None:
        try:
            pressure = float(bmp280_sensor.pressure)
        except (OSError, RuntimeError) as exc:
            print(f"BMP280: I2C読み取り失敗: {exc}")

    if read_sound:
        sound_reading = read_sound_level()
        if sound_reading is not None:
            last_sound, last_sound_dbfs = sound_reading

    # 温湿度・気圧・音量は先に反映する。BPM測定には約8秒かかるため、
    # その間も右欄には新しい値が表示される。
    snapshot = {
        "temp": temp,
        "humid": humid,
        "pressure": pressure,
        "sound": last_sound,
        "sound_dbfs": last_sound_dbfs,
        "bpm": last_bpm,
        "bpm_valid": last_bpm_valid,
    }
    last_sensor_snapshot = snapshot

    if measure_bpm and MAX30102 is not None:
        try:
            if max30102_sensor is None:
                max30102_sensor = MAX30102(bus=SENSOR_I2C_BUS)
            measured_bpm = max30102_sensor.read_bpm(sample_seconds=8.0)
            if measured_bpm is not None:
                last_bpm = measured_bpm
                last_bpm_valid = True
            else:
                last_bpm_valid = False
                print(
                    "MAX30102: 脈波を判定できません。"
                    f"診断={max30102_sensor.last_signal_info}"
                )
        except MAX30102Error as exc:
            last_bpm_valid = False
            print(f"MAX30102: {exc} 直近のBPMを使用します。")
            if max30102_sensor is not None:
                max30102_sensor.close()
            max30102_sensor = None

    if verbose:
        print(
            f"Sensor data: temperature={temp:.1f} C, humidity={humid:.1f} %, "
            f"pressure={pressure:.1f} hPa, sound={last_sound_dbfs:.1f} dBFS, bpm={last_bpm:.1f}"
        )
    snapshot["bpm"] = last_bpm
    snapshot["bpm_valid"] = last_bpm_valid
    last_sensor_snapshot = snapshot
    return snapshot


def sensor_monitor_loop() -> None:
    """プレビュー表示用にセンサー値を定期更新するバックグラウンド処理。"""
    next_bpm_measurement = time.monotonic() + 3.0
    next_audio_measurement = time.monotonic()
    while not sensor_monitor_stop.is_set():
        now = time.monotonic()
        measure_bpm = LIVE_BPM_MONITOR and now >= next_bpm_measurement
        if measure_bpm:
            next_bpm_measurement = now + BPM_DISPLAY_UPDATE_SECONDS
        read_sound = LIVE_AUDIO_MONITOR and now >= next_audio_measurement
        if read_sound:
            next_audio_measurement = now + AUDIO_DISPLAY_UPDATE_SECONDS
        try:
            with sensor_io_lock:
                get_sensor_data(
                    measure_bpm=measure_bpm,
                    read_sound=read_sound,
                    verbose=False,
                )
        except Exception as exc:
            print(f"センサー表示の更新に失敗しました: {exc}")
        sensor_monitor_stop.wait(SENSOR_DISPLAY_UPDATE_SECONDS)


def capture_image(frame=None) -> Optional[str]:
    """指定されたフレーム、またはカメラから取得したフレームをJPEG化する。"""
    try:
        if frame is not None:
            # シャッター押下時にプレビューから退避したフレームを使う。
            # Picamera2 の RGB888 配列は OpenCV のJPEGエンコーダーが期待する
            # チャンネル順で返るため、ここでR/Bを入れ替えない。
            frame_bgr = frame
        elif picam2 is not None:
            frame = picam2.capture_array()
            if frame is None:
                raise RuntimeError("Failed to capture image")
            frame_bgr = frame
        else:
            cap = cv2.VideoCapture(0)
            try:
                if not cap.isOpened():
                    raise RuntimeError("Camera could not be opened")
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, 512)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 512)
                for _ in range(3):
                    cap.read()
                ret, frame = cap.read()
                if not ret or frame is None:
                    raise RuntimeError("Failed to capture image")
                frame_bgr = frame
            finally:
                cap.release()

        h, w = frame_bgr.shape[:2]
        crop_size = min(h, w)
        top = (h - crop_size) // 2
        left = (w - crop_size) // 2
        cropped_frame = frame_bgr[top : top + crop_size, left : left + crop_size]
        frame_resized = cv2.resize(cropped_frame, (512, 512), fx=1.0, fy=1.0)

        encode_success, buffer = cv2.imencode(".jpg", frame_resized, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if not encode_success:
            raise RuntimeError("Failed to encode image as JPEG")

        return base64.b64encode(buffer.tobytes()).decode("ascii")
    except Exception as exc:
        raise RuntimeError(f"camera capture error: {exc}") from exc


def request_generation(sensors: dict, image_b64: str) -> dict:
    """Windowsサーバーへ生成要求を送信する。"""
    if requests is None:
        raise RuntimeError("requests package is required to contact the generation server")

    headers = {}
    if API_TOKEN:
        headers["Authorization"] = f"Bearer {API_TOKEN}"

    payload = {"sensors": sensors, "image": image_b64}
    response = requests.post(WINDOWS_SERVER_URL, json=payload, headers=headers, timeout=(CONNECT_TIMEOUT, READ_TIMEOUT))
    response.raise_for_status()

    content_type = response.headers.get("Content-Type", "")
    if "application/json" not in content_type.lower():
        raise ValueError(f"Server returned unexpected Content-Type: {content_type}")

    result = response.json()
    if not isinstance(result, dict):
        raise ValueError("Server response must be a JSON object")
    if "image" not in result:
        raise ValueError(f"Generation failed: {result.get('error', 'Image is missing')}")
    if not isinstance(result["image"], str):
        raise ValueError("Response image must be a Base64 string")
    return result


def take_shot() -> None:
    """1回分の撮影から送信・表示までを行う。"""
    print("\n=== Camera Shutter Pressed ===")
    try:
        image_b64 = capture_image()
        if image_b64 is None:
            raise RuntimeError("Image capture failed")
        sensors = get_sensor_data()

        print("Sending data to Windows server...")
        result = request_generation(sensors, image_b64)

        prompt = result.get("prompt", "(prompt not returned)")
        print(f"Generated via prompt: {prompt}")

        output_b64 = result["image"]
        if len(output_b64) > MAX_BASE64_LENGTH:
            raise ValueError("Returned image is too large")

        output_image_data = base64.b64decode(output_b64, validate=True)
        display_image_on_spi(output_image_data, prompt=prompt)
    except requests.Timeout:
        print("Timed out while waiting for the Windows server")
    except requests.ConnectionError as exc:
        print(f"Could not connect to the Windows server: {exc}")
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response else "unknown"
        print(f"Windows server returned HTTP error: {status}")
    except (ValueError, KeyError, binascii.Error) as exc:
        print(f"Invalid server response: {exc}")
    except UnidentifiedImageError as exc:
        print(f"Returned data is not a valid image: {exc}")
    except RuntimeError as exc:
        print(f"Runtime error: {exc}")
    except Exception as exc:
        print(f"Unexpected error: {type(exc).__name__}: {exc}")


def on_button_pressed() -> None:
    """ボタンが押されたときのコールバック。"""
    global mode, trigger_shot, pending_shot_frame
    # 電源ボタンとの同時長押しはOSシャットダウン用の操作として扱う。
    if power_button is not None and power_button.is_pressed:
        return
    if not is_busy and mode == "RESULT":
        # 結果は次のシャッター操作まで表示し続ける。押下は撮影ではなく
        # プレビュー復帰として扱い、次の押下で新しい撮影を行う。
        mode = "PREVIEW"
        led_off(led_done)
        led_on(led_ready)
        print("結果表示を終了し、カメラプレビューへ戻ります。")
        return
    if not is_busy and mode == "PREVIEW":
        with frame_lock:
            if latest_frame is None:
                print("カメラのプレビューフレームをまだ取得できていません")
                return
            # 心拍センサーなどの読み取りを待たず、押下時点の画像を保存する。
            pending_shot_frame = latest_frame.copy()
            trigger_shot = True


def console_input_loop() -> None:
    """PC側からの入力を監視する。"""
    global running
    while running:
        try:
            line = sys.stdin.readline()
            if not line:
                break
            cmd = line.strip().lower()
            if cmd == "s":
                if not is_busy and mode in ("PREVIEW", "RESULT"):
                    if mode == "PREVIEW":
                        print("\n[PCコマンド] シャッターを切りました")
                    on_button_pressed()
                else:
                    print("\n[PCコマンド] 処理中のため撮影できません")
            elif cmd in ("q", "quit", "exit"):
                print("\n[PCコマンド] 終了します...")
                running = False
                break
        except Exception:
            break


def _handle_shutdown_signal(_signum, _frame) -> None:
    """通常の電源断でも finally 節で GPIO を安全な状態へ戻す。"""
    raise KeyboardInterrupt


def main() -> None:
    global mode, trigger_shot, pending_shot_frame
    global is_busy, running, latest_frame, camera_preview_running

    signal.signal(signal.SIGTERM, _handle_shutdown_signal)

    if Picamera2 is None and cv2 is None:
        print("Camera libraries are unavailable. Running in non-hardware fallback mode.")
        take_shot()
        return

    if Picamera2 is None:
        print("Raspberry Pi camera is not available; using OpenCV fallback camera.")
        take_shot()
        return

    running = True
    led_on(led_ready)
    led_off(led_done)

    if button is not None:
        button.when_pressed = on_button_pressed
    if power_button is not None:
        power_button.when_pressed = on_power_button_pressed
        power_button.when_released = on_power_button_released

    thread = threading.Thread(target=console_input_loop, daemon=True)
    thread.start()
    if LIVE_SENSOR_MONITOR:
        sensor_monitor_stop.clear()
        sensor_thread = threading.Thread(target=sensor_monitor_loop, daemon=True)
        sensor_thread.start()

    print("System ready.")
    if LIVE_SENSOR_MONITOR:
        print(
            "センサー表示は温湿度・気圧を約2秒ごと、"
            f"音量を約{AUDIO_DISPLAY_UPDATE_SECONDS:g}秒ごと、"
            f"脈拍を約{BPM_DISPLAY_UPDATE_SECONDS:g}秒ごとに更新します。"
        )
    else:
        print("ライブセンサー監視を停止して起動しています。")
    print("シャッター、または PCで 's' + Enter を押すと撮影します。('q' で終了)")
    print("電源ボタン短押し: 待機／復帰、電源＋シャッター3秒長押し: OS停止")

    try:
        while running:
            handle_power_controls()

            if mode == "STANDBY":
                time.sleep(0.05)
                continue

            if mode == "RESULT":
                time.sleep(0.05)
                continue

            if trigger_shot:
                with frame_lock:
                    trigger_shot = False
                    shot_frame = pending_shot_frame
                    pending_shot_frame = None
                is_busy = True
                led_off(led_ready)
                led_off(led_done)
                shutter_haptic()

                print("\n=== Shutter Pressed: Capturing & Requesting ===")
                try:
                    image_b64 = capture_image(shot_frame)
                    if image_b64 is None:
                        raise RuntimeError("Image capture failed")

                    # 有効な脈拍があるときは右欄で更新済みの値をそのまま使う。
                    # 初期値・測定失敗値しかないときだけ、その場でMAX30102を測定する。
                    sensors = dict(last_sensor_snapshot)
                    if not sensors or not sensors.get("bpm_valid", False):
                        print("有効な脈拍値がないため、MAX30102を測定します。")
                        with sensor_io_lock:
                            sensors = get_sensor_data(measure_bpm=True, verbose=True)
                    else:
                        print(
                            "最新のセンサー値を使用します: "
                            f"temperature={sensors.get('temp')}, bpm={sensors.get('bpm')}"
                        )

                    print("Sending data to Windows server...")
                    result = request_generation(sensors, image_b64)
                    output_b64 = result["image"]
                    if len(output_b64) > MAX_BASE64_LENGTH:
                        raise ValueError("Returned image is too large")

                    output_image_data = base64.b64decode(output_b64, validate=True)
                    prompt = str(result.get("prompt", "(prompt not returned)"))
                    display_image_on_spi(output_image_data, prompt=prompt)
                    print("画像を表示しました。次のシャッター操作でプレビューへ戻ります。")

                    mode = "RESULT"
                    led_on(led_done)
                    time.sleep(2.5)
                    led_off(led_done)
                except Exception as exc:
                    print(f"Error occurred: {type(exc).__name__}: {exc}")
                    mode = "PREVIEW"
                    led_on(led_ready)
                finally:
                    is_busy = False
                continue

            frame = picam2.capture_array()
            with frame_lock:
                latest_frame = frame.copy()
            # 画面全体の回転は描画時に一度だけ行う。
            draw_preview_to_disp(frame)

    except KeyboardInterrupt:
        print("\n停止シグナルを受信しました。")
    finally:
        sensor_monitor_stop.set()
        if picam2 is not None and camera_preview_running:
            picam2.stop()
            camera_preview_running = False
        if max30102_sensor is not None:
            max30102_sensor.close()
        if disp is not None:
            disp.fill(0x0000)
        if led_ready is not None:
            led_ready.off()
        if led_done is not None:
            led_done.off()
        if vibration is not None:
            vibration.off()
        if backlight is not None:
            backlight.off()
        print("Camera and display cleaned up.")


if __name__ == "__main__":
    main()
