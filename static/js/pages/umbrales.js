/**
 * Módulo frontend de Configuración y Auditoría de Umbrales Térmicos.
 * Exclusivo rol ADMIN (verificado también en backend vía IsSensIceAdmin).
 */

import { apiClient, ApiError } from "../core/apiClient.js";
import { formatChileDateTime, hideAlertBox, showAlertBox } from "../core/dom.js";
import { showToast } from "../core/ui.js";

class ThresholdsPageController {
    constructor() {
        if (!document.getElementById("thresholdsSection")) return;

        this.form = document.getElementById("formThresholds");
        this.inputMin = document.getElementById("thresholdMin");
        this.inputMax = document.getElementById("thresholdMax");
        this.errorBox = document.getElementById("thresholdError");
        this.saveBtn = document.getElementById("btnSaveThresholds");

        this.auditEquipName = document.getElementById("auditEquipName");
        this.auditCurrentRange = document.getElementById("auditCurrentRange");
        this.auditUpdatedBy = document.getElementById("auditUpdatedBy");
        this.auditUpdatedAt = document.getElementById("auditUpdatedAt");
        this.equipStatus = document.getElementById("thresholdEquipStatus");

        this.formConn = document.getElementById("formConnectivity");
        this.inputTimeout = document.getElementById("connectivityTimeout");
        this.checkMaintenance = document.getElementById("connectivityMaintenance");
        this.connErrorBox = document.getElementById("connectivityError");
        this.saveConnBtn = document.getElementById("btnSaveConnectivity");
        this.connBadge = document.getElementById("connectivityConfigBadge");

        this.bindEvents();
        this.loadThresholds();
        this.loadConnectivity();
    }

    bindEvents() {
        this.form?.addEventListener("submit", (event) => this.handleSave(event));
        this.formConn?.addEventListener("submit", (event) => this.handleSaveConnectivity(event));

        document.querySelectorAll("[data-preset-min]").forEach((btn) => {
            btn.addEventListener("click", () => {
                this.inputMin.value = btn.getAttribute("data-preset-min") || "2.0";
                this.inputMax.value = btn.getAttribute("data-preset-max") || "8.0";
                this.hideError();
            });
        });

        document.querySelectorAll("[data-preset-timeout]").forEach((btn) => {
            btn.addEventListener("click", () => {
                if (this.inputTimeout) {
                    this.inputTimeout.value = btn.getAttribute("data-preset-timeout") || "90";
                }
                hideAlertBox(this.connErrorBox);
            });
        });
    }

    showError(message) {
        showAlertBox(this.errorBox, message);
    }

    hideError() {
        hideAlertBox(this.errorBox);
    }

    renderAudit(equipo) {
        this.inputMin.value = equipo.temp_min.toFixed(1);
        this.inputMax.value = equipo.temp_max.toFixed(1);
        this.auditEquipName.textContent = `${equipo.nombre} (${equipo.codigo_equipo})`;
        this.auditCurrentRange.textContent = `${equipo.temp_min.toFixed(1)} °C a ${equipo.temp_max.toFixed(1)} °C`;
        this.auditUpdatedBy.textContent = equipo.umbral_actualizado_por_nombre || "Configuración Inicial";
        this.auditUpdatedAt.textContent = formatChileDateTime(equipo.umbral_actualizado_en);

        const estado = equipo.estado_actual || "OPTIMO";
        const variant = estado === "CRITICO" ? "critical" : estado === "PREVENTIVO" ? "warn" : "ok";
        this.equipStatus.className = `badge badge--${variant}`;
        this.equipStatus.textContent = estado;
    }

    async loadThresholds() {
        try {
            const res = await apiClient.get("umbrales/");
            if (res.equipo) this.renderAudit(res.equipo);
        } catch (err) {
            this.showError(
                err instanceof ApiError ? err.message : "No se pudieron cargar los umbrales."
            );
        }
    }

    async handleSave(event) {
        event.preventDefault();
        this.hideError();

        const tempMin = Number.parseFloat(this.inputMin.value);
        const tempMax = Number.parseFloat(this.inputMax.value);

        if (!Number.isFinite(tempMin) || !Number.isFinite(tempMax)) {
            this.showError("Ingresa valores numéricos válidos para ambas temperaturas.");
            return;
        }
        if (tempMin >= tempMax) {
            this.showError("La temperatura mínima debe ser estrictamente menor que la máxima.");
            return;
        }

        this.saveBtn.disabled = true;
        try {
            const res = await apiClient.put("umbrales/", {
                temp_min: tempMin,
                temp_max: tempMax,
            });
            this.renderAudit(res.equipo);
            showToast("Umbrales actualizados y aplicados al motor de alertas.", "success");
        } catch (err) {
            this.showError(
                err instanceof ApiError ? err.message : "No se pudieron guardar los umbrales."
            );
        } finally {
            this.saveBtn.disabled = false;
        }
    }

    renderConnectivity(conn) {
        if (!conn) return;
        if (this.inputTimeout) this.inputTimeout.value = String(conn.timeout_segundos ?? 90);
        if (this.checkMaintenance) this.checkMaintenance.checked = Boolean(conn.modo_mantenimiento);
        if (this.connBadge) {
            if (conn.estado === "SIN_SENAL") {
                this.connBadge.className = "badge badge--offline";
                this.connBadge.textContent = "SIN SEÑAL";
            } else if (conn.modo_mantenimiento) {
                this.connBadge.className = "badge badge--warn";
                this.connBadge.textContent = "MANTENIMIENTO";
            } else if (conn.online) {
                this.connBadge.className = "badge badge--ok";
                this.connBadge.textContent = "EN LÍNEA";
            } else {
                this.connBadge.className = "badge badge--ice";
                this.connBadge.textContent = "EN ESPERA";
            }
        }
    }

    async loadConnectivity() {
        if (!this.formConn) return;
        try {
            const res = await apiClient.get("monitor/connectivity/");
            if (res.conectividad) this.renderConnectivity(res.conectividad);
        } catch (err) {
            showAlertBox(
                this.connErrorBox,
                err instanceof ApiError ? err.message : "No se pudo cargar la configuración de conectividad."
            );
        }
    }

    async handleSaveConnectivity(event) {
        event.preventDefault();
        hideAlertBox(this.connErrorBox);

        const timeoutSec = Number.parseInt(this.inputTimeout?.value || "", 10);
        const maintenance = Boolean(this.checkMaintenance?.checked);
        if (!Number.isFinite(timeoutSec) || timeoutSec < 45 || timeoutSec > 3600) {
            showAlertBox(this.connErrorBox, "El tiempo sin señal debe estar entre 45 y 3600 segundos.");
            return;
        }

        this.saveConnBtn.disabled = true;
        try {
            const res = await apiClient.put("monitor/connectivity/", {
                timeout_segundos: timeoutSec,
                modo_mantenimiento: maintenance,
            });
            this.renderConnectivity(res.conectividad);
            showToast("Configuración de conectividad actualizada.", "success");
        } catch (err) {
            showAlertBox(
                this.connErrorBox,
                err instanceof ApiError ? err.message : "No se pudo guardar la configuración."
            );
        } finally {
            this.saveConnBtn.disabled = false;
        }
    }
}

document.addEventListener("DOMContentLoaded", () => {
    new ThresholdsPageController();
});
