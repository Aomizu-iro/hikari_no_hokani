#これは、windows側のコードで、プロンプトはAIを用いて生成しています。サーバーはWaitlessです

import base64
import binascii
import io
import logging
import math
import os
import threading
from datetime import datetime

import requests
from dotenv import load_dotenv
from flask import Flask, jsonify, request
from openai import OpenAI
from PIL import Image, ImageOps, UnidentifiedImageError

load_dotenv()

app = Flask(__name__)

# Base64化による増加分を考慮した上限。
# 必要に応じて調整する。
app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-5.6-luna")
OPENAI_TIMEOUT_SECONDS = float(os.getenv("OPENAI_TIMEOUT_SECONDS", "8.0"))

SD_URL = os.getenv("SD_URL", "http://127.0.0.1:7860").rstrip("/")
SD_TXT2IMG_URL = f"{SD_URL}/sdapi/v1/txt2img"

CONTROLNET_MODEL = "control_v11p_sd15_canny_fp16 [b18e0966]"

CONNECT_TIMEOUT_SECONDS = 5
GENERATION_TIMEOUT_SECONDS = 180

OUTPUT_SIZE = (240, 240)
MAX_INPUT_IMAGE_BYTES = 4 * 1024 * 1024

generation_lock = threading.Lock()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)

openai_client = None
if OPENAI_API_KEY:
    openai_client = OpenAI(
        api_key=OPENAI_API_KEY,
        timeout=OPENAI_TIMEOUT_SECONDS
    )
else:
    logging.warning("OPENAI_API_KEY is not set.")


def json_error(message, status_code, **extra):
    body = {
        "error": message
    }
    body.update(extra)
    return jsonify(body), status_code


def get_number(sensors, key, default, minimum, maximum):
    """
    センサー値を有限のfloatとして取得し、指定範囲に制限する。
    """
    value = sensors.get(key, default)

    try:
        value = float(value)
    except (TypeError, ValueError):
        value = float(default)

    if not math.isfinite(value):
        value = float(default)

    return max(minimum, min(maximum, value))


def normalize_sensors(sensors):
    """
    現在のPi側のキーを使用。
    値の異常によってプロンプトやControlNet設定が
    極端にならないよう範囲を制限する。
    """
    return {
        "temp": get_number(
            sensors, "temp",
            default=20.0,
            minimum=-20.0,
            maximum=60.0
        ),
        "humid": get_number(
            sensors, "humid",
            default=50.0,
            minimum=0.0,
            maximum=100.0
        ),
        "sound": get_number(
            sensors, "sound",
            default=0.0,
            minimum=0.0,
            maximum=100.0
        ),
        "bpm": get_number(
            sensors, "bpm",
            default=60.0,
            minimum=30.0,
            maximum=220.0
        )
    }

def get_time_context():
    """現在日時から季節や時間帯のコンテキストを抽出する"""
    now = datetime.now()
    month = now.month
    hour = now.hour

    # 季節の判定
    if month in (3, 4, 5):
        season = "Spring"
    elif month in (6, 7, 8):
        season = "Summer"
    elif month in (9, 10, 11):
        season = "Autumn"
    else:
        season = "Winter"

    # 時間帯の判定
    if 4 <= hour < 7:
        time_of_day = "Early morning / Dawn"
    elif 7 <= hour < 11:
        time_of_day = "Morning"
    elif 11 <= hour < 16:
        time_of_day = "Afternoon"
    elif 16 <= hour < 19:
        time_of_day = "Late afternoon / Sunset (Golden hour)"
    elif 19 <= hour < 23:
        time_of_day = "Night"
    else:
        time_of_day = "Midnight"

    return {
        "datetime_str": now.strftime("%Y-%m-%d %H:%M:%S"),
        "weekday": now.strftime("%A"),
        "season": season,
        "time_of_day": time_of_day,
        "hour": hour
    }

