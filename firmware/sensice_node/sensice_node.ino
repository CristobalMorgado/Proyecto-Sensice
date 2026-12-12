/*
 * ==============================================================================
 * SensIce — Firmware Nodo IoT de Monitoreo de Cadena de Frío
 * Placa objetivo: Arduino UNO R4 WiFi (Renesas RA4M1 + ESP32-S3 Firmware >= 0.6.1)
 *
 * Hardware conectado:
 *   - Sonda DS18B20 sumergible en PIN_DS18B20 (D4) con pull-up 4.7 kOhm a 5V
 *   - Detección de corte 220V en PIN_POWER_SENSE (D7, INPUT_PULLUP a GND)
 *   - Respaldo UPS continuo: 18650 Battery Shield V3 -> USB-C
 *
 * Características:
 *   - Comunicación cifrada HTTPS (TLS puerto 443) hacia Render con X-API-Key
 *   - Conmutación automática Wi-Fi Principal -> Hotspot de respaldo
 *   - Despertar controlado (cold-start warm-up) para Render Free Tier
 *   - Envío inmediato ante corte o restauración de energía (debounce 500 ms)
 *   - Indicador visual en vivo en la Matriz LED 12x8 integrada
 *   - Sin exposición de claves Wi-Fi ni API Key en el Monitor Serie (OWASP)
 * ==============================================================================
 */

#include <Arduino.h>
#include <WiFiS3.h>
#include <WiFiSSLClient.h>
#include <Arduino_LED_Matrix.h>
#include <OneWire.h>
#include <DallasTemperature.h>

#include "config.h"

#ifndef SENSICE_CONFIG_PATH
#define SENSICE_CONFIG_PATH "/api/v1/lecturas/config/"
#endif

// ------------------------------------------------------------------------------
// Constantes de operación y tiempos de espera
// ------------------------------------------------------------------------------
static const unsigned long WIFI_CONNECT_TIMEOUT_MS = 12000UL;
static const unsigned long DHCP_WAIT_TIMEOUT_MS    = 6000UL;
static const unsigned long HEALTH_TIMEOUT_MS       = 55000UL; // Soporta cold-start de Render Free
static const unsigned long POST_TIMEOUT_MS         = 45000UL;
static const unsigned long CONFIG_TIMEOUT_MS       = 15000UL;
static const unsigned long CONFIG_POLL_INTERVAL_MS = 20000UL; // Revisa cambios remotos si intervalo > 30 s
static const unsigned long MIN_REMOTE_INTERVAL_MS  = 5000UL;
static const unsigned long MAX_REMOTE_INTERVAL_MS  = 1800000UL;
static const unsigned long POWER_POLL_INTERVAL_MS  = 250UL;
static const uint8_t       POWER_DEBOUNCE_TICKS    = 2;       // 2 x 250 ms = 500 ms estable
static const uint8_t       SENSOR_MAX_RETRIES      = 3;

// ------------------------------------------------------------------------------
// Íconos de estado para la Matriz LED 12x8 integrada del Arduino UNO R4 WiFi
// ------------------------------------------------------------------------------
static const uint32_t FRAME_WIFI[3]      = { 0x1F86068F, 0x130C0600, 0x90060060 };
static const uint32_t FRAME_OK[3]        = { 0x00000600, 0xC6183301, 0xE00C0000 };
static const uint32_t FRAME_WARN[3]      = { 0x06006006, 0x00600600, 0x00060060 };
static const uint32_t FRAME_CRIT[3]      = { 0x30C1980F, 0x00600600, 0xF019830C };
static const uint32_t FRAME_POWER_CUT[3] = { 0x0380700E, 0x01FC0380, 0x700E0180 };

// ------------------------------------------------------------------------------
// Objetos globales de hardware y red
// ------------------------------------------------------------------------------
OneWire oneWire(PIN_DS18B20);
DallasTemperature sensors(&oneWire);
ArduinoLEDMatrix matrix;
WiFiSSLClient sslClient;

