/**
 * Módulo frontend de Bitácora Histórica Inalterable y Reportes CSV/PDF (HU07 / CU04).
 * Soporta filtros por fecha, franja horaria (Hora Desde / Hora Hasta) y tipo de evento.
 * Renderiza estrictamente con createEl/textContent (0% innerHTML) y sin controles de edición/borrado.
 */

import { apiClient, ApiError } from "../core/apiClient.js";
import { clearElement, createEl } from "../core/dom.js";
import { showToast } from "../core/ui.js";

class AuditLogPageController {
    constructor() {
        if (!document.getElementById("auditSection")) return;

        this.form = document.getElementById("formAuditFilter");
        this.inputDesde = document.getElementById("auditFechaDesde");
        this.inputHasta = document.getElementById("auditFechaHasta");
        this.inputHoraDesde = document.getElementById("auditHoraDesde");
        this.inputHoraHasta = document.getElementById("auditHoraHasta");
        this.selectEvento = document.getElementById("auditEvento");
        this.btnReset = document.getElementById("btnAuditReset");
        this.btnExportCsv = document.getElementById("btnExportCsv");
        this.btnExportPdf = document.getElementById("btnExportPdf");
        this.errorBox = document.getElementById("auditError");

        this.kpiTotal = document.getElementById("kpiAuditTotal");
        this.kpiRange = document.getElementById("kpiAuditRange");
        this.kpiIncidents = document.getElementById("kpiAuditIncidents");
        this.kpiCompliance = document.getElementById("kpiAuditCompliance");
        this.filterSummary = document.getElementById("auditFilterSummary");
        this.countBadge = document.getElementById("auditCountBadge");
        this.tbody = document.getElementById("auditTableBody");

        this.lastCount = 0;

        this.bindEvents();
        this.loadAuditLog();
    }

    bindEvents() {
        this.form?.addEventListener("submit", (event) => {
            event.preventDefault();
            this.loadAuditLog();
        });

        // Mantiene sincronizada la vista con el selector antes de descargar CSV/PDF
        this.selectEvento?.addEventListener("change", () => {
            this.loadAuditLog();
        });

        this.btnReset?.addEventListener("click", () => {
            this.inputDesde.value = "";
            this.inputHasta.value = "";
            this.inputHoraDesde.value = "";
            this.inputHoraHasta.value = "";
            this.selectEvento.value = "ALL";
            this.hideError();
            this.loadAuditLog();
        });

        this.btnExportCsv?.addEventListener("click", () => this.triggerExport("csv"));
        this.btnExportPdf?.addEventListener("click", () => this.triggerExport("pdf"));
    }

    showError(message) {
        this.errorBox.textContent = message;
        this.errorBox.classList.remove("is-hidden");
    }

    hideError() {
        this.errorBox.textContent = "";
        this.errorBox.classList.add("is-hidden");
    }

    buildQueryParams() {
        const desde = (this.inputDesde?.value || "").trim();
        const hasta = (this.inputHasta?.value || "").trim();
        const horaDesde = (this.inputHoraDesde?.value || "").trim();
        const horaHasta = (this.inputHoraHasta?.value || "").trim();
        const evento = (this.selectEvento?.value || "ALL").trim();

        if (desde && hasta && desde > hasta) {
            throw new Error("La fecha 'Desde' no puede ser posterior a la fecha 'Hasta'.");
        }

        const sameOrNoDates = (!desde && !hasta) || (desde && hasta && desde === hasta);
        if (sameOrNoDates && horaDesde && horaHasta && horaDesde > horaHasta) {
            throw new Error("La hora 'Desde' no puede ser posterior a la hora 'Hasta'.");
        }

        const params = new URLSearchParams();
        if (desde) params.set("desde", desde);
        if (hasta) params.set("hasta", hasta);
        if (horaDesde) params.set("hora_desde", horaDesde);
        if (horaHasta) params.set("hora_hasta", horaHasta);
        params.set("evento", evento);
        return params.toString();
    }

    async loadAuditLog() {
        this.hideError();
        let queryString = "";
        try {
            queryString = this.buildQueryParams();
        } catch (validationErr) {
            this.showError(validationErr.message);
            return;
        }

        try {
            const data = await apiClient.get(`bitacora/?${queryString}`);
            this.renderAuditData(data);
        } catch (err) {
            this.showError(
                err instanceof ApiError ? err.message : "No se pudo consultar la bitácora histórica."
            );
        }
    }

