/**
 * Módulo frontend del Dashboard de Monitoreo en Tiempo Real (HU02, HU05, HU06).
 * - Actualiza temperatura, semáforo (OPTIMO / PREVENTIVO / CRITICO), gráfico Chart.js y banners
 *   sin recargar la página (< 2 s).
 * - Incluye barra deslizadora de horario (pan), control de zoom de detalle (cada 5 min <-> completo)
 *   y botón para ampliar/reducir el área del gráfico.
 * - Cero uso de innerHTML (OWASP A03) y polling consciente de visibilidad de pestaña.
 */

import { apiClient, ApiError } from "../core/apiClient.js";
import { clearElement, createEl, formatChileDateTime } from "../core/dom.js";
import { ModalController, showToast } from "../core/ui.js";

const POLL_INTERVAL_MS = 5000;
const MIN_VISIBLE_POINTS = 5;

function formatShortTime(isoString, includeDate = false) {
    if (!isoString) return "";
    const date = new Date(isoString);
    if (Number.isNaN(date.getTime())) return "";
    const options = includeDate
        ? { timeZone: "America/Santiago", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }
        : { timeZone: "America/Santiago", hour: "2-digit", minute: "2-digit", second: "2-digit" };
    return date.toLocaleString("es-CL", options);
}

class LiveMonitorController {
    constructor() {
        this.heroCard = document.getElementById("monitorHeroCard");
        if (!this.heroCard) return;

        this.currentWindow = "recent";
        this.chart = null;
        this.pollTimer = null;

        // Estado interactivo del visor del gráfico (pan + zoom + tamaño)
        this.fullSeries = [];
        this.currentEquipo = null;
        this.currentThemeKey = "ok";
        this.zoomPercent = 100; // 100 = vista completa; menor = más zoom de detalle
        this.panPercent = 100;  // 100 = anclado al presente ("En vivo")
        this.isChartExpanded = false;

        this.emergencyContainer = document.getElementById("emergencyContainer");
        this.statusDot = document.getElementById("statusDot");
        this.statusBadge = document.getElementById("statusBadge");
        this.equipmentTitle = document.getElementById("equipmentTitle");
        this.equipmentLocation = document.getElementById("equipmentLocation");
        this.lastTimestamp = document.getElementById("lastTimestamp");
        this.activeRangeText = document.getElementById("activeRangeText");
        this.thresholdAuditText = document.getElementById("thresholdAuditText");
        this.preventiveNotice = document.getElementById("preventiveNotice");
        this.currentTempDisplay = document.getElementById("currentTempDisplay");
        this.powerStatusDisplay = document.getElementById("powerStatusDisplay");
        this.liveRefreshText = document.getElementById("liveRefreshText");

        this.kpiMinTemp = document.getElementById("kpiMinTemp");
        this.kpiAvgTemp = document.getElementById("kpiAvgTemp");
        this.kpiMaxTemp = document.getElementById("kpiMaxTemp");
        this.kpiInsumosCount = document.getElementById("kpiInsumosCount");

        this.chartWrapper = document.getElementById("chartWrapper");
        this.btnToggleChartSize = document.getElementById("btnToggleChartSize");
        this.panSlider = document.getElementById("chartPanSlider");
        this.zoomSlider = document.getElementById("chartZoomSlider");
        this.btnZoomIn = document.getElementById("btnZoomIn");
        this.btnZoomOut = document.getElementById("btnZoomOut");
        this.btnResetChartView = document.getElementById("btnResetChartView");
        this.chartRangeLabel = document.getElementById("chartRangeLabel");
        this.chartZoomLabel = document.getElementById("chartZoomLabel");

        this.incidentsSection = document.getElementById("activeIncidentsSection");
        this.incidentsBadge = document.getElementById("activeIncidentsBadge");
        this.incidentsList = document.getElementById("activeIncidentsList");

        this.attendModal = new ModalController("attendIncidentModal");
        this.attendForm = document.getElementById("formAttendIncident");
        this.attendError = document.getElementById("attendIncidentError");
        this.btnConfirmAttend = document.getElementById("btnConfirmAttend");

        this.initChart();
        this.bindEvents();
        this.fetchLiveSnapshot();
        this.startPolling();
    }

