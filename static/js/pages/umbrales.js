/**
 * Módulo frontend de Configuración y Auditoría de Umbrales Térmicos (HU04 / RF06).
 * Exclusivo rol ADMIN (verificado también en backend vía IsSensIceAdmin).
 */

import { apiClient, ApiError } from "../core/apiClient.js";
import { formatChileDateTime } from "../core/dom.js";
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

        this.bindEvents();
        this.loadThresholds();
    }

    bindEvents() {
        this.form?.addEventListener("submit", (event) => this.handleSave(event));

        document.querySelectorAll("[data-preset-min]").forEach((btn) => {
            btn.addEventListener("click", () => {
                this.inputMin.value = btn.getAttribute("data-preset-min") || "2.0";
                this.inputMax.value = btn.getAttribute("data-preset-max") || "8.0";
                this.hideError();
            });
        });
    }

    showError(message) {
        this.errorBox.textContent = message;
        this.errorBox.classList.remove("is-hidden");
    }

    hideError() {
        this.errorBox.textContent = "";
        this.errorBox.classList.add("is-hidden");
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
}

document.addEventListener("DOMContentLoaded", () => {
    new ThresholdsPageController();
});