def fallback_prompt(sensors, time_ctx):
    """OpenAI APIが使用できない場合のバックアップ（従来のルールベース）"""
    phrases = [
        "a photograph constructed from environmental data",
        "ambiguous documentary image",
        "reality",
        "realistic photography",
        "35mm photograph",
    ]

    temp = sensors["temp"]
    humidity = sensors["humid"]
    sound = sensors["sound"]
    bpm = sensors["bpm"]

    if temp < 10:
        phrases.extend(["cold atmosphere", "pale surfaces", "restrained colors"])
    elif temp > 30:
        phrases.extend(["oppressive heat", "warm air", "subtle heat distortion"])
    else:
        phrases.append("temperate atmosphere")

    if humidity < 35:
        phrases.extend(["dry air", "brittle textures", "dusty depth"])
    elif humidity > 70:
        phrases.extend(["humid air", "hazy depth", "damp surfaces"])
    else:
        phrases.append("moderate atmospheric depth")

    if sound < 25:
        phrases.extend(["silent", "still", "empty space"])
    elif sound > 70:
        phrases.extend(["agitated atmosphere", "vibrating surfaces", "fragmented spatial perception"])
    else:
        phrases.append("latent activity")

    if bpm > 90:
        phrases.extend(["unstable composition", "heightened tension"])
    else:
        phrases.extend(["restrained composition", "low tension"])

    hour = time_ctx["hour"]
    if 5 <= hour < 8:
        phrases.append("pale dawn light, soft morning haze")
    elif 8 <= hour < 16:
        phrases.append("natural daylight, defined shadows")
    elif 16 <= hour < 19:
        phrases.append("golden hour light, long warm shadows")
    else:
        phrases.append("low-light night scene, deep shadows, atmospheric ambient lighting")    

    return ", ".join(phrases)



def generate_prompt_with_openai(sensors, time_ctx):
    """
    OpenAI APIを活用してセンサー値からStable Diffusion用プロンプトを生成
    """
    if not openai_client:
        return fallback_prompt(sensors, time_ctx)

    system_instruction = (
        "You are an expert Stable Diffusion prompt engineer. \n"
        "Analyze the provided \"environmental sensor data\" and convert it into an English image generation prompt that depicts a casual, \"ordinary everyday life\" scene. \n"

        "[Conversion Rules]\n"
            "1. Time & Weather Data (Time, Temperature, Humidity): \n"
                "Do not output raw numbers. Map them to visual English keywords describing light intensity, shadow density, and atmospheric conditions (e.g., strong mid-afternoon sunlight, hazy, dusk). \n"
            "2. Audio Data (Speech, Silence, Sigh, Groan, etc.): \n"
                "Translate these into the physical condition of the people and the atmosphere of the space. \n"
                " - High \"Speech\": People conversing, bustling space. \n"
                " - Presence of \"Sigh\" or \"Groan\": Slightly tired expressions, realistic everyday atmosphere. \n"
                " - High \"Silence\": Quiet atmosphere, sparse crowd. \n"
            "3. Style & Composition: \n"
                "Reflect the specified lens information (e.g., wide lens). You must include the following keywords to produce a natural, unposed everyday look: \n"
                "Required keywords: candid snapshot, slice of life, amateur photography, unposed \n"

        "[Output Format] \n"
        "- Output ONLY comma-separated English keywords (the prompt) so it can be directly used in Stable Diffusion. \n"
        "- Do NOT include any greetings, explanations, bullet points, or conversational sentences. \n"
    )

    user_content = (
        f"Context:\n"
       # f"- Date & Time: {time_ctx['datetime_str']} ({time_ctx['weekday']})\n"
       # f"- Season: {time_ctx['season']}\n"
       # f"- Time of Day: {time_ctx['time_of_day']}\n"
        f"Sensors Data:\n"
        f"- Temperature: {sensors['temp']:.1f}°C\n"
        f"- Humidity: {sensors['humid']:.1f}%\n"
        f"- Sound Level: {sensors['sound']:.1f}/100\n"
        f"- Heart Rate (BPM): {sensors['bpm']:.1f}"
    )

    try:
        response = openai_client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": user_content}
            ],
            max_completion_tokens=5000,
        )

        prompt_text = response.choices[0].message.content.strip()
        prompt_text = prompt_text.replace("\n", " ").strip('"`')
        
        base_style = "realistic photography, 35mm photograph"
        return f"{base_style}, {prompt_text}"

    except Exception as error:
        logging.warning("OpenAI API call failed (%s). Falling back to rule-based prompt.", error)
        return fallback_prompt(sensors, time_ctx)