    bindEvents() {
        document.querySelectorAll("[data-window]").forEach((btn) => {
            btn.addEventListener("click", () => {
                const win = btn.getAttribute("data-window") || "recent";
                this.setWindow(win);
            });
        });

        this.btnToggleChartSize?.addEventListener("click", () => {
            this.isChartExpanded = !this.isChartExpanded;
            this.chartWrapper?.classList.toggle("chart-wrapper--expanded", this.isChartExpanded);
            this.btnToggleChartSize.textContent = this.isChartExpanded ? "Reducir" : "Ampliar";
            this.btnToggleChartSize.setAttribute("aria-pressed", String(this.isChartExpanded));
            window.setTimeout(() => this.chart?.resize(), 220);
        });

        this.panSlider?.addEventListener("input", () => {
            this.panPercent = Number(this.panSlider.value);
            this.renderVisibleChartSlice();
        });

        this.zoomSlider?.addEventListener("input", () => {
            this.zoomPercent = Number(this.zoomSlider.value);
            this.renderVisibleChartSlice();
        });

        // Acercar (+) reduce el porcentaje de ventana visible para ver detalle cada 5 min
        this.btnZoomIn?.addEventListener("click", () => {
            this.zoomPercent = Math.max(10, this.zoomPercent - 15);
            if (this.zoomSlider) this.zoomSlider.value = String(this.zoomPercent);
            this.renderVisibleChartSlice();
        });

        // Alejar (−) amplía el rango horario visible hasta 100%
        this.btnZoomOut?.addEventListener("click", () => {
            this.zoomPercent = Math.min(100, this.zoomPercent + 15);
            if (this.zoomSlider) this.zoomSlider.value = String(this.zoomPercent);
            this.renderVisibleChartSlice();
        });

        this.btnResetChartView?.addEventListener("click", () => {
            this.zoomPercent = 100;
            this.panPercent = 100;
            if (this.zoomSlider) this.zoomSlider.value = "100";
            if (this.panSlider) this.panSlider.value = "100";
            this.renderVisibleChartSlice();
        });

        this.attendForm?.addEventListener("submit", (event) => this.handleAttendSubmit(event));

        document.addEventListener("visibilitychange", () => {
            if (document.visibilityState === "visible") {
                this.fetchLiveSnapshot();
            }
        });
    }

    setWindow(windowKey) {
        this.currentWindow = windowKey;
        this.panPercent = 100;
        this.zoomPercent = 100;
        if (this.panSlider) this.panSlider.value = "100";
        if (this.zoomSlider) this.zoomSlider.value = "100";

        document.querySelectorAll("[data-window]").forEach((btn) => {
            const active = btn.getAttribute("data-window") === windowKey;
            btn.className = active ? "btn btn--primary btn--sm" : "btn btn--secondary btn--sm";
            btn.setAttribute("aria-pressed", String(active));
        });
        this.fetchLiveSnapshot();
    }

    startPolling() {
        if (this.pollTimer) window.clearInterval(this.pollTimer);
        this.pollTimer = window.setInterval(() => {
            if (document.visibilityState === "visible") {
                this.fetchLiveSnapshot();
            }
        }, POLL_INTERVAL_MS);
    }

    initChart() {
        const canvas = document.getElementById("liveTemperatureChart");
        if (!canvas || typeof window.Chart === "undefined") return;

        const ctx = canvas.getContext("2d");
        this.chart = new window.Chart(ctx, {
            type: "line",
            data: {
                labels: [],
                datasets: [
                    {
                        label: "Temperatura (°C)",
                        data: [],
                        borderColor: "#00bbf9",
                        backgroundColor: "rgba(0, 187, 249, 0.14)",
                        borderWidth: 2.5,
                        pointRadius: 3.5,
                        pointHoverRadius: 6,
                        fill: true,
                        tension: 0.3,
                    },
                    {
                        label: "Umbral Máx (°C)",
                        data: [],
                        borderColor: "rgba(239, 68, 68, 0.78)",
                        borderWidth: 1.5,
                        borderDash: [6, 6],
                        pointRadius: 0,
                        fill: false,
                    },
                    {
                        label: "Umbral Mín (°C)",
                        data: [],
                        borderColor: "rgba(92, 214, 255, 0.72)",
                        borderWidth: 1.5,
                        borderDash: [6, 6],
                        pointRadius: 0,
                        fill: false,
                    },
                ],
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                animation: false,
                interaction: { mode: "index", intersect: false },
                plugins: {
                    legend: {
                        labels: {
                            color: "#cbd5e1",
                            usePointStyle: true,
                            boxWidth: 8,
                        },
                    },
                },
                scales: {
                    x: {
                        ticks: { color: "#94a3b8", maxTicksLimit: 8 },
                        grid: { color: "rgba(30, 58, 95, 0.35)" },
                    },
                    y: {
                        suggestedMin: 0,
                        suggestedMax: 12,
                        ticks: {
                            color: "#94a3b8",
                            callback: (val) => `${val} °C`,
                        },
                        grid: { color: "rgba(30, 58, 95, 0.45)" },
                    },
                },
            },
        });
    }

