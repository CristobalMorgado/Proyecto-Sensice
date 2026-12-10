# Firmware Nodo IoT SensIce (`Arduino UNO R4 WiFi`)

Firmware modular para enviar telemetría térmica y detección de corte de energía hacia `https://sensice-web.onrender.com/api/v1/lecturas/` mediante **HTTPS (TLS 443)** y cabecera autenticada `X-API-Key`.

## 1. Mapa de Pines Verificado

| Señal | Componente | Pin Arduino UNO R4 WiFi | Detalle |
| :--- | :--- | :---: | :--- |
| `VCC` | Cable **Rojo** sonda DS18B20 | `5V` | Fila `50` (`10`) en protoboard |
| `DATA` | Cable **Amarillo** sonda DS18B20 | `4` (`D4`) | Fila `45` (`15`) + resistencia **`4.7 kΩ`** puenteada a `5V` |
| `GND` | Cable **Negro** sonda DS18B20 | `GND` | Fila `40` (`20`) en protoboard |
| Corte `220 V` | Jumper de estado energético | `7` (`D7`) | Modo `INPUT_PULLUP`: conectado a `GND` = `NORMAL`, abierto = `CORTE_220V` |
| Respaldo UPS | `18650 Battery Shield V3` | Puerto `USB-C` | Alimentación lineal: `USB Notebook → Shield (pila 18650) → USB-C Arduino` |

## 2. Cómo cargar el firmware (3 pasos)

1. Abre el archivo local `firmware/sensice_node/config.h` *(ignorado por Git para proteger tus secretos)* y reemplaza:
   * `WIFI_PRIMARY_SSID` y `WIFI_PRIMARY_PASS` (tu Wi-Fi principal).
   * *(Opcional, recomendado para la defensa)* `WIFI_BACKUP_SSID` y `WIFI_BACKUP_PASS` (Hotspot de tu celular).
   * `SENSICE_API_KEY` (tu clave del equipo `VET_COOLER_01`).
2. Conecta el **Arduino UNO R4 WiFi directo al PC por USB-C**, abre `firmware/sensice_node/sensice_node.ino` en **Arduino IDE**, verifica placa **Arduino UNO R4 WiFi** (`COM6`) y haz clic en **Subir (`→`)**.
3. Abre el **Monitor Serie (`115200 baud`)** y confirma que aparezca:
   * `[WIFI] Conectado OK`
   * `[HTTPS] Respuesta servidor -> HTTP 200` (o `201` si supera 8 °C o hay corte de luz).
4. Desconecta el Arduino del PC y conéctalo al **Shield 18650 (USB-A → USB-C)** para operar en modo autónomo con respaldo de batería.

## 3. Leyenda de la Matriz LED 12×8 integrada

| Ícono en la placa | Significado |
| :---: | :--- |
| **Ondas Wi-Fi** | Conectando a Wi-Fi o despertando servidor |
| **`✓` (Check)** | Operación normal (`OPTIMO`, 2 °C – 8 °C y energía `NORMAL`) |
| **`!` (Exclamación)** | Lectura preventiva (1ª fuera de rango) o reintento de red |
| **`X` (Cruz)** | Alerta térmica crítica confirmada (`CRITICO`) o error de configuración |
| **`⚡` (Rayo)** | Corte de energía detectado (`CORTE_220V` operando con batería 18650) |
