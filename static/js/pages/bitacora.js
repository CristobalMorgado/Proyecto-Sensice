/**
 * Módulo frontend de Bitácora Histórica Inalterable y Reportes CSV/PDF.
 * Soporta filtros por fecha, franja horaria (Hora Desde / Hora Hasta) y tipo de evento.
 * Renderiza estrictamente con createEl/textContent (0% innerHTML) y sin controles de edición/borrado.
 */

import {
    apiClient,
    ApiError,
    isSessionExpiredResponse,
    redirectToLoginWithNext,
} from "../core/apiClient.js";
import { clearElement, createEl, hideAlertBox, showAlertBox } from "../core/dom.js";
import { showToast } from "../core/ui.js";

const HHMM_REGEX = /^([01]\d|2[0-3]):([0-5]\d)$/;

class SensIceTimePicker {
    constructor(rootEl, onCloseAllOthers) {
        this.root = rootEl;
        this.input = rootEl.querySelector("input");
        this.trigger = rootEl.querySelector("[data-time-trigger]");
        this.popover = rootEl.querySelector("[data-time-popover]");
        this.onCloseAllOthers = onCloseAllOthers;

        this.hourButtons = [];
        this.minuteButtons = [];
        this.hourList = null;
        this.minuteList = null;
        this.selectedHour = 0;
        this.selectedMinute = 0;
        this.isOpen = false;

        if (!this.input || !this.popover) return;
        this.buildPopover();
        this.bindEvents();
    }

    buildPopover() {
        clearElement(this.popover);

        const hourCol = this.buildColumn("Hora", 24, (val) => this.selectHour(val), (delta) =>
            this.stepHour(delta)
        );
        this.hourList = hourCol.listEl;
        this.hourButtons = hourCol.buttons;

        const minCol = this.buildColumn("Minuto", 60, (val) => this.selectMinute(val), (delta) =>
            this.stepMinute(delta)
        );
        this.minuteList = minCol.listEl;
        this.minuteButtons = minCol.buttons;

        const clearBtn = createEl("button", {
            className: "btn btn--ghost btn--sm",
            text: "Limpiar",
            attrs: { type: "button" },
        });
        clearBtn.addEventListener("click", () => {
            this.clear();
            this.close();
        });

        const doneBtn = createEl("button", {
            className: "btn btn--primary btn--sm",
            text: "Listo",
            attrs: { type: "button" },
        });
        doneBtn.addEventListener("click", () => this.close());

        this.popover.appendChild(
            createEl("div", { className: "time-picker__columns" }, hourCol.colEl, minCol.colEl)
        );
        this.popover.appendChild(
            createEl("div", { className: "time-picker__footer" }, clearBtn, doneBtn)
        );
    }

    buildColumn(title, count, onSelectValue, onStep) {
        const upBtn = createEl("button", {
            className: "time-picker__step-btn",
            text: "▲",
            attrs: { type: "button", "aria-label": `Subir ${title.toLowerCase()}` },
        });
        upBtn.addEventListener("click", () => onStep(-1));

        const downBtn = createEl("button", {
            className: "time-picker__step-btn",
            text: "▼",
            attrs: { type: "button", "aria-label": `Bajar ${title.toLowerCase()}` },
        });
        downBtn.addEventListener("click", () => onStep(1));

        const listEl = createEl("div", { className: "time-picker__list" });
        const buttons = [];

        for (let i = 0; i < count; i++) {
            const label = String(i).padStart(2, "0");
            const optBtn = createEl("button", {
                className: "time-picker__option",
                text: label,
                attrs: { type: "button" },
            });
            optBtn.addEventListener("click", () => onSelectValue(i));
            buttons.push(optBtn);
            listEl.appendChild(optBtn);
        }

        const colEl = createEl(
            "div",
            { className: "time-picker__col" },
            createEl("span", { className: "time-picker__col-title", text: title }),
            upBtn,
            listEl,
            downBtn
        );
        return { colEl, listEl, buttons };
    }

    bindEvents() {
        this.input.addEventListener("click", () => {
            if (!this.isOpen) this.open();
        });

        this.trigger?.addEventListener("click", (event) => {
            event.stopPropagation();
            if (this.isOpen) {
                this.close();
            } else {
                this.open();
            }
        });

        this.input.addEventListener("input", (event) => {
            const raw = this.input.value.replace(/[^\d:]/g, "");
            const isDeleting =
                event.inputType && event.inputType.startsWith("deleteContent");
            let formatted = raw;
            if (!raw.includes(":") && raw.length > 2) {
                formatted = `${raw.slice(0, 2)}:${raw.slice(2, 4)}`;
            } else if (!isDeleting && /^\d{2}$/.test(raw)) {
                formatted = `${raw}:`;
            }
            formatted = formatted.slice(0, 5);
            if (this.input.value !== formatted) {
                this.input.value = formatted;
            }
            this.syncFromInput(false);
        });
    }

    parseCurrentOrDefault() {
        const val = (this.input.value || "").trim();
        const match = val.match(HHMM_REGEX);
        if (match) {
            return {
                hasValue: true,
                hour: Number.parseInt(match[1], 10),
                minute: Number.parseInt(match[2], 10),
            };
        }
        const isEndField = this.input.id === "auditHoraHasta";
        return {
            hasValue: false,
            hour: isEndField ? 23 : 0,
            minute: isEndField ? 59 : 0,
        };
    }