    async fetchLiveSnapshot() {
        try {
            const snapshot = await apiClient.get(
                `monitor/live/?window=${encodeURIComponent(this.currentWindow)}`
            );
            this.renderSnapshot(snapshot);
        } catch (err) {
            if (err instanceof ApiError && err.status === 403) {
                window.location.href = "/login/";
            }
        }
    }

    renderSnapshot(data) {
        const {
            equipo,
            ultima_lectura,
            series,
            stats,
            incidentes_activos,
            insumos_activos_count,
            server_time,
        } = data;
        const estado = equipo.estado_actual || "OPTIMO";

        this.equipmentTitle.textContent = `${equipo.nombre} (${equipo.codigo_equipo})`;
        this.equipmentLocation.textContent = equipo.ubicacion || "";
        this.activeRangeText.textContent = `${equipo.temp_min.toFixed(1)} °C a ${equipo.temp_max.toFixed(1)} °C`;
        this.thresholdAuditText.textContent = `(Ajustado por: ${equipo.umbral_actualizado_por_nombre})`;

        if (this.liveRefreshText) {
            this.liveRefreshText.textContent = `En vivo · ${formatShortTime(server_time || new Date().toISOString())}`;
        }

        const themeKey = estado === "CRITICO" ? "critical" : estado === "PREVENTIVO" ? "warn" : "ok";
        const labelMap = { OPTIMO: "ÓPTIMO", PREVENTIVO: "PREVENTIVO", CRITICO: "CRÍTICO" };

        this.heroCard.className = `card monitor-hero card--${themeKey}`;
        this.statusDot.className = `status-dot status-dot--${themeKey}`;
        this.statusBadge.className = `badge badge--${themeKey}`;
        this.statusBadge.textContent = labelMap[estado] || estado;
        this.currentTempDisplay.className = `monitor-temp monitor-temp--${themeKey}`;
        this.preventiveNotice.classList.toggle("is-hidden", estado !== "PREVENTIVO");

        if (ultima_lectura) {
            this.currentTempDisplay.textContent = `${ultima_lectura.temperatura.toFixed(1)} °C`;
            this.lastTimestamp.textContent = formatChileDateTime(ultima_lectura.timestamp);

            const isPowerCut = ultima_lectura.estado_energia === "CORTE_220V";
            this.powerStatusDisplay.className = isPowerCut
                ? "power-indicator power-indicator--warn"
                : "power-indicator power-indicator--ok";
            this.powerStatusDisplay.textContent = isPowerCut
                ? "Batería Respaldo (CORTE 220V)"
                : "Red Normal (220V)";
        } else {
            this.currentTempDisplay.textContent = "-- °C";
            this.lastTimestamp.textContent = "Sin lecturas aún";
            this.powerStatusDisplay.className = "power-indicator power-indicator--ok";
            this.powerStatusDisplay.textContent = "Esperando señal Arduino";
        }

        this.kpiMinTemp.textContent = stats.min_temp !== null ? `${stats.min_temp.toFixed(1)} °C` : "-- °C";
        this.kpiAvgTemp.textContent = stats.avg_temp !== null ? `${stats.avg_temp.toFixed(1)} °C` : "-- °C";
        this.kpiMaxTemp.textContent = stats.max_temp !== null ? `${stats.max_temp.toFixed(1)} °C` : "-- °C";
        this.kpiInsumosCount.textContent = `${insumos_activos_count} activos`;

        this.fullSeries = series || [];
        this.currentEquipo = equipo;
        this.currentThemeKey = themeKey;

        this.renderVisibleChartSlice();
        this.renderEmergencyBannersAndIncidents(incidentes_activos || []);
    }