def validate_input_image(image_b64):
    """
    入力Base64を検証し、画像として読み込めることを確認する。
    ControlNetへは元のBase64文字列を渡す。
    """
    if not isinstance(image_b64, str) or not image_b64:
        raise ValueError("'image' must be a non-empty Base64 string")

    # data:image/jpeg;base64,... 形式にも対応
    if image_b64.startswith("data:"):
        try:
            image_b64 = image_b64.split(",", 1)[1]
        except IndexError as error:
            raise ValueError("Invalid data URL") from error

    try:
        image_data = base64.b64decode(
            image_b64,
            validate=True
        )
    except (binascii.Error, ValueError) as error:
        raise ValueError("Input image is not valid Base64") from error

    if not image_data:
        raise ValueError("Input image is empty")

    if len(image_data) > MAX_INPUT_IMAGE_BYTES:
        raise ValueError("Input image is too large")

    try:
        with Image.open(io.BytesIO(image_data)) as image:
            image.verify()
    except (UnidentifiedImageError, OSError) as error:
        raise ValueError(
            "Decoded input is not a valid image"
        ) from error

    return image_b64


def calculate_controlnet_settings(sensors):
    """
    音量に応じて輪郭への拘束を変化させる例。

    静か：
        輪郭を強く保持する

    騒がしい：
        輪郭への拘束を弱め、AIの捏造を増やす
    """
    sound_ratio = sensors["sound"] / 100.0

    weight = 1.05 - (0.45 * sound_ratio)
    threshold_low = int(70 + 60 * sound_ratio)
    threshold_high = int(140 + 80 * sound_ratio)

    return {
        "weight": round(weight, 3),
        "threshold_low": threshold_low,
        "threshold_high": threshold_high
    }


def create_sd_payload(image_b64, prompt, sensors):
    control = calculate_controlnet_settings(sensors)

    return {
        "prompt": prompt,
        "negative_prompt": (
            " watermark, logo, illustration, anime, "
            "fantasy concept art, oversaturated colors, unrealistic proportions"
        ),
        "steps": 30,
        "width": 512,
        "height": 512,
        "batch_size": 1,
        "n_iter": 1,

        "save_images": True,

        "override_settings": {
            "sd_vae": "vae-ft-mse-840000-ema-pruned.safetensors",
        },
        "override_settings_restore_afterwards": True,

        # 必要に応じて固定または受信ごとに記録する
        "seed": -1,

        #色の濃さ(プロンプトへの追従度をコントロール)するパラメータ。  
        # →https://aismiley.co.jp/ai_news/stable-diffusion-cfg-scale/　を参照
        "cfg_scale": 8.0,

        "alwayson_scripts": {
            "ControlNet": {
                "args": [
                    {
                        "enabled": True,

                        # 新しいControlNet拡張では通常image。
                        # 古い版で動かない場合はinput_imageを確認。
                        "image": image_b64,

                        "module": "canny",
                        "model": CONTROLNET_MODEL,
                        "weight": control["weight"],
                        "resize_mode": "Crop and Resize",
                        "low_vram": False,
                        "processor_res": 512,
                        "threshold_a": control["threshold_low"],
                        "threshold_b": control["threshold_high"],
                        "guidance_start": 0.0,
                        "guidance_end": 0.8,
                        "control_mode": "Balanced",
                        "pixel_perfect": True
                    }
                ]
            }
        }
    }


def request_stable_diffusion(payload):
    response = requests.post(
        SD_TXT2IMG_URL,
        json=payload,
        timeout=(
            CONNECT_TIMEOUT_SECONDS,
            GENERATION_TIMEOUT_SECONDS
        )
    )

    response.raise_for_status()

    try:
        response_data = response.json()
    except requests.exceptions.JSONDecodeError as error:
        raise RuntimeError(
            "Stable Diffusion returned a non-JSON response"
        ) from error

    if not isinstance(response_data, dict):
        raise RuntimeError(
            "Stable Diffusion returned an invalid JSON structure"
        )

    images = response_data.get("images")

    if not isinstance(images, list) or not images:
        detail = (
            response_data.get("detail")
            or response_data.get("error")
            or "No generated image returned"
        )
        raise RuntimeError(str(detail))

    generated_image_b64 = images[0]

    if not isinstance(generated_image_b64, str):
        raise RuntimeError(
            "Stable Diffusion returned an invalid image"
        )

    return generated_image_b64, response_data.get("info")


