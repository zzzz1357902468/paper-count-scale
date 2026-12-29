/*
 * 称重纸张计数装置 · 下位机固件（USB 串口称重桥）
 * ------------------------------------------------------------
 * 板卡：ESP32-C3（SuperMini / Dev Module 等，原生 USB 口接电脑）
 * 传感器：5 kg 单点式（平行梁）称重传感器 + HX711 模块（10 Hz、128 倍增益）
 *
 * 串口协议（115200 8N1，逐行 ASCII）：
 *   W,<克数>      每 0.1 s 一条，例如：W,499.030
 *   ERR,OVERLOAD  传感器饱和 / 未接好（电脑端会忽略此帧）
 *   INFO,...      状态信息，电脑端忽略
 * 电脑端按“同一纸种、同一批次前后两次读数之差 / 参考张数”自行标定；
 * 因此本固件只需保证：读数稳定、线性、噪声低。COUNTS_PER_GRAM 只影响
 * 上报克数的绝对准度，电脑用相对差值计数，不影响最终张数。
 *
 * 需要安装的库：Arduino IDE → 工具 → 管理库 → 搜索 “HX711”，
 *               安装 “HX711 by Bogdan Necula”（即常用的 bogde/HX711）。
 * 编译设置：开发板选 “ESP32C3 Dev Module”；USB CDC On Boot: Enabled。
 *
 * 接线（3.3 V 供电，ESP32-C3 的 IO 不耐 5 V）：
 *   HX711 VCC → ESP32-C3 3V3        HX711 GND → ESP32-C3 GND
 *   HX711 DT  → GPIO4（DOUT）        HX711 SCK → GPIO5
 *   传感器常见色序：红→E+、黑→E-、白→A-、绿→A+（以传感器标签为准）
 */

#include <HX711.h>

// ------------------------- 可按实际接线修改 -------------------------
static const uint8_t PIN_HX711_DOUT = 4;   // HX711 DT / DOUT → ESP32-C3 GPIO4
static const uint8_t PIN_HX711_SCK  = 5;   // HX711 SCK       → ESP32-C3 GPIO5

// 标定系数：每 1 克对应的原始码值（raw counts）。
// 你先按下面的“粗标定”测出来再改；不改也能在电脑端完成计数标定。
// 示例：空盘原始码 A0，放 500 g 砝码后 A1，则 COUNTS_PER_GRAM = (A1 - A0) / 500。
static const float COUNTS_PER_GRAM = 500.0f;

static const uint8_t  TARE_SAMPLES = 20;     // 开机自动去皮取平均的样本数（10 Hz 下约 2 s）
static const uint32_t WAIT_WARN_MS = 2000;   // 超过这么久没读到数据就提示一次
// -------------------------------------------------------------------

HX711 scale;
long tareOffset = 0;
bool tareOk = false;
uint32_t tLastFrameMs = 0;

// 读取一个原始码；失败返回 false。raw 为 24 位有符号补码（-8388608 ~ 8388607）。
static bool readRaw(long &raw) {
  if (!scale.is_ready()) return false;
  raw = scale.read();
  return true;
}

static bool saturated(long raw) {
  return raw >= 8388600L || raw <= -8388600L;
}

void setup() {
  Serial.begin(115200);
  // 给原生 USB 枚举留出时间（最长 3 s；用 UART 桥接板时 Serial 始终为真）
  uint32_t t0 = millis();
  while (!Serial && (millis() - t0) < 3000) {
    delay(10);
  }
  delay(300);

  // 10 Hz、128 倍增益是 HX711 上电默认状态；begin 会按默认参数就绪
  scale.begin(PIN_HX711_DOUT, PIN_HX711_SCK, 128);

  Serial.println(F("INFO,BOOT"));

  // 等待首个采样就绪（最长 5 s）
  t0 = millis();
  while (!scale.is_ready() && (millis() - t0) < 5000) {
    delay(5);
  }
  if (!scale.is_ready()) {
    Serial.println(F("ERR,TIMEOUT"));
    return;
  }

  // 开机自动去皮：连续取 TARE_SAMPLES 个原始码求平均，作为零点
  uint8_t got = 0;
  long sum = 0;
  t0 = millis();
  while (got < TARE_SAMPLES && (millis() - t0) < 8000) {
    long raw;
    if (readRaw(raw)) {
      if (saturated(raw)) {
        Serial.println(F("ERR,OVERLOAD"));
        return;
      }
      sum += raw;
      got++;
    }
  }
  if (got < TARE_SAMPLES) {
    Serial.println(F("ERR,TARE"));
    return;
  }
  tareOffset = sum / (long)got;
  tareOk = true;
  tLastFrameMs = millis();
  Serial.println(F("INFO,READY"));
}

void loop() {
  if (!tareOk) {
    // 初始化失败时每秒提示一次，便于在串口监视器里排查
    static uint32_t tLastErr = 0;
    if (millis() - tLastErr >= 1000) {
      tLastErr = millis();
      Serial.println(F("ERR,NOT_READY"));
    }
    delay(10);
    return;
  }

  long raw;
  if (readRaw(raw)) {
    if (saturated(raw)) {
      Serial.println(F("ERR,OVERLOAD"));
    } else {
      float grams = (float)(raw - tareOffset) / COUNTS_PER_GRAM;
      // 保留 3 位小数；0.1 s 一条，约 15–20 字节，115200 波特率绰绰有余
      Serial.print(F("W,"));
      Serial.println(grams, 3);
    }
    tLastFrameMs = millis();
  } else if (millis() - tLastFrameMs >= WAIT_WARN_MS) {
    // 2 s 内没有任何新采样：可能是 DOUT/SCK 接错、模块未上电或传感器断线
    Serial.println(F("ERR,NODATA"));
    tLastFrameMs = millis();
  }
}