    syncFromInput(scrollIntoCenter = true) {
        const parsed = this.parseCurrentOrDefault();
        this.selectedHour = parsed.hour;
        this.selectedMinute = parsed.minute;
        this.highlightSelection(parsed.hasValue, scrollIntoCenter);
    }

    highlightSelection(hasActiveValue, scrollIntoCenter) {
        this.hourButtons.forEach((btn, idx) => {
            btn.classList.toggle(
                "time-picker__option--selected",
                hasActiveValue && idx === this.selectedHour
            );
        });
        this.minuteButtons.forEach((btn, idx) => {
            btn.classList.toggle(
                "time-picker__option--selected",
                hasActiveValue && idx === this.selectedMinute
            );
        });

        if (scrollIntoCenter) {
            this.scrollOptionToCenter(this.hourList, this.hourButtons[this.selectedHour]);
            this.scrollOptionToCenter(this.minuteList, this.minuteButtons[this.selectedMinute]);
        }
    }

    scrollOptionToCenter(listEl, optionEl) {
        if (!listEl || !optionEl) return;
        const targetTop =
            optionEl.offsetTop - listEl.clientHeight / 2 + optionEl.clientHeight / 2;
        listEl.scrollTop = Math.max(0, targetTop);
    }

    commitSelection() {
        const hh = String(this.selectedHour).padStart(2, "0");
        const mm = String(this.selectedMinute).padStart(2, "0");
        this.input.value = `${hh}:${mm}`;
        this.highlightSelection(true, true);
    }

    selectHour(hour) {
        if (!HHMM_REGEX.test((this.input.value || "").trim())) {
            const def = this.parseCurrentOrDefault();
            this.selectedMinute = def.minute;
        }
        this.selectedHour = hour;
        this.commitSelection();
    }

    selectMinute(minute) {
        if (!HHMM_REGEX.test((this.input.value || "").trim())) {
            const def = this.parseCurrentOrDefault();
            this.selectedHour = def.hour;
        }
        this.selectedMinute = minute;
        this.commitSelection();
    }

    stepHour(delta) {
        const current = this.parseCurrentOrDefault();
        this.selectedHour = (current.hour + delta + 24) % 24;
        this.selectedMinute = current.minute;
        this.commitSelection();
    }

    stepMinute(delta) {
        const current = this.parseCurrentOrDefault();
        this.selectedHour = current.hour;
        this.selectedMinute = (current.minute + delta + 60) % 60;
        this.commitSelection();
    }

    clear() {
        this.input.value = "";
        this.highlightSelection(false, false);
    }

    open() {
        if (this.onCloseAllOthers) this.onCloseAllOthers(this);
        this.popover.classList.remove("is-hidden");
        this.trigger?.classList.add("time-picker__trigger--open");
        this.trigger?.setAttribute("aria-expanded", "true");
        this.isOpen = true;
        window.requestAnimationFrame(() => this.syncFromInput(true));
    }

    close() {
        this.popover.classList.add("is-hidden");
        this.trigger?.classList.remove("time-picker__trigger--open");
        this.trigger?.setAttribute("aria-expanded", "false");
        this.isOpen = false;
    }
}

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
        this.timePickers = [];
        document.querySelectorAll("[data-time-picker]").forEach((el) => {
            this.timePickers.push(
                new SensIceTimePicker(el, (opened) => {
                    this.timePickers.forEach((tp) => {
                        if (tp !== opened) tp.close();
                    });
                })
            );
        });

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
            this.timePickers.forEach((tp) => {
                tp.clear();
                tp.close();
            });
            this.selectEvento.value = "ALL";
            this.hideError();
            this.loadAuditLog();
        });

        document.addEventListener("click", (event) => {
            const target = event.target instanceof Element ? event.target : null;
            if (target && target.closest("[data-time-picker]")) return;
            this.timePickers.forEach((tp) => tp.close());
        });

        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape") {
                this.timePickers.forEach((tp) => tp.close());
            }
        });

        this.btnExportCsv?.addEventListener("click", () => this.triggerExport("csv"));
        this.btnExportPdf?.addEventListener("click", () => this.triggerExport("pdf"));
    }

    showError(message) {
        showAlertBox(this.errorBox, message);
    }

    hideError() {
        hideAlertBox(this.errorBox);
    }

    buildQueryParams() {
        const desde = (this.inputDesde?.value || "").trim();
        const hasta = (this.inputHasta?.value || "").trim();
        const horaDesde = (this.inputHoraDesde?.value || "").trim();
        const horaHasta = (this.inputHoraHasta?.value || "").trim();
        const evento = (this.selectEvento?.value || "ALL").trim();

        if (horaDesde && !HHMM_REGEX.test(horaDesde)) {
            throw new Error("Hora 'Desde' inválida. Usa el formato 24h HH:MM (ej: 08:30).");
        }
        if (horaHasta && !HHMM_REGEX.test(horaHasta)) {
            throw new Error("Hora 'Hasta' inválida. Usa el formato 24h HH:MM (ej: 18:00).");
        }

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
                createEl("td", { attrs: { "data-label": "Hora" }, text: row.hora_cl }),
                createEl("td", { attrs: { "data-label": "Equipo" }, text: row.nombre_equipo || "Refrigerador Principal" }),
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
                let rawDetail = "";
                try {
                    const errJson = await response.json();
                    if (errJson.detail) {
                        rawDetail = errJson.detail;
                        errMessage = errJson.detail;
                    }
                } catch {
                    // Mantener mensaje genérico seguro
                }
                if (isSessionExpiredResponse(response.status, rawDetail)) {
                    redirectToLoginWithNext();
                    return;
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