// ------------------------------------------------------------------------------
// Estado interno no bloqueante
// ------------------------------------------------------------------------------
unsigned long currentTelemetryIntervalMs = TELEMETRY_INTERVAL_MS;
unsigned long lastTelemetryMs            = 0;
unsigned long lastConfigPollMs           = 0;
unsigned long lastPowerPollMs            = 0;
bool          lastPowerNormal            = true;
bool          candidatePower             = true;
uint8_t       powerStableCount           = 0;
bool          firstSendPending           = true;

// ------------------------------------------------------------------------------
// Utilidades de matriz LED y validación de configuración
// ------------------------------------------------------------------------------
void showMatrixIcon(const uint32_t frame[3]) {
  matrix.loadFrame(frame);
}

bool hasPlaceholderConfig() {
  if (strcmp(WIFI_PRIMARY_SSID, "NOMBRE_DE_TU_WIFI") == 0 || strlen(WIFI_PRIMARY_SSID) == 0) {
    return true;
  }
  if (strcmp(SENSICE_API_KEY, "PEGA_AQUI_TU_API_KEY_DE_VET_COOLER_01") == 0 || strlen(SENSICE_API_KEY) < 16) {
    return true;
  }
  return false;
}

// ------------------------------------------------------------------------------
// Lectura confiable del pin de energía y de la sonda DS18B20
// ------------------------------------------------------------------------------
bool readPowerNormalRaw() {
  // INPUT_PULLUP: LOW (conectado a GND) = NORMAL | HIGH (abierto) = CORTE_220V
  return digitalRead(PIN_POWER_SENSE) == LOW;
}

bool readTemperatureCelsius(float &outTempC) {
  for (uint8_t attempt = 1; attempt <= SENSOR_MAX_RETRIES; attempt++) {
    sensors.requestTemperatures();
    float reading = sensors.getTempCByIndex(0);

    // Filtra desconexión (-127 C) y valores fuera del rango físico del DS18B20 (-55 a +125 C)
    if (reading != DEVICE_DISCONNECTED_C && reading >= -55.0f && reading <= 125.0f) {
      outTempC = reading;
      return true;
    }

    Serial.print("[SENSOR] Lectura invalida en intento ");
    Serial.print(attempt);
    Serial.print("/");
    Serial.println(SENSOR_MAX_RETRIES);
    delay(400);
  }
  return false;
}

// ------------------------------------------------------------------------------
// Gestión de conexión Wi-Fi con respaldo automático (Principal -> Hotspot)
// ------------------------------------------------------------------------------
bool tryConnectSingleNetwork(const char *ssid, const char *password, const char *label) {
  if (ssid == nullptr || strlen(ssid) == 0) {
    return false;
  }

  Serial.print("[WIFI] Conectando a red ");
  Serial.print(label);
  Serial.print(" (");
  Serial.print(ssid);
  Serial.println(")...");

  showMatrixIcon(FRAME_WIFI);
  WiFi.disconnect();
  delay(250);
  WiFi.begin(ssid, password);

  unsigned long startMs = millis();
  while (WiFi.status() != WL_CONNECTED && (millis() - startMs) < WIFI_CONNECT_TIMEOUT_MS) {
    delay(400);
    Serial.print(".");
  }
  Serial.println();

  if (WiFi.status() != WL_CONNECTED) {
    Serial.print("[WIFI] No se logro asociar a ");
    Serial.println(label);
    return false;
  }

  // Espera breve a que DHCP entregue una IP valida (peculiaridad conocida de WiFiS3)
  unsigned long dhcpStart = millis();
  while (WiFi.localIP() == IPAddress(0, 0, 0, 0) && (millis() - dhcpStart) < DHCP_WAIT_TIMEOUT_MS) {
    delay(250);
  }

  if (WiFi.localIP() == IPAddress(0, 0, 0, 0)) {
    Serial.println("[WIFI] Conectado sin IP DHCP valida.");
    return false;
  }

  Serial.print("[WIFI] Conectado OK. IP local: ");
  Serial.print(WiFi.localIP());
  Serial.print(" | RSSI: ");
  Serial.print(WiFi.RSSI());
  Serial.println(" dBm");
  return true;
}