    renderVisibleChartSlice() {
        if (!this.chart || !this.currentEquipo) return;
        const total = this.fullSeries.length;
        const equipo = this.currentEquipo;
        const themeKey = this.currentThemeKey;

        const canZoomOrPan = total > MIN_VISIBLE_POINTS;
        if (this.zoomSlider) this.zoomSlider.disabled = !canZoomOrPan;
        if (this.btnZoomIn) this.btnZoomIn.disabled = !canZoomOrPan || this.zoomPercent <= 10;
        if (this.btnZoomOut) this.btnZoomOut.disabled = !canZoomOrPan || this.zoomPercent >= 100;

        let visibleSlice = this.fullSeries;
        if (canZoomOrPan) {
            const visibleCount = Math.max(
                MIN_VISIBLE_POINTS,
                Math.min(total, Math.round((total * this.zoomPercent) / 100))
            );
            const maxStart = total - visibleCount;
            if (this.panSlider) {
                this.panSlider.disabled = maxStart === 0;
            }
            const startIndex = maxStart > 0 ? Math.round((maxStart * this.panPercent) / 100) : 0;
            visibleSlice = this.fullSeries.slice(startIndex, startIndex + visibleCount);
        } else if (this.panSlider) {
            this.panSlider.disabled = true;
        }

        if (this.chartZoomLabel) {
            const detailFactor = Math.round(10000 / Math.max(10, this.zoomPercent)) / 100;
            this.chartZoomLabel.textContent =
                this.zoomPercent >= 100 ? "Vista 100%" : `Zoom ${detailFactor.toFixed(1)}x`;
        }

        if (this.chartRangeLabel) {
            if (visibleSlice.length === 0) {
                this.chartRangeLabel.textContent = "Sin lecturas en esta ventana";
            } else {
                const firstTs = formatShortTime(visibleSlice[0].timestamp, this.currentWindow === "7d");
                const lastTs = formatShortTime(
                    visibleSlice[visibleSlice.length - 1].timestamp,
                    this.currentWindow === "7d"
                );
                const liveTag = this.panPercent >= 100 ? " · En vivo" : " · Histórico";
                this.chartRangeLabel.textContent = `${firstTs} → ${lastTs} (${visibleSlice.length} de ${total} lecturas${liveTag})`;
            }
        }

        const includeDate = this.currentWindow === "7d";
        const labels = visibleSlice.map((item) => formatShortTime(item.timestamp, includeDate));
        const values = visibleSlice.map((item) => item.temperatura);
        const maxLine = visibleSlice.map(() => equipo.temp_max);
        const minLine = visibleSlice.map(() => equipo.temp_min);

        const lineColor =
            themeKey === "critical" ? "#ef4444" : themeKey === "warn" ? "#f59e0b" : "#00bbf9";
        const fillColor =
            themeKey === "critical"
                ? "rgba(239, 68, 68, 0.16)"
                : themeKey === "warn"
                ? "rgba(245, 158, 11, 0.15)"
                : "rgba(0, 187, 249, 0.14)";

        const pointColors = visibleSlice.map((item) => {
            if (item.evento === "CRITICO") return "#ef4444";
            if (item.evento === "PREVENTIVO") return "#f59e0b";
            return "#00bbf9";
        });

        this.chart.data.labels = labels;
        this.chart.data.datasets[0].data = values;
        this.chart.data.datasets[0].borderColor = lineColor;
        this.chart.data.datasets[0].backgroundColor = fillColor;
        this.chart.data.datasets[0].pointBackgroundColor = pointColors;
        this.chart.data.datasets[1].data = maxLine;
        this.chart.data.datasets[2].data = minLine;

        const minVal = Math.min(equipo.temp_min - 2, ...(values.length ? values : [0]));
        const maxVal = Math.max(equipo.temp_max + 2, ...(values.length ? values : [12]));
        this.chart.options.scales.y.suggestedMin = Math.floor(minVal);
        this.chart.options.scales.y.suggestedMax = Math.ceil(maxVal);

        this.chart.update("none");
    }