def prepare_output_image(generated_image_b64):
    """
    A1111の生成画像をディスプレイ解像度へ変換する。
    """
    if generated_image_b64.startswith("data:"):
        generated_image_b64 = generated_image_b64.split(",", 1)[1]

    try:
        image_data = base64.b64decode(
            generated_image_b64,
            validate=True
        )
    except (binascii.Error, ValueError) as error:
        raise RuntimeError(
            "Generated image is not valid Base64"
        ) from error

    try:
        with Image.open(io.BytesIO(image_data)) as source:
            source.load()
            image = source.convert("RGB")
    except (UnidentifiedImageError, OSError) as error:
        raise RuntimeError(
            "Stable Diffusion returned invalid image data"
        ) from error

    image_resized = ImageOps.fit(
        image,
        OUTPUT_SIZE,
        method=Image.Resampling.LANCZOS
    )

    output = io.BytesIO()
    image_resized.save(
        output,
        format="JPEG",
        quality=85,
        optimize=True
    )

    return base64.b64encode(
        output.getvalue()
    ).decode("ascii")


@app.errorhandler(413)
def payload_too_large(_error):
    return json_error("Request body is too large", 413)


@app.route("/health", methods=["GET"])
def health():
    """
    Pi側からFlaskサーバーの存在だけを確認するためのエンドポイント。
    """
    return jsonify({
        "status": "ok"
    })


@app.route("/generate", methods=["POST"])
def process_image():
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return json_error(
            "Request body must be a JSON object",
            400
        )

    sensors_raw = data.get("sensors")
    image_b64_raw = data.get("image")

    if not isinstance(sensors_raw, dict):
        return json_error(
            "'sensors' must be a JSON object",
            400
        )

    try:
        sensors = normalize_sensors(sensors_raw)
        input_image_b64 = validate_input_image(image_b64_raw)
    except ValueError as error:
        return json_error(str(error), 400)

    if not generation_lock.acquire(blocking=False):
        return json_error(
            "Generation is already in progress",
            429,
            retry_after_seconds=5
        )

    try:
        # OpenAI API（失敗時は自動フォールバック）でプロンプト生成
        time_ctx = get_time_context()
        prompt = generate_prompt_with_openai(sensors, time_ctx)
        payload = create_sd_payload(input_image_b64, prompt, sensors)

        logging.info("Sensors: %s", sensors)
        logging.info("Final Prompt: %s", prompt)
        logging.info("Requesting Stable Diffusion...")

        generated_image_b64, generation_info = request_stable_diffusion(payload)
        output_b64 = prepare_output_image(generated_image_b64)

        return jsonify({
            "image": output_b64,
            "prompt": prompt,
            "sensors": sensors,
            "controlnet": calculate_controlnet_settings(sensors),
            "generation_info": generation_info
        })

    except requests.Timeout:
        logging.exception("Stable Diffusion timed out")
        return json_error(
            "Stable Diffusion timed out",
            504
        )

    except requests.ConnectionError:
        logging.exception(
            "Could not connect to Stable Diffusion"
        )
        return json_error(
            "Could not connect to Stable Diffusion",
            503
        )

    except requests.HTTPError as error:
        status_code = (
            error.response.status_code
            if error.response is not None
            else None
        )

        response_text = (
            error.response.text[:1000]
            if error.response is not None
            else ""
        )

        logging.error(
            "Stable Diffusion HTTP error: status=%s body=%s",
            status_code,
            response_text
        )

        return json_error(
            "Stable Diffusion returned an HTTP error",
            502,
            upstream_status=status_code
        )

    except requests.RequestException:
        logging.exception(
            "Stable Diffusion request failed"
        )
        return json_error(
            "Stable Diffusion request failed",
            502
        )

    except RuntimeError as error:
        logging.exception(
            "Stable Diffusion response processing failed"
        )
        return json_error(str(error), 502)

    except Exception:
        logging.exception("Unexpected server error")
        return json_error(
            "Internal server error",
            500
        )

    finally:
        generation_lock.release()


# ファイルの末尾を以下のように書き換えます

if __name__ == "__main__":
    from waitress import serve

    port = int(os.getenv("FLASK_PORT", "5000"))
    threads = int(os.getenv("WAITRESS_THREADS", "6"))

    logging.info("Starting Waitress server on http://0.0.0.0:%s (threads: %s)", port, threads)
    
    serve(
        app,
        host="0.0.0.0",
        port=port,
        threads=threads,
        # 受信可能な最大ボディサイズ（バイト単位）。8MBに設定
        max_request_body_size=8 * 1024 * 1024
    )