bool ensureWifiConnected() {
  if (WiFi.status() == WL_CONNECTED && WiFi.localIP() != IPAddress(0, 0, 0, 0)) {
    return true;
  }

  if (tryConnectSingleNetwork(WIFI_PRIMARY_SSID, WIFI_PRIMARY_PASS, "Principal")) {
    return true;
  }

  if (strlen(WIFI_BACKUP_SSID) > 0) {
    Serial.println("[WIFI] Activando respaldo automatico (Hotspot)...");
    if (tryConnectSingleNetwork(WIFI_BACKUP_SSID, WIFI_BACKUP_PASS, "Respaldo")) {
      return true;
    }
  }

  showMatrixIcon(FRAME_WARN);
  return false;
}

// ------------------------------------------------------------------------------
// Lectura segura de respuesta HTTP (código de estado + extracto del cuerpo)
// ------------------------------------------------------------------------------
int readHttpResponse(unsigned long timeoutMs, String &bodyPreview) {
  int statusCode = -1;
  bodyPreview = "";

  unsigned long startMs = millis();
  String statusLine = "";

  // 1. Esperar primera línea HTTP (ej: "HTTP/1.1 200 OK")
  while ((millis() - startMs) < timeoutMs) {
    if (sslClient.available()) {
      statusLine = sslClient.readStringUntil('\n');
      statusLine.trim();
      break;
    }
    if (!sslClient.connected()) {
      break;
    }
    delay(20);
  }

  if (statusLine.startsWith("HTTP/")) {
    int firstSpace = statusLine.indexOf(' ');
    if (firstSpace > 0) {
      statusCode = statusLine.substring(firstSpace + 1).toInt();
    }
  }

  // 2. Descartar cabeceras hasta la línea en blanco
  bool headersDone = false;
  unsigned long lastDataMs = millis();
  while ((millis() - lastDataMs) < 5000UL && (sslClient.connected() || sslClient.available())) {
    if (!sslClient.available()) {
      delay(10);
      continue;
    }
    lastDataMs = millis();
    if (!headersDone) {
      String headerLine = sslClient.readStringUntil('\n');
      headerLine.trim();
      if (headerLine.length() == 0) {
        headersDone = true;
      }
    } else {
      char c = static_cast<char>(sslClient.read());
      if (bodyPreview.length() < 512) {
        bodyPreview += c;
      }
    }
  }

  sslClient.stop();
  return statusCode;
}

// ------------------------------------------------------------------------------
// Warm-up inicial para despertar Render Free Tier (/api/v1/health/)
// ------------------------------------------------------------------------------
void wakeUpRenderBackend() {
  if (!ensureWifiConnected()) {
    return;
  }

  Serial.println("[HTTPS] Verificando disponibilidad del servidor SensIce (puede tardar si Render dormia)...");
  sslClient.stop();
  if (!sslClient.connect(SENSICE_SERVER_HOST, SENSICE_SERVER_PORT)) {
    Serial.println("[HTTPS] No se pudo abrir sesion TLS en warm-up; se reintentara al enviar telemetria.");
    return;
  }

  sslClient.print("GET ");
  sslClient.print(SENSICE_HEALTH_PATH);
  sslClient.println(" HTTP/1.1");
  sslClient.print("Host: ");
  sslClient.println(SENSICE_SERVER_HOST);
  sslClient.println("User-Agent: SensIce-ArduinoR4/1.0");
  sslClient.println("Connection: close");
  sslClient.println();

  String body = "";
  int code = readHttpResponse(HEALTH_TIMEOUT_MS, body);
  Serial.print("[HTTPS] Health check -> HTTP ");
  Serial.println(code);
}

