"""
Cliente CLI de pruebas para simular tramas del Arduino UNO R4 WiFi contra SensIce
y medir la latencia del endpoint de ingesta (< 2s API, < 60s notificación por correo).

Este script vive separado de la interfaz web de producción (separación de entornos OWASP).

Ejemplos de uso (con el servidor Django corriendo):
    python scripts/test_iot_client.py --api-key TU_API_KEY --scenario auth-fail
    python scripts/test_iot_client.py --api-key TU_API_KEY --scenario normal
    python scripts/test_iot_client.py --api-key TU_API_KEY --scenario temp-alert
    python scripts/test_iot_client.py --api-key TU_API_KEY --scenario power-cut
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request


def send_frame(url: str, api_key: str | None, payload: dict) -> tuple[int, dict | str, float]:
    body = json.dumps(payload).encode("utf-8")
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if api_key is not None:
        headers["X-API-Key"] = api_key

    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw), elapsed_ms
    except urllib.error.HTTPError as exc:
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = raw
        return exc.code, parsed, elapsed_ms


def print_result(label: str, status_code: int, body: dict | str, elapsed_ms: float) -> None:
    print(f"\n[{label}] HTTP {status_code} ({elapsed_ms} ms)")
    print(json.dumps(body, indent=2, ensure_ascii=False) if isinstance(body, dict) else body)


def main() -> int:
    parser = argparse.ArgumentParser(description="Simulador CLI del nodo Arduino UNO R4 WiFi.")
    parser.add_argument(
        "--url",
        default="http://127.0.0.1:8000/api/v1/lecturas/",
        help="URL del endpoint de ingesta IoT.",
    )
    parser.add_argument("--api-key", required=True, help="API Key real del nodo IoT.")
    parser.add_argument(
        "--scenario",
        choices=["auth-fail", "bad-json", "normal", "temp-alert", "power-cut", "config"],
        default="normal",
        help="Escenario de prueba a ejecutar.",
    )
    args = parser.parse_args()

    if args.scenario == "auth-fail":
        code, body, ms = send_frame(
            args.url,
            "clave_invalida_123",
            {"temperatura": 4.2, "estado_energia": "NORMAL"},
        )
        print_result("API Key inválida (esperado HTTP 401)", code, body, ms)
        return 0 if code == 401 else 1

    if args.scenario == "bad-json":
        code, body, ms = send_frame(
            args.url,
            args.api_key,
            {"temperatura": 999.0, "estado_energia": "DESCONOCIDO"},
        )
        print_result("Trama inválida (esperado HTTP 400)", code, body, ms)
        return 0 if code == 400 else 1

    if args.scenario == "normal":
        code, body, ms = send_frame(
            args.url,
            args.api_key,
            {"codigo_equipo": "VET_COOLER_01", "temperatura": 4.3, "estado_energia": "NORMAL"},
        )
        print_result("Lectura normal (esperado HTTP 200 OPTIMO)", code, body, ms)
        return 0 if code == 200 else 1

    if args.scenario == "temp-alert":
        # 1ra lectura fuera de rango -> PREVENTIVO sin correo
        c1, b1, ms1 = send_frame(
            args.url,
            args.api_key,
            {"codigo_equipo": "VET_COOLER_01", "temperatura": 11.4, "estado_energia": "NORMAL"},
        )
        print_result("1ra lectura fuera de rango (esperado HTTP 200 PREVENTIVO)", c1, b1, ms1)
        time.sleep(1.5)
        # 2da lectura consecutiva fuera de rango -> CRITICO + notificación por correo
        c2, b2, ms2 = send_frame(
            args.url,
            args.api_key,
            {"codigo_equipo": "VET_COOLER_01", "temperatura": 11.8, "estado_energia": "NORMAL"},
        )
        print_result("2da lectura fuera de rango (esperado HTTP 201 CRITICO + correo)", c2, b2, ms2)
        return 0 if (c1 == 200 and c2 == 201) else 1

    if args.scenario == "power-cut":
        code, body, ms = send_frame(
            args.url,
            args.api_key,
            {"codigo_equipo": "VET_COOLER_01", "temperatura": 5.1, "estado_energia": "CORTE_220V"},
        )
        print_result("Corte 220V inmediato (esperado HTTP 201 CRITICO + correo)", code, body, ms)
        return 0 if code == 201 else 1

    if args.scenario == "config":
        cfg_url = args.url.rstrip("/") + "/config/"
        req = urllib.request.Request(
            cfg_url,
            headers={"Accept": "application/json", "X-API-Key": args.api_key},
            method="GET",
        )
        started = time.perf_counter()
        with urllib.request.urlopen(req, timeout=15) as resp:
            ms = round((time.perf_counter() - started) * 1000, 1)
            body = json.loads(resp.read().decode("utf-8"))
            print_result("Configuración remota IoT (esperado HTTP 200)", resp.status, body, ms)
            return 0 if resp.status == 200 else 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