    renderEmergencyBannersAndIncidents(incidents) {
        clearElement(this.emergencyContainer);
        clearElement(this.incidentsList);

        if (incidents.length === 0) {
            this.emergencyContainer.classList.add("is-hidden");
            this.incidentsSection.classList.add("is-hidden");
            return;
        }

        const latestPowerCut = incidents.find((i) => i.tipo_alerta === "CORTE_220V");
        const latestTempCrit = incidents.find((i) => i.tipo_alerta === "TEMP_CRITICA");

        if (latestPowerCut) {
            this.emergencyContainer.appendChild(
                this.buildEmergencyBanner(
                    latestPowerCut,
                    "power",
                    "¡CORTE DE SUMINISTRO ELÉCTRICO 220V DETECTADO! (HU05)",
                    `Arduino operando con batería Li-ion de respaldo desde ${formatChileDateTime(latestPowerCut.timestamp)}. Correo de emergencia ${latestPowerCut.notificado_smtp ? "enviado" : "en proceso"}.`
                )
            );
        }

        if (latestTempCrit) {
            this.emergencyContainer.appendChild(
                this.buildEmergencyBanner(
                    latestTempCrit,
                    "thermal",
                    `¡ALERTA DE RUPTURA DE CADENA DE FRÍO (${Number(latestTempCrit.temperatura_registrada).toFixed(1)} °C)! (HU06)`,
                    `Confirmada tras 2 lecturas consecutivas fuera de umbral (${formatChileDateTime(latestTempCrit.timestamp)}). Notificación por correo ${latestTempCrit.notificado_smtp ? "despachada" : "en proceso"}.`
                )
            );
        }

        this.emergencyContainer.classList.remove("is-hidden");
        this.incidentsSection.classList.remove("is-hidden");
        this.incidentsBadge.textContent = `${incidents.length} activo${incidents.length === 1 ? "" : "s"}`;

        for (const inc of incidents) {
            const tipoTexto =
                inc.tipo_alerta === "CORTE_220V"
                    ? "Corte Eléctrico 220V"
                    : "Ruptura Cadena de Frío (2da lectura)";

            const attendBtn = createEl("button", {
                className: "btn btn--primary btn--sm",
                text: "Confirmar Atención",
                attrs: { type: "button" },
            });
            attendBtn.addEventListener("click", () => this.openAttendModal(inc));

            const card = createEl(
                "div",
                { className: "incident-card" },
                createEl(
                    "div",
                    { className: "stack-sm" },
                    createEl("strong", { text: tipoTexto }),
                    createEl(
                        "div",
                        { className: "incident-card__meta" },
                        createEl("span", { text: `Hora: ${formatChileDateTime(inc.timestamp)}` }),
                        createEl("span", { text: `Temp: ${Number(inc.temperatura_registrada).toFixed(1)} °C` }),
                        createEl("span", {
                            text: inc.notificado_smtp ? "Correo SMTP: Enviado" : "Correo SMTP: Pendiente/Error",
                        })
                    )
                ),
                attendBtn
            );
            this.incidentsList.appendChild(card);
        }
    }

    buildEmergencyBanner(incident, variant, title, description) {
        const btnAttend = createEl("button", {
            className: "btn btn--secondary btn--sm",
            text: "Confirmar Atención",
            attrs: { type: "button" },
        });
        btnAttend.addEventListener("click", () => this.openAttendModal(incident));

        return createEl(
            "div",
            { className: `emergency-banner emergency-banner--${variant}`, attrs: { role: "alert" } },
            createEl(
                "div",
                { className: "emergency-banner__head" },
                createEl(
                    "div",
                    {},
                    createEl("h3", { className: "emergency-banner__title", text: title }),
                    createEl("p", { className: "emergency-banner__desc", text: description })
                )
            ),
            createEl("div", { className: "emergency-banner__actions" }, btnAttend)
        );
    }

    openAttendModal(incident) {
        this.attendError.textContent = "";
        this.attendError.classList.add("is-hidden");
        document.getElementById("attendIncidentId").value = incident.id;
        document.getElementById("attendNote").value = "";
        const label =
            incident.tipo_alerta === "CORTE_220V"
                ? "Corte de Suministro Eléctrico 220V"
                : "Desviación Térmica Crítica";
        document.getElementById("attendIncidentSummary").textContent =
            `${label} registrado el ${formatChileDateTime(incident.timestamp)} (${Number(incident.temperatura_registrada).toFixed(1)} °C).`;
        this.attendModal.open();
    }

    async handleAttendSubmit(event) {
        event.preventDefault();
        this.attendError.classList.add("is-hidden");

        const id = document.getElementById("attendIncidentId").value;
        const nota = document.getElementById("attendNote").value.trim();

        this.btnConfirmAttend.disabled = true;
        try {
            await apiClient.post(`monitor/incidents/${encodeURIComponent(id)}/attend/`, {
                nota_atencion: nota,
            });
            this.attendModal.close();
            showToast("Incidente confirmado como ATENDIDO.", "success");
            await this.fetchLiveSnapshot();
        } catch (err) {
            this.attendError.textContent =
                err instanceof ApiError ? err.message : "No se pudo confirmar la atención.";
            this.attendError.classList.remove("is-hidden");
        } finally {
            this.btnConfirmAttend.disabled = false;
        }
    }
}

document.addEventListener("DOMContentLoaded", () => {
    new LiveMonitorController();
});