// ------------------------------------------------------------------------------
// Sincronización remota del intervalo de medición configurado por el ADMIN en web
// ------------------------------------------------------------------------------
void applyRemoteIntervalFromJson(const String &body) {
  const char *key = "\"intervalo_envio_segundos\"";
  int keyIdx = body.indexOf(key);
  if (keyIdx < 0) {
    return;
  }
  int colonIdx = body.indexOf(':', keyIdx + static_cast<int>(strlen(key)));
  if (colonIdx < 0) {
    return;
  }
  int pos = colonIdx + 1;
  while (pos < static_cast<int>(body.length()) && (body.charAt(pos) == ' ' || body.charAt(pos) == '\t')) {
    pos++;
  }
  long parsedSec = body.substring(pos).toInt();
  if (parsedSec < 5 || parsedSec > 1800) {
    return;
  }
  unsigned long nextMs = static_cast<unsigned long>(parsedSec) * 1000UL;
  if (nextMs < MIN_REMOTE_INTERVAL_MS || nextMs > MAX_REMOTE_INTERVAL_MS) {
    return;
  }
  if (nextMs != currentTelemetryIntervalMs) {
    currentTelemetryIntervalMs = nextMs;
    Serial.print("[CONFIG] Frecuencia actualizada remotamente desde la web: cada ");
    Serial.print(parsedSec);
    Serial.println(" s");
  }
}

void pollRemoteConfig() {
  if (!ensureWifiConnected()) {
    return;
  }
  sslClient.stop();
  if (!sslClient.connect(SENSICE_SERVER_HOST, SENSICE_SERVER_PORT)) {
    return;
  }
  sslClient.print("GET ");
  sslClient.print(SENSICE_CONFIG_PATH);
  sslClient.println(" HTTP/1.1");
  sslClient.print("Host: ");
  sslClient.println(SENSICE_SERVER_HOST);
  sslClient.println("User-Agent: SensIce-ArduinoR4/1.1");
  sslClient.println("Accept: application/json");
  sslClient.print("X-API-Key: ");
  sslClient.println(SENSICE_API_KEY);
  sslClient.println("Connection: close");
  sslClient.println();

  String body = "";
  int code = readHttpResponse(CONFIG_TIMEOUT_MS, body);
  if (code == 200) {
    applyRemoteIntervalFromJson(body);
  }
}

