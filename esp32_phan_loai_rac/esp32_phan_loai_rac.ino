#include <WiFi.h>
#include <WiFiUdp.h>
#include <HTTPClient.h>

// ============================================================
// 1. CAU HINH WI-FI & TU DONG DO IP MAY TINH (UDP 5001)
// ============================================================
const char* WIFI_SSID = "VIETSET_TECH";
const char* WIFI_PASS = "vs68686868";

// IP du phong (se tu dong cap nhat bang UDP Broadcast khi ket noi Wi-Fi)
String serverHost = "192.168.1.72";
uint16_t serverPort = 5000;
const uint16_t DISCOVERY_PORT = 5001;
bool serverFound = false;
int httpFailCount = 0;
WiFiUDP udp;

// ============================================================
// 2. DINH NGHIA CHAN DUNG THEO SO DO wiring_diagram.html
// ============================================================
// 3 Cam bien sieu am HC-SR04
const int TRIG_PINS[3] = {13, 14, 26}; // SR04 #1 (Huu co), #2 (Vo co/Tai che), #3 (Con lai)
const int ECHO_PINS[3] = {12, 27, 25}; // Luu y: khong che sat SR04 #1 (D12) luc vua cap nguon

const char* BIN_KEYS[3]  = {"huu_co", "tai_che", "rac_con_lai"};
const char* BIN_NAMES[3] = {"Thung 1: Huu co", "Thung 2: Tai che / Vo co", "Thung 3: Con lai"};

// Chan dieu khien Transistor C1815 (qua tro 470 ohm vao chan B) de bat MOD0268
const int AUDIO_TRANS_PIN = 17; // D17
const int LED_PIN = 2;          // LED onboard ESP32 (bao ket noi / phat hien rac)

// ============================================================
// 3. THONG SO PHAT HIEN RAC & THOI GIAN PHAT LOA
// ============================================================
const unsigned long AUDIO_DURATION_MS   = 1700; // Bat nguon MOD0268 trong 1.7 giay (~0.4s boot + 1.3s "Xin cam on!")
const unsigned long COOLDOWN_MS         = 3000; // Nghi toi thieu 3 giay giua 2 lan cong diem
const unsigned long SERIAL_LOG_INT_MS   = 800;  // Gui log 3 cam bien qua USB Serial moi 0.8 giay
const unsigned long WIFI_LOG_INT_MS     = 1500; // Gui log 3 cam bien qua Wi-Fi moi 1.5 giay
const float DROP_DELTA_CM               = 6.0f; // Vat roi gan hon muc nen >= 6cm thi tinh
const float FALLBACK_TRIGGER_CM         = 18.0f;
const int REQUIRED_HITS                 = 2;    // Can 2 lan do lien tiep de chong nhieu
const int REQUIRED_CLEAR_HITS           = 3;

float baselineCm[3]     = {0, 0, 0};
float lastDistCm[3]     = {-1, -1, -1};
float lastLimitCm[3]    = {FALLBACK_TRIGGER_CM, FALLBACK_TRIGGER_CM, FALLBACK_TRIGGER_CM};
bool  occupied[3]       = {false, false, false};
int   hitCount[3]       = {0, 0, 0};
int   clearCount[3]     = {0, 0, 0};
unsigned long lastTriggerMs[3] = {0, 0, 0};

unsigned long dropSeq = 0;
bool audioActive = false;
unsigned long audioOffAtMs = 0;

// Do khoang cach 1 lan (cm), tra ve -1 neu loi / qua tam
float readSingleCm(int trigPin, int echoPin) {
  digitalWrite(trigPin, LOW);
  delayMicroseconds(2);
  digitalWrite(trigPin, HIGH);
  delayMicroseconds(10);
  digitalWrite(trigPin, LOW);

  unsigned long dur = pulseIn(echoPin, HIGH, 25000UL); // Timeout ~4.2m
  if (dur == 0) return -1.0f;

  float cm = (dur * 0.0343f) / 2.0f;
  if (cm < 2.0f || cm > 250.0f) return -1.0f;
  return cm;
}

// Lay trung vi 3 lan do de loai bo nhieu
float readMedianCm(int idx) {
  float samples[3];
  int valid = 0;
  for (int i = 0; i < 3; i++) {
    float v = readSingleCm(TRIG_PINS[idx], ECHO_PINS[idx]);
    if (v > 0) samples[valid++] = v;
    delay(12);
  }
  if (valid == 0) return -1.0f;
  if (valid == 1) return samples[0];
  if (valid == 2) return (samples[0] + samples[1]) * 0.5f;

  for (int i = 0; i < 2; i++) {
    for (int j = i + 1; j < 3; j++) {
      if (samples[j] < samples[i]) {
        float tmp = samples[i];
        samples[i] = samples[j];
        samples[j] = tmp;
      }
    }
  }
  return samples[1];
}

float computeTriggerLimit(int idx) {
  float lim = (baselineCm[idx] >= 10.0f)
                  ? min(baselineCm[idx] - DROP_DELTA_CM, 45.0f)
                  : FALLBACK_TRIGGER_CM;
  if (lim < 5.0f) lim = 5.0f;
  return lim;
}