    renderAuditData(data) {
        const registros = data.registros || [];
        const resumen = data.resumen || {};
        const filtros = data.filtros || {};
        this.lastCount = registros.length;

        this.kpiTotal.textContent = String(resumen.total_registros ?? 0);
        this.kpiRange.textContent =
            resumen.min_temp !== null && resumen.min_temp !== undefined
                ? `${resumen.min_temp.toFixed(1)} °C – ${resumen.max_temp.toFixed(1)} °C`
                : "-- °C";
        this.kpiIncidents.textContent = String(resumen.total_incidentes ?? 0);
        this.kpiCompliance.textContent = `${Number(resumen.cumplimiento_pct ?? 100).toFixed(1)}%`;

        if (this.filterSummary) {
            const parts = [filtros.event_filter_label || "Todos los registros"];
            if (filtros.desde || filtros.hasta) {
                parts.push(`Fechas: ${filtros.desde || "Inicio"} a ${filtros.hasta || "Hoy"}`);
            }
            if (filtros.hora_desde || filtros.hora_hasta) {
                parts.push(`Horario: ${filtros.hora_desde || "00:00"} a ${filtros.hora_hasta || "23:59"} hrs`);
            }
            this.filterSummary.textContent = parts.join(" · ");
        }

        this.countBadge.textContent = `${registros.length} registro${registros.length === 1 ? "" : "s"}`;

        clearElement(this.tbody);

        if (registros.length === 0) {
            this.tbody.appendChild(
                createEl(
                    "tr",
                    {},
                    createEl("td", {
                        className: "table-empty",
                        attrs: { colspan: "6" },
                        text: "No se encontraron registros para el rango de fechas u horario seleccionado.",
                    })
                )
            );
            return;
        }

        for (const row of registros) {
            let rowClass = "";
            let eventBadgeClass = "badge badge--ok";
            if (row.evento === "CRITICO") {
                rowClass = "row--critical";
                eventBadgeClass = "badge badge--critical";
            } else if (row.evento === "PREVENTIVO") {
                rowClass = "row--warn";
                eventBadgeClass = "badge badge--warn";
            }

            const powerBadge = createEl("span", {
                className:
                    row.estado_energia === "CORTE_220V"
                        ? "badge badge--warn"
                        : "badge badge--secondary",
                text: row.suministro_label,
            });

            const eventCell = createEl(
                "div",
                { className: "stack-sm" },
                createEl("span", { className: eventBadgeClass, text: row.evento }),
                createEl("span", { text: row.descripcion_evento })
            );

            const tr = createEl(
                "tr",
                { className: rowClass },
                createEl("td", { attrs: { "data-label": "Fecha" } }, createEl("strong", { text: row.fecha_cl })),
                createEl("td", { attrs: { "data-label": "Hora (Chile)" }, text: row.hora_cl }),
                createEl("td", { attrs: { "data-label": "Equipo" }, text: row.codigo_equipo }),
                createEl(
                    "td",
                    { className: "cell-center", attrs: { "data-label": "Temperatura" } },
                    createEl("strong", { text: `${Number(row.temperatura).toFixed(1)} °C` })
                ),
                createEl("td", { className: "cell-center", attrs: { "data-label": "Suministro" } }, powerBadge),
                createEl("td", { attrs: { "data-label": "Evento / Estado" } }, eventCell)
            );
            this.tbody.appendChild(tr);
        }
    }

    async triggerExport(format) {
        this.hideError();
        let queryString = "";
        try {
            queryString = this.buildQueryParams();
        } catch (validationErr) {
            this.showError(validationErr.message);
            return;
        }

        const btn = format === "pdf" ? this.btnExportPdf : this.btnExportCsv;
        btn.disabled = true;

        try {
            const url = `/api/v1/bitacora/export/${format}/?${queryString}`;
            const response = await fetch(url, {
                credentials: "same-origin",
                cache: "no-store",
            });

            if (!response.ok) {
                let errMessage = `Error al generar reporte ${format.toUpperCase()}.`;
                try {
                    const errJson = await response.json();
                    if (errJson.detail) errMessage = errJson.detail;
                } catch {
                    // Mantener mensaje genérico seguro
                }
                this.showError(errMessage);
                return;
            }

            const blob = await response.blob();
            const disposition = response.headers.get("Content-Disposition") || "";
            const match = disposition.match(/filename="([^"]+)"/);
            const filename = match ? match[1] : `SensIce_Reporte.${format}`;

            const objectUrl = window.URL.createObjectURL(blob);
            const anchor = document.createElement("a");
            anchor.href = objectUrl;
            anchor.download = filename;
            document.body.appendChild(anchor);
            anchor.click();
            anchor.remove();
            window.URL.revokeObjectURL(objectUrl);

            showToast(`Reporte ${format.toUpperCase()} descargado correctamente.`, "success");
        } catch {
            this.showError(`Error de conexión al exportar ${format.toUpperCase()}.`);
        } finally {
            btn.disabled = false;
        }
    }
}

document.addEventListener("DOMContentLoaded", () => {
    new AuditLogPageController();
});