// ------------------------------------------------------------------------------
// Envío HTTPS POST de telemetría hacia /api/v1/lecturas/
// ------------------------------------------------------------------------------
bool sendTelemetryReading(float tempC, bool isPowerNormal, const char *reason) {
  if (!ensureWifiConnected()) {
    Serial.println("[ERROR] Sin conexion Wi-Fi; envio pospuesto.");
    return false;
  }

  const char *estadoEnergia = isPowerNormal ? "NORMAL" : "CORTE_220V";

  // Construcción segura de JSON sin fragmentar memoria heap
  char payload[192];
  int payloadLen = snprintf(
    payload,
    sizeof(payload),
    "{\"codigo_equipo\":\"%s\",\"temperatura\":%.2f,\"estado_energia\":\"%s\"}",
    SENSICE_EQUIPMENT_CODE,
    tempC,
    estadoEnergia
  );

  if (payloadLen <= 0 || payloadLen >= static_cast<int>(sizeof(payload))) {
    Serial.println("[ERROR] Error al serializar trama JSON.");
    return false;
  }

  Serial.print("[TELEMETRIA] Motivo=");
  Serial.print(reason);
  Serial.print(" | Temp=");
  Serial.print(tempC, 2);
  Serial.print(" C | Energia=");
  Serial.println(estadoEnergia);

  for (uint8_t attempt = 1; attempt <= 2; attempt++) {
    sslClient.stop();
    if (!sslClient.connect(SENSICE_SERVER_HOST, SENSICE_SERVER_PORT)) {
      Serial.print("[HTTPS] Fallo conexion TLS intento ");
      Serial.print(attempt);
      Serial.println("/2.");
      if (attempt == 1) {
        delay(2500);
        ensureWifiConnected();
      }
      continue;
    }

    sslClient.print("POST ");
    sslClient.print(SENSICE_LECTURAS_PATH);
    sslClient.println(" HTTP/1.1");
    sslClient.print("Host: ");
    sslClient.println(SENSICE_SERVER_HOST);
    sslClient.println("User-Agent: SensIce-ArduinoR4/1.0");
    sslClient.println("Content-Type: application/json");
    sslClient.println("Accept: application/json");
    sslClient.print("X-API-Key: ");
    sslClient.println(SENSICE_API_KEY);
    sslClient.print("Content-Length: ");
    sslClient.println(payloadLen);
    sslClient.println("Connection: close");
    sslClient.println();
    sslClient.print(payload);

    String responseBody = "";
    int statusCode = readHttpResponse(POST_TIMEOUT_MS, responseBody);

    Serial.print("[HTTPS] Respuesta servidor -> HTTP ");
    Serial.println(statusCode);

    if (statusCode == 200 || statusCode == 201) {
      Serial.print("[HTTPS] Detalle: ");
      Serial.println(responseBody);

      // Aplica al vuelo cualquier cambio de frecuencia definido por el ADMIN en la web
      applyRemoteIntervalFromJson(responseBody);
      lastConfigPollMs = millis();

      // Actualiza Matriz LED según estado real confirmado por el servidor
      if (!isPowerNormal) {
        showMatrixIcon(FRAME_POWER_CUT);
      } else if (statusCode == 201 || responseBody.indexOf("\"CRITICO\"") >= 0) {
        showMatrixIcon(FRAME_CRIT);
      } else if (responseBody.indexOf("\"PREVENTIVO\"") >= 0) {
        showMatrixIcon(FRAME_WARN);
      } else {
        showMatrixIcon(FRAME_OK);
      }
      return true;
    }

    if (statusCode == 401) {
      Serial.println("[SEGURIDAD] HTTP 401: API Key rechazada. Revisa SENSICE_API_KEY en config.h.");
      showMatrixIcon(FRAME_CRIT);
      return false;
    }

    if (statusCode == 400) {
      Serial.print("[ERROR] HTTP 400 Trama rechazada: ");
      Serial.println(responseBody);
      showMatrixIcon(FRAME_WARN);
      return false;
    }

    if (attempt == 1) {
      Serial.println("[HTTPS] Reintentando envio en 3 segundos...");
      delay(3000);
    }
  }

  showMatrixIcon(FRAME_WARN);
  return false;
}

// ------------------------------------------------------------------------------
// Ciclo de lectura + despacho
// ------------------------------------------------------------------------------
void sampleAndDispatch(const char *reason, bool currentPowerNormal) {
  float tempC = 0.0f;
  if (!readTemperatureCelsius(tempC)) {
    Serial.println("[ERROR] Sonda DS18B20 no responde. No se envia lectura corrupta.");
    showMatrixIcon(FRAME_WARN);
    return;
  }

  sendTelemetryReading(tempC, currentPowerNormal, reason);
  lastTelemetryMs = millis();
}