void calibrateBins() {
  Serial.println("\n[CAL] Dang do khoang cach nen khi thung trong...");
  for (int i = 0; i < 3; i++) {
    float sum = 0.0f;
    int cnt = 0;
    for (int k = 0; k < 8; k++) {
      float d = readMedianCm(i);
      if (d >= 10.0f && d <= 150.0f) {
        sum += d;
        cnt++;
      }
      delay(30);
    }
    if (cnt >= 3) {
      baselineCm[i] = sum / cnt;
      lastLimitCm[i] = computeTriggerLimit(i);
      Serial.printf("  - %s: nen = %.1f cm (kich khi <= %.1f cm)\n",
                    BIN_NAMES[i], baselineCm[i], lastLimitCm[i]);
    } else {
      baselineCm[i] = 0.0f;
      lastLimitCm[i] = FALLBACK_TRIGGER_CM;
      Serial.printf("  - %s: dung nguong mac dinh <= %.1f cm\n",
                    BIN_NAMES[i], lastLimitCm[i]);
    }
  }
}

void discoverServer() {
  if (WiFi.status() != WL_CONNECTED) return;
  udp.begin(DISCOVERY_PORT);

  IPAddress bcast(255, 255, 255, 255);
  udp.beginPacket(bcast, DISCOVERY_PORT);
  udp.print("PHANLOAIRAC_DISCOVER");
  udp.endPacket();

  // Gui them broadcast theo subnet hien tai (ho tro hotspot dien thoai)
  IPAddress ip = WiFi.localIP();
  IPAddress subnetBcast(ip[0], ip[1], ip[2], 255);
  udp.beginPacket(subnetBcast, DISCOVERY_PORT);
  udp.print("PHANLOAIRAC_DISCOVER");
  udp.endPacket();

  unsigned long waitStart = millis();
  while (millis() - waitStart < 1200) {
    int pktLen = udp.parsePacket();
    if (pktLen > 0) {
      String msg = udp.readString();
      msg.trim();
      if (msg.startsWith("PHANLOAIRAC_OK:")) {
        serverHost = udp.remoteIP().toString();
        int p = msg.substring(15).toInt();
        if (p > 0) serverPort = (uint16_t)p;
        serverFound = true;
        httpFailCount = 0;
        Serial.printf("[DISCOVER] Tim thay may tinh tai %s:%u\n", serverHost.c_str(), serverPort);
        return;
      }
    }
    delay(20);
  }
}

void connectWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;
  if (String(WIFI_PASS) == "MAT_KHAU_WIFI" || String(WIFI_SSID).length() == 0) {
    return; // Chua dien mat khau Wi-Fi -> van chay binh thuong qua USB Serial
  }

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASS);
  Serial.printf("[WiFi] Dang ket noi %s", WIFI_SSID);

  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 10000) {
    delay(250);
    Serial.print(".");
    digitalWrite(LED_PIN, !digitalRead(LED_PIN));
  }

  if (WiFi.status() == WL_CONNECTED) {
    digitalWrite(LED_PIN, HIGH);
    Serial.printf("\n[WiFi] Da ket noi! IP ESP32: %s\n", WiFi.localIP().toString().c_str());
    serverFound = false;
    discoverServer();
  } else {
    digitalWrite(LED_PIN, LOW);
    Serial.println("\n[WiFi] Chua ket noi duoc, van gui log & su kien qua USB Serial.");
  }
}

// Bat Transistor C1815 trong 1.7 giay de MOD0268 phat file 001.mp3 ("Xin cam on!")
void triggerAudioThankYou() {
  digitalWrite(AUDIO_TRANS_PIN, HIGH);
  audioActive = true;
  audioOffAtMs = millis() + AUDIO_DURATION_MS;
  Serial.println("[AUDIO] Da bat C1815 cap nguon MOD0268 (1.7 giay)...");
}

void printSensorLogSerial() {
  Serial.printf(
      "SR04_LOG|%.1f,%.1f,%.1f,%d|%.1f,%.1f,%.1f,%d|%.1f,%.1f,%.1f,%d\n",
      lastDistCm[0], baselineCm[0], lastLimitCm[0], occupied[0] ? 1 : 0,
      lastDistCm[1], baselineCm[1], lastLimitCm[1], occupied[1] ? 1 : 0,
      lastDistCm[2], baselineCm[2], lastLimitCm[2], occupied[2] ? 1 : 0);
}

void sendSensorLogWiFi() {
  if (WiFi.status() != WL_CONNECTED) return;

  HTTPClient http;
  String url = String("http://") + serverHost + ":" + String(serverPort) + "/api/sensor_log";
  http.begin(url);
  http.setTimeout(1500);
  http.addHeader("Content-Type", "application/json");

  String payload = "{\"sensors\":[";
  for (int i = 0; i < 3; i++) {
    if (i > 0) payload += ",";
    payload += String("{\"id\":") + String(i + 1) +
               ",\"bin\":\"" + BIN_KEYS[i] +
               "\",\"dist\":" + String(lastDistCm[i], 1) +
               ",\"base\":" + String(baselineCm[i], 1) +
               ",\"limit\":" + String(lastLimitCm[i], 1) +
               ",\"occupied\":" + (occupied[i] ? "true" : "false") + "}";
  }
  payload += "]}";

  int code = http.POST(payload);
  if (code > 0) {
    httpFailCount = 0;
  } else {
    httpFailCount++;
    if (httpFailCount >= 3) {
      serverFound = false;
    }
  }
  http.end();
}

