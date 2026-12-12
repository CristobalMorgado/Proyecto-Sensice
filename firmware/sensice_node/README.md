# Firmware Nodo IoT SensIce (`Arduino UNO R4 WiFi`)

Firmware modular para enviar telemetría térmica, detección inmediata de corte `220 V` y sincronización remota de frecuencia hacia `https://sensice-web.onrender.com/api/v1/lecturas/` mediante **HTTPS (TLS 443)** y cabecera autenticada `X-API-Key`.

## 1. Mapa de Pines Verificado

| Señal | Componente | Pin Arduino UNO R4 WiFi | Detalle |
| :--- | :--- | :---: | :--- |
| `VCC` | Cable **Rojo** sonda DS18B20 | `5V` | Fila `50` (`10`) en protoboard |
| `DATA` | Cable **Amarillo** sonda DS18B20 | `4` (`D4`) | Fila `45` (`15`) + resistencia **`4.7 kΩ`** puenteada a `5V` |
| `GND` | Cable **Negro** sonda DS18B20 | `GND` | Fila `40` (`20`) en protoboard |
| Corte `220 V` | Jumper de estado energético | `7` (`D7`) | Modo `INPUT_PULLUP`: conectado a `GND` = `NORMAL`, abierto = `CORTE_220V` |
| Respaldo UPS | `18650 Battery Shield V3` | Puerto `USB-C` | Alimentación lineal: `USB Notebook → Shield (pila 18650) → USB-C Arduino` |

## 2. Cómo cargar el firmware (3 pasos)

1. Copia `config.h.example` como `firmware/sensice_node/config.h` *(ignorado por Git para proteger tus secretos)* y completa:
   * `WIFI_PRIMARY_SSID` y `WIFI_PRIMARY_PASS` (tu Wi-Fi principal o Hotspot).
   * *(Opcional)* `WIFI_BACKUP_SSID` y `WIFI_BACKUP_PASS` (segunda red de respaldo).
   * `SENSICE_API_KEY` (la API Key generada para el refrigerador principal).
2. Conecta el **Arduino UNO R4 WiFi directo al PC por USB-C**, abre `firmware/sensice_node/sensice_node.ino` en **Arduino IDE**, verifica placa **Arduino UNO R4 WiFi** y haz clic en **Subir (`→`)**.
3. Abre el **Monitor Serie (`115200 baud`)** y confirma que aparezca:
   * `[WIFI] Conectado OK`
   * `[HTTPS] Respuesta servidor -> HTTP 200` (o `201` si supera umbral o hay corte `220 V`).
4. Desconecta el Arduino del PC y conéctalo en línea al **Shield 18650 (`USB-A → USB-C`)** para operar con respaldo continuo de batería.

## 3. Frecuencia de Medición Controlada desde la Web (`ADMIN`)

- El administrador puede ajustar en vivo cada cuántos segundos mide el sensor (`5 s` a `1800 s`, ej. `10 s` para demostración o `5 min` para operación clínica) desde el módulo **Umbrales** de la web, **sin volver a cargar código al Arduino**.
- La placa sincroniza el nuevo intervalo automáticamente en cada respuesta `POST /api/v1/lecturas/`, y cuando opera con intervalos largos (`> 30 s`) consulta `GET /api/v1/lecturas/config/` cada `20 s` para detectar reducciones al instante.
- Los cortes y restauraciones de suministro `220 V` se envían **siempre de inmediato** (~500 ms), sin esperar el temporizador periódico.

## 4. Leyenda de la Matriz LED 12×8 integrada

| Ícono en la placa | Significado |
| :---: | :--- |
| **Ondas Wi-Fi** | Conectando a Wi-Fi o despertando servidor |
| **`✓` (Check)** | Operación normal (`OPTIMO`, 2 °C – 8 °C y energía `NORMAL`) |
| **`!` (Exclamación)** | Lectura preventiva (1ª fuera de rango) o reintento de red |
| **`X` (Cruz)** | Alerta térmica crítica confirmada (`CRITICO`) o error de configuración |
| **`⚡` (Rayo)** | Corte de energía detectado (`CORTE_220V` operando con batería 18650) |
