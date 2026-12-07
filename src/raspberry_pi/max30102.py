"""MAX30102 pulse sensor driver for Raspberry Pi.

The module is connected to I2C bus 1 at address 0x57. This driver measures
heart rate only; it deliberately does not claim to provide medical-grade SpO2
measurements.
"""

from __future__ import annotations

from statistics import median
import time
from typing import Optional, Protocol


class I2CBus(Protocol):
    def read_byte_data(self, address: int, register: int) -> int: ...
    def write_byte_data(self, address: int, register: int, value: int) -> None: ...
    def read_i2c_block_data(self, address: int, register: int, length: int) -> list[int]: ...
    def close(self) -> None: ...


class MAX30102Error(RuntimeError):
    """Raised when the MAX30102 cannot be read reliably."""


class MAX30102:
    """Minimal I2C driver and non-medical heart-rate estimator for MAX30102."""

    I2C_ADDRESS = 0x57
    SAMPLE_RATE = 100
    FINGER_THRESHOLD = 10_000
    _last_estimate_info: dict[str, float | int] = {}

    REG_FIFO_WR_PTR = 0x04
    REG_OVF_COUNTER = 0x05
    REG_FIFO_RD_PTR = 0x06
    REG_FIFO_DATA = 0x07
    REG_FIFO_CONFIG = 0x08
    REG_MODE_CONFIG = 0x09
    REG_SPO2_CONFIG = 0x0A
    REG_LED1_PA = 0x0C
    REG_LED2_PA = 0x0D
    REG_PART_ID = 0xFF

    def __init__(self, bus: int = 1, address: int = I2C_ADDRESS, bus_device: Optional[I2CBus] = None) -> None:
        self.address = address
        self._owns_bus = bus_device is None
        self._bus = bus_device if bus_device is not None else self._open_bus(bus)
        self._configured = False
        self.last_signal_info: dict[str, float | int | None] = {}

    @staticmethod
    def _open_bus(bus_number: int) -> I2CBus:
        try:
            from smbus2 import SMBus
        except ImportError:
            try:
                from smbus import SMBus  # type: ignore[no-redef]
            except ImportError as exc:
                raise MAX30102Error(
                    "smbus2 が必要です。`sudo apt install python3-smbus` または "
                    "`python3 -m pip install smbus2` を実行してください。"
                ) from exc
        return SMBus(bus_number)

    def close(self) -> None:
        if self._owns_bus:
            self._bus.close()

    def initialize(self) -> None:
        """Reset the sensor and configure 100 samples/s RED+IR FIFO mode."""
        try:
            part_id = self._bus.read_byte_data(self.address, self.REG_PART_ID)
            if part_id != 0x15:
                raise MAX30102Error(f"MAX30102 が見つかりません (PART_ID=0x{part_id:02X})")

            self._bus.write_byte_data(self.address, self.REG_MODE_CONFIG, 0x40)
            time.sleep(0.05)
            self._bus.write_byte_data(self.address, self.REG_FIFO_WR_PTR, 0)
            self._bus.write_byte_data(self.address, self.REG_OVF_COUNTER, 0)
            self._bus.write_byte_data(self.address, self.REG_FIFO_RD_PTR, 0)
            # Average 1 sample, rollover disabled, FIFO almost-full at 17.
            # 平均化を4回にすると実効FIFOレートが25Hzになり、心拍判定に必要な
            # 波形サンプル数を確保できないため、100Hzのまま取得する。
            self._bus.write_byte_data(self.address, self.REG_FIFO_CONFIG, 0x0F)
            # SpO2 mode enables both RED and IR LEDs.
            self._bus.write_byte_data(self.address, self.REG_MODE_CONFIG, 0x03)
            # ADC range 4096nA, 411us pulse width, 100 samples/s.
            self._bus.write_byte_data(self.address, self.REG_SPO2_CONFIG, 0x27)
            # About 7mA LED current. Increase only if readings are too small.
            self._bus.write_byte_data(self.address, self.REG_LED1_PA, 0x24)
            self._bus.write_byte_data(self.address, self.REG_LED2_PA, 0x24)
            self._configured = True
        except OSError as exc:
            raise MAX30102Error(
                "MAX30102 とI2C通信できません。配線と `i2cdetect -y 1` を確認してください。"
            ) from exc

    def read_samples(self) -> list[tuple[int, int]]:
        """Drain the FIFO and return ``(red, infrared)`` samples."""
        if not self._configured:
            self.initialize()
        try:
            write_ptr = self._bus.read_byte_data(self.address, self.REG_FIFO_WR_PTR)
            read_ptr = self._bus.read_byte_data(self.address, self.REG_FIFO_RD_PTR)
            count = (write_ptr - read_ptr) & 0x1F
            samples = []
            for _ in range(count):
                raw = self._bus.read_i2c_block_data(self.address, self.REG_FIFO_DATA, 6)
                red = ((raw[0] << 16) | (raw[1] << 8) | raw[2]) & 0x3FFFF
                infrared = ((raw[3] << 16) | (raw[4] << 8) | raw[5]) & 0x3FFFF
                samples.append((red, infrared))
            return samples
        except OSError as exc:
            raise MAX30102Error("MAX30102 のFIFO読み取りに失敗しました。") from exc

    def read_bpm(self, sample_seconds: float = 8.0) -> Optional[float]:
        """Measure BPM over a short window, or return ``None`` when unreliable."""
        if sample_seconds < 3.0:
            raise ValueError("sample_seconds は3秒以上にしてください。")

        # 撮影間隔が長い場合でも、前回のFIFO状態を引き継がず確実に測定モードへ戻す。
        self.initialize()
        infrared_values: list[int] = []
        deadline = time.monotonic() + sample_seconds
        while time.monotonic() < deadline:
            infrared_values.extend(infrared for _, infrared in self.read_samples())
            time.sleep(0.02)

        if len(infrared_values) < self.SAMPLE_RATE * 3:
            self.last_signal_info = {"samples": len(infrared_values), "bpm": None}
            return None
        mean_ir = sum(infrared_values) / len(infrared_values)
        signal_range = max(infrared_values) - min(infrared_values)
        if mean_ir < self.FINGER_THRESHOLD:
            self.last_signal_info = {
                "samples": len(infrared_values),
                "mean_ir": round(mean_ir),
                "range_ir": signal_range,
                "bpm": None,
            }
            return None

        bpm = self._estimate_bpm(infrared_values)
        self.last_signal_info = {
            "samples": len(infrared_values),
            "mean_ir": round(mean_ir),
            "range_ir": signal_range,
            **self._last_estimate_info,
            "bpm": bpm,
        }
        return bpm

    @classmethod
    def _estimate_bpm(cls, values: list[int]) -> Optional[float]:
        """Estimate rate from IR peaks after a moving-average DC removal."""
        # 指を置いた直後は反射量が大きく変わるため、安定するまでの2秒を除外する。
        settle_samples = min(cls.SAMPLE_RATE * 2, len(values) // 4)
        values = values[settle_samples:]
        if len(values) < cls.SAMPLE_RATE * 3:
            cls._last_estimate_info = {"usable_samples": len(values)}
            return None

        # 5サンプル平均で高周波ノイズを抑える。
        smoothed = []
        for index in range(len(values)):
            start = max(0, index - 2)
            end = min(len(values), index + 3)
            smoothed.append(sum(values[start:end]) / (end - start))

        # 指の位置ずれによるゆっくりした明るさの変化を除去する。0.75秒程度の
        # ベースラインを使うことで、心拍周期（通常0.5〜1.5秒）を残す。
        baseline_width = 75
        centered: list[float] = []
        for index, value in enumerate(smoothed):
            start = max(0, index - baseline_width)
            end = min(len(smoothed), index + baseline_width + 1)
            centered.append(value - (sum(smoothed[start:end]) / (end - start)))

        # 最大値・最小値ではなく中央値絶対偏差を使う。指を置いた瞬間などの
        # 大きな外れ値があっても、通常の脈波のしきい値を押し上げない。
        signal_median = median(centered)
        median_absolute_deviation = median(
            abs(value - signal_median) for value in centered
        )
        # PPGの脈波は直流成分に比べて小さいため、MADの1.5倍を採用する。
        # 3倍では指先で取得した微弱な脈波を見逃すことがあった。
        threshold = max(median_absolute_deviation * 1.5, 50.0)
        min_distance = int(cls.SAMPLE_RATE * 60 / 200)

        def estimate_for_polarity(
            signal: list[float],
        ) -> tuple[Optional[float], int, int, float]:
            peaks: list[int] = []
            for index in range(1, len(signal) - 1):
                is_peak = (
                    signal[index] > threshold
                    and signal[index] >= signal[index - 1]
                    and signal[index] > signal[index + 1]
                )
                if not is_peak:
                    continue
                if not peaks or index - peaks[-1] >= min_distance:
                    peaks.append(index)
                elif signal[index] > signal[peaks[-1]]:
                    peaks[-1] = index

            intervals = [
                later - earlier
                for earlier, later in zip(peaks, peaks[1:])
                if int(cls.SAMPLE_RATE * 60 / 220) <= later - earlier <= int(cls.SAMPLE_RATE * 60 / 35)
            ]
            if len(intervals) < 2:
                return None, len(peaks), len(intervals), 0.0
            bpm = 60 * cls.SAMPLE_RATE / median(intervals)
            variation = max(intervals) - min(intervals)
            return bpm, len(peaks), len(intervals), variation

        positive = estimate_for_polarity(centered)
        negative = estimate_for_polarity([-value for value in centered])
        cls._last_estimate_info = {
            "usable_samples": len(values),
            "threshold": round(threshold),
            "positive_peaks": positive[1],
            "positive_intervals": positive[2],
            "negative_peaks": negative[1],
            "negative_intervals": negative[2],
        }
        candidates = [
            result
            for result in (positive, negative)
            if result[0] is not None and 35 <= result[0] <= 220
        ]
        if not candidates:
            return None
        bpm, _, interval_count, _ = max(candidates, key=lambda item: (item[2], -item[3]))
        cls._last_estimate_info["intervals_used"] = interval_count
        return round(bpm, 1)