void sendBinDropToWeb(int idx, float distCm, unsigned long seq) {
  // Luon in ra USB Serial de app.py nhan ngay ke ca khi khong co Wi-Fi
  Serial.printf("SR04_DROP|%lu|%s|%.1f\n", seq, BIN_KEYS[idx], distCm);

  if (WiFi.status() != WL_CONNECTED) {
    return;
  }

  HTTPClient http;
  String url = String("http://") + serverHost + ":" + String(serverPort) + "/api/bin_drop";
  http.begin(url);
  http.setTimeout(2500);
  http.addHeader("Content-Type", "application/json");

  String payload = String("{\"bin\":\"") + BIN_KEYS[idx] +
                   "\",\"distance_cm\":" + String(distCm, 1) +
                   ",\"seq\":" + String(seq) + "}";

  int code = http.POST(payload);
  if (code > 0) {
    String resp = http.getString();
    Serial.printf("[HTTP %d] Gui thanh cong -> %s\n", code, resp.c_str());
  } else {
    Serial.printf("[HTTP ERROR] %s\n", http.errorToString(code).c_str());
  }
  http.end();
}

void setup() {
  Serial.begin(115200);
  delay(300);

  pinMode(AUDIO_TRANS_PIN, OUTPUT);
  digitalWrite(AUDIO_TRANS_PIN, LOW); // Tat MOD0268 luc khoi dong

  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, LOW);

  for (int i = 0; i < 3; i++) {
    pinMode(TRIG_PINS[i], OUTPUT);
    digitalWrite(TRIG_PINS[i], LOW);
    pinMode(ECHO_PINS[i], INPUT);
  }

  connectWiFi();
  calibrateBins();
  Serial.println("[READY] He thong cam bien thung rac san sang!");
}

void loop() {
  unsigned long now = millis();

  // 1. Tu dong ngat Transistor C1815 sau 1.7 giay phat am thanh
  if (audioActive && (long)(now - audioOffAtMs) >= 0) {
    digitalWrite(AUDIO_TRANS_PIN, LOW);
    audioActive = false;
    Serial.println("[AUDIO] Da ngat nguon MOD0268.");
  }

  // 2. Giu ket noi Wi-Fi & tu dong do IP may tinh (khi IP thay doi)
  static unsigned long lastWifiCheckMs = 0;
  if (WiFi.status() != WL_CONNECTED && now - lastWifiCheckMs > 15000) {
    lastWifiCheckMs = now;
    connectWiFi();
  }
  static unsigned long lastDiscoverMs = 0;
  if (WiFi.status() == WL_CONNECTED && !serverFound && now - lastDiscoverMs > 6000) {
    lastDiscoverMs = now;
    discoverServer();
  }

  // 3. Quet lan luot 3 cam bien HC-SR04
  for (int i = 0; i < 3; i++) {
    float dist = readMedianCm(i);
    lastDistCm[i] = dist;
    lastLimitCm[i] = computeTriggerLimit(i);

    if (dist < 0) continue;

    float triggerLimit = lastLimitCm[i];

    if (!occupied[i]) {
      if (dist <= triggerLimit) {
        hitCount[i]++;
        if (hitCount[i] >= REQUIRED_HITS && (now - lastTriggerMs[i] >= COOLDOWN_MS)) {
          occupied[i] = true;
          hitCount[i] = 0;
          clearCount[i] = 0;
          lastTriggerMs[i] = now;
          dropSeq++;

          Serial.printf("[DROP] Phat hien bo rac vao %s (dist=%.1f cm / limit=%.1f cm)\n",
                        BIN_NAMES[i], dist, triggerLimit);

          triggerAudioThankYou();
          printSensorLogSerial();
          sendBinDropToWeb(i, dist, dropSeq);
        }
      } else {
        hitCount[i] = 0;
      }
    } else {
      if (dist > triggerLimit + 3.0f) {
        clearCount[i]++;
        if (clearCount[i] >= REQUIRED_CLEAR_HITS) {
          occupied[i] = false;
          clearCount[i] = 0;
        }
      } else {
        clearCount[i] = 0;
      }
    }
  }

  // 4. Dinh ky day log 3 cam bien len USB Serial va Wi-Fi Web Dashboard
  static unsigned long lastSerialLogMs = 0;
  if (now - lastSerialLogMs >= SERIAL_LOG_INT_MS) {
    lastSerialLogMs = now;
    printSensorLogSerial();
  }

  static unsigned long lastWifiLogMs = 0;
  if (now - lastWifiLogMs >= WIFI_LOG_INT_MS) {
    lastWifiLogMs = now;
    sendSensorLogWiFi();
  }

  delay(40);
}
