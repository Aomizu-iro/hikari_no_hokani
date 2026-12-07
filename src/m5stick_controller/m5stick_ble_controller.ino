#include <M5Unified.h>
#include <BleKeyboard.h>

// 3.3V駆動のアナログジョイスティックを直接つなぐ場合の配線。
constexpr int JOYSTICK_X_PIN = 26;   // VRx
constexpr int JOYSTICK_Y_PIN = 36;   // VRy
constexpr int JOYSTICK_SW_PIN = 0;   // SW（内部プルアップ）

constexpr char DEVICE_NAME[] = "Reconstructed Controller";
constexpr int CENTER = 2048;
constexpr int DEAD_ZONE = 850;
constexpr unsigned long REPEAT_INTERVAL_MS = 260;

BleKeyboard bleKeyboard(DEVICE_NAME, "Reconstructed Camera", 100);
bool previousButtonState = HIGH;
char previousDirection = '\0';
unsigned long lastDirectionSentAt = 0;

char readDirection() {
  const int x = analogRead(JOYSTICK_X_PIN);
  const int y = analogRead(JOYSTICK_Y_PIN);

  if (x < CENTER - DEAD_ZONE) return 'L';
  if (x > CENTER + DEAD_ZONE) return 'R';
  if (y < CENTER - DEAD_ZONE) return 'U';
  if (y > CENTER + DEAD_ZONE) return 'D';
  return '\0';
}

void sendKey(uint8_t key) {
  if (!bleKeyboard.isConnected()) return;
  bleKeyboard.write(key);
}

void sendDirection(char direction) {
  switch (direction) {
    case 'L': sendKey(KEY_LEFT_ARROW); break;
    case 'R': sendKey(KEY_RIGHT_ARROW); break;
    case 'U': sendKey(KEY_UP_ARROW); break;
    case 'D': sendKey(KEY_DOWN_ARROW); break;
  }
}

void turnOffDisplay() {
  // 展示中は画面を使わないため、表示を消灯して消費電力を抑える。
  M5.Display.setBrightness(0);
}

void setup() {
  auto config = M5.config();
  M5.begin(config);
  pinMode(JOYSTICK_SW_PIN, INPUT_PULLUP);
  analogReadResolution(12);
  bleKeyboard.begin();
  turnOffDisplay();
}

void loop() {
  M5.update();
  const unsigned long now = millis();
  const char direction = readDirection();
  if (direction == '\0') {
    previousDirection = '\0';
  } else if (direction != previousDirection || now - lastDirectionSentAt >= REPEAT_INTERVAL_MS) {
    sendDirection(direction);
    previousDirection = direction;
    lastDirectionSentAt = now;
  }

  const bool buttonState = digitalRead(JOYSTICK_SW_PIN);
  if (previousButtonState == HIGH && buttonState == LOW) sendKey(KEY_RETURN);
  previousButtonState = buttonState;

  delay(15);
}