// ------------------------------------------------------------------------------
// Setup principal
// ------------------------------------------------------------------------------
void setup() {
  Serial.begin(115200);
  delay(1500);

  matrix.begin();
  showMatrixIcon(FRAME_WIFI);

  Serial.println();
  Serial.println("=======================================================");
  Serial.println("   SensIce IoT — Nodo Arduino UNO R4 WiFi (HTTPS TLS)  ");
  Serial.println("=======================================================");

  if (hasPlaceholderConfig()) {
    Serial.println("[CONFIG] ERROR: Edita firmware/sensice_node/config.h con tu Wi-Fi y API Key.");
    showMatrixIcon(FRAME_CRIT);
    while (true) {
      delay(1000);
    }
  }

  pinMode(PIN_POWER_SENSE, INPUT_PULLUP);
  lastPowerNormal = readPowerNormalRaw();
  candidatePower  = lastPowerNormal;

  sensors.begin();
  sensors.setResolution(12);
  delay(500);

  int count = sensors.getDeviceCount();
  Serial.print("[SENSOR] Sondas DS18B20 detectadas: ");
  Serial.println(count);
  // Primera conversión de descarte para limpiar el registro inicial de 85.0 C del DS18B20
  sensors.requestTemperatures();
  delay(800);

  if (WiFi.status() == WL_NO_MODULE) {
    Serial.println("[WIFI] ERROR CRITICO: Modulo ESP32-S3 no detectado.");
    showMatrixIcon(FRAME_CRIT);
    while (true) {
      delay(1000);
    }
  }

  Serial.print("[WIFI] Firmware ESP32-S3: ");
  Serial.println(WiFi.firmwareVersion());
  Serial.print("[CONFIG] Equipo: ");
  Serial.print(SENSICE_EQUIPMENT_CODE);
  Serial.print(" | Destino: https://");
  Serial.print(SENSICE_SERVER_HOST);
  Serial.println(SENSICE_LECTURAS_PATH);

  ensureWifiConnected();
  wakeUpRenderBackend();
}

// ------------------------------------------------------------------------------
// Loop principal no bloqueante (vigila corte 220V cada 250 ms)
// ------------------------------------------------------------------------------
void loop() {
  unsigned long nowMs = millis();

  // 1. Envío inicial inmediato al encender (clave si hubo corte o reinicio)
  if (firstSendPending) {
    firstSendPending = false;
    lastPowerNormal = readPowerNormalRaw();
    sampleAndDispatch(lastPowerNormal ? "ARRANQUE_NORMAL" : "ARRANQUE_CORTE_220V", lastPowerNormal);
    return;
  }

  // 2. Vigilancia continua del estado de energía con debounce de 500 ms
  if ((nowMs - lastPowerPollMs) >= POWER_POLL_INTERVAL_MS) {
    lastPowerPollMs = nowMs;
    bool currentRaw = readPowerNormalRaw();

    if (currentRaw == candidatePower) {
      if (powerStableCount < POWER_DEBOUNCE_TICKS) {
        powerStableCount++;
      }
    } else {
      candidatePower = currentRaw;
      powerStableCount = 1;
    }

    if (powerStableCount >= POWER_DEBOUNCE_TICKS && candidatePower != lastPowerNormal) {
      lastPowerNormal = candidatePower;
      Serial.println(
        lastPowerNormal
          ? "[ENERGIA] Energia 220V restaurada -> enviando actualizacion inmediata..."
          : "[ENERGIA] CORTE 220V DETECTADO -> enviando alerta critica inmediata!"
      );
      sampleAndDispatch(lastPowerNormal ? "ENERGIA_RESTAURADA" : "CORTE_220V_INMEDIATO", lastPowerNormal);
      return;
    }
  }

  // 3. Si el intervalo configurado es largo (> 30 s), verifica cada 20 s si el ADMIN lo redujo en la web
  if (currentTelemetryIntervalMs > 30000UL && (nowMs - lastConfigPollMs) >= CONFIG_POLL_INTERVAL_MS) {
    lastConfigPollMs = nowMs;
    pollRemoteConfig();
  }

  // 4. Envío periódico de telemetría térmica (frecuencia dinámica sincronizada con la web)
  if ((nowMs - lastTelemetryMs) >= currentTelemetryIntervalMs) {
    sampleAndDispatch("PERIODICO", lastPowerNormal);
  }
}
