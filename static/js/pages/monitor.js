/**
 * Módulo frontend del Dashboard de Monitoreo en Tiempo Real.
 * - Actualiza temperatura, semáforo (OPTIMO / PREVENTIVO / CRITICO), gráfico Chart.js y banners
 *   sin recargar la página (< 2 s).
 * - Incluye barra deslizadora de horario (pan), control de zoom de detalle (cada 5 min <-> completo)
 *   y botón para ampliar/reducir el área del gráfico.
 * - Cero uso de innerHTML (OWASP A03) y polling consciente de visibilidad de pestaña.
 */

import { apiClient, ApiError } from "../core/apiClient.js";
import { clearElement, createEl, formatChileDateTime, hideAlertBox, parseUtcIso, showAlertBox } from "../core/dom.js";
import { ModalController, showToast } from "../core/ui.js";

const POLL_INTERVAL_MS = 5000;
const MIN_VISIBLE_POINTS = 5;
const GAUGE_CIRCUMFERENCE = 163.36;

/**
 * Plugin Chart.js para pintar la franja sombreada de Zona Segura (temp_min a temp_max)
 * sobre el fondo más claro de la Curva Térmica Cryo-Aurora.
 */
const cryoSafeZonePlugin = {
    id: "cryoSafeZone",
    beforeDatasetsDraw(chart, _args, pluginOptions) {
        if (!pluginOptions || typeof pluginOptions.tempMin !== "number" || typeof pluginOptions.tempMax !== "number") {
            return;
        }
        const { ctx, chartArea, scales } = chart;
        if (!chartArea || !scales.y) return;

        const yTop = Math.max(chartArea.top, Math.min(chartArea.bottom, scales.y.getPixelForValue(pluginOptions.tempMax)));
        const yBottom = Math.max(chartArea.top, Math.min(chartArea.bottom, scales.y.getPixelForValue(pluginOptions.tempMin)));
        const bandHeight = yBottom - yTop;
        if (bandHeight <= 4) return;

        ctx.save();
        ctx.fillStyle = "rgba(16, 185, 129, 0.13)";
        ctx.fillRect(chartArea.left, yTop, chartArea.right - chartArea.left, bandHeight);

        if (bandHeight >= 22) {
            ctx.fillStyle = "rgba(167, 243, 208, 0.85)";
            ctx.font = "600 11.5px 'Segoe UI', system-ui, sans-serif";
            ctx.textAlign = "left";
            ctx.fillText(
                `Zona Segura (${pluginOptions.tempMin.toFixed(1)} °C – ${pluginOptions.tempMax.toFixed(1)} °C)`,
                chartArea.left + 10,
                yTop + 15
            );
        }
        ctx.restore();
    },
};

function formatShortTime(isoString, includeDate = false) {
    const date = parseUtcIso(isoString);
    if (!date) return "";
    const options = includeDate
        ? { timeZone: "America/Santiago", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }
        : { timeZone: "America/Santiago", hour: "2-digit", minute: "2-digit", second: "2-digit" };
    return date.toLocaleString("es-CL", options);
}

function formatElapsed(seconds) {
    if (seconds === null || seconds === undefined || !Number.isFinite(Number(seconds))) return "--";
    const total = Math.max(0, Math.floor(Number(seconds)));
    if (total < 60) return `${total} s`;
    const mins = Math.floor(total / 60);
    const remS = total % 60;
    if (mins < 60) return remS ? `${mins} min ${remS} s` : `${mins} min`;
    const hrs = Math.floor(mins / 60);
    const remM = mins % 60;
    return remM ? `${hrs} h ${remM} min` : `${hrs} h`;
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
        this.connectivityBadge = document.getElementById("connectivityBadge");
        this.btnToggleMaintenance = document.getElementById("btnToggleMaintenance");
        this.liveRefreshPill = document.getElementById("liveRefreshPill");
        this.currentConnectivity = null;
        this.equipmentTitle = document.getElementById("equipmentTitle");
        this.equipmentLocation = document.getElementById("equipmentLocation");
        this.lastTimestamp = document.getElementById("lastTimestamp");
        this.activeRangeText = document.getElementById("activeRangeText");
        this.thresholdAuditText = document.getElementById("thresholdAuditText");
        this.preventiveNotice = document.getElementById("preventiveNotice");
        this.currentTempDisplay = document.getElementById("currentTempDisplay");
        this.tempGaugeArc = document.getElementById("tempGaugeArc");
        this.tempZoneHint = document.getElementById("tempZoneHint");
        this.powerStatusDisplay = document.getElementById("powerStatusDisplay");
        this.powerBadgePill = document.getElementById("powerBadgePill");
        this.powerSubHint = document.getElementById("powerSubHint");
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
        this.btnToggleMaintenance?.addEventListener("click", () => this.handleToggleMaintenance());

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
            plugins: [cryoSafeZonePlugin],
            data: {
                labels: [],
                datasets: [
                    {
                        label: "Temperatura (°C)",
                        data: [],
                        borderColor: "#22d3ee",
                        backgroundColor: (context) => {
                            const { chart } = context;
                            const { ctx: c, chartArea } = chart;
                            if (!chartArea) return "rgba(34, 211, 238, 0.22)";
                            const gradient = c.createLinearGradient(0, chartArea.top, 0, chartArea.bottom);
                            if (this.currentThemeKey === "critical") {
                                gradient.addColorStop(0, "rgba(248, 113, 113, 0.38)");
                                gradient.addColorStop(1, "rgba(239, 68, 68, 0.02)");
                            } else if (this.currentThemeKey === "warn") {
                                gradient.addColorStop(0, "rgba(251, 191, 36, 0.34)");
                                gradient.addColorStop(1, "rgba(245, 158, 11, 0.02)");
                            } else {
                                gradient.addColorStop(0, "rgba(34, 211, 238, 0.38)");
                                gradient.addColorStop(1, "rgba(6, 214, 160, 0.03)");
                            }
                            return gradient;
                        },
                        borderWidth: 2.8,
                        pointRadius: 4,
                        pointBorderWidth: 1.8,
                        pointBorderColor: "#0f223b",
                        pointHoverRadius: 6.5,
                        fill: true,
                        tension: 0.32,
                    },
                    {
                        label: "Umbral Máx (°C)",
                        data: [],
                        borderColor: "rgba(248, 113, 113, 0.85)",
                        borderWidth: 1.6,
                        borderDash: [6, 5],
                        pointRadius: 0,
                        fill: false,
                    },
                    {
                        label: "Umbral Mín (°C)",
                        data: [],
                        borderColor: "rgba(125, 211, 252, 0.82)",
                        borderWidth: 1.6,
                        borderDash: [6, 5],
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
                    cryoSafeZone: {
                        tempMin: 2.0,
                        tempMax: 8.0,
                    },
                    legend: {
                        labels: {
                            color: "#e2e8f0",
                            usePointStyle: true,
                            boxWidth: 8,
                        },
                    },
                },
                scales: {
                    x: {
                        ticks: { color: "#cbd5e1", maxTicksLimit: 8 },
                        grid: { color: "rgba(148, 197, 255, 0.14)" },
                    },
                    y: {
                        suggestedMin: 0,
                        suggestedMax: 12,
                        ticks: {
                            color: "#cbd5e1",
                            callback: (val) => `${val} °C`,
                        },
                        grid: { color: "rgba(148, 197, 255, 0.16)" },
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
            conectividad,
            ultima_lectura,
            series,
            stats,
            incidentes_activos,
            insumos_activos_count,
            server_time,
        } = data;
        const estado = equipo.estado_actual || "OPTIMO";
        const conn = conectividad || { estado: "ONLINE", online: true, modo_mantenimiento: false };
        this.currentConnectivity = conn;
        const isOffline = conn.estado === "SIN_SENAL";
        const isMaintenance = Boolean(conn.modo_mantenimiento);

        this.equipmentTitle.textContent = `${equipo.nombre} (${equipo.codigo_equipo})`;
        this.equipmentLocation.textContent = equipo.ubicacion || "";
        this.activeRangeText.textContent = `${equipo.temp_min.toFixed(1)} °C a ${equipo.temp_max.toFixed(1)} °C`;
        this.thresholdAuditText.textContent = `(Ajustado por: ${equipo.umbral_actualizado_por_nombre})`;

        if (this.connectivityBadge) {
            if (isOffline) {
                this.connectivityBadge.className = "badge badge--offline";
                this.connectivityBadge.textContent = `SIN SEÑAL · hace ${formatElapsed(conn.segundos_sin_pulso)}`;
            } else if (isMaintenance) {
                this.connectivityBadge.className = "badge badge--warn";
                this.connectivityBadge.textContent = "MANTENIMIENTO";
            } else if (conn.estado === "ESPERANDO") {
                this.connectivityBadge.className = "badge badge--ice";
                this.connectivityBadge.textContent = "EN ESPERA";
            } else {
                this.connectivityBadge.className = "badge badge--ok";
                this.connectivityBadge.textContent = "SENSOR EN LÍNEA";
            }
        }

        if (this.btnToggleMaintenance) {
            this.btnToggleMaintenance.textContent = isMaintenance
                ? "Modo Mantenimiento: ON"
                : "Modo Mantenimiento: OFF";
            this.btnToggleMaintenance.classList.toggle("maintenance-toggle-btn--active", isMaintenance);
        }

        if (this.liveRefreshPill) {
            this.liveRefreshPill.className = isOffline
                ? "live-pill live-pill--offline"
                : isMaintenance
                ? "live-pill live-pill--maintenance"
                : "live-pill live-pill--aurora";
        }
        if (this.liveRefreshText) {
            if (isOffline) {
                this.liveRefreshText.textContent = `Sin señal · hace ${formatElapsed(conn.segundos_sin_pulso)}`;
            } else if (isMaintenance) {
                this.liveRefreshText.textContent = "Mantenimiento (avisos pausados)";
            } else {
                this.liveRefreshText.textContent = `En vivo · ${formatShortTime(server_time || new Date().toISOString())}`;
            }
        }

        const themeKey = estado === "CRITICO" ? "critical" : estado === "PREVENTIVO" ? "warn" : "ok";
        const labelMap = { OPTIMO: "ÓPTIMO", PREVENTIVO: "PREVENTIVO", CRITICO: "CRÍTICO" };

        this.heroCard.className = `card monitor-hero card--${themeKey}`;
        this.statusDot.className = `status-dot status-dot--${themeKey}`;
        this.statusBadge.className = `badge badge--${themeKey}`;
        this.statusBadge.textContent = labelMap[estado] || estado;
        this.currentTempDisplay.className = `monitor-temp monitor-temp--${themeKey}`;
        if (this.tempGaugeArc) {
            this.tempGaugeArc.setAttribute("class", `temp-gauge__arc temp-gauge__arc--${themeKey}`);
        }
        if (this.tempZoneHint) {
            if (isOffline) {
                this.tempZoneHint.className = "monitor-readout__hint monitor-readout__hint--offline";
                this.tempZoneHint.textContent = "Sin señal · última lectura conocida (no es actual)";
            } else {
                this.tempZoneHint.className = `monitor-readout__hint monitor-readout__hint--${themeKey}`;
                this.tempZoneHint.textContent =
                    themeKey === "critical"
                        ? "Desviación crítica activa"
                        : themeKey === "warn"
                        ? "1ra lectura fuera de umbral"
                        : "Estable en zona segura";
            }
        }
        this.preventiveNotice.classList.toggle("is-hidden", estado !== "PREVENTIVO");

        if (ultima_lectura) {
            this.currentTempDisplay.textContent = `${ultima_lectura.temperatura.toFixed(1)} °C`;
            this.lastTimestamp.textContent = formatChileDateTime(ultima_lectura.timestamp);

            if (this.tempGaugeArc) {
                const gaugeRatio = Math.max(0.08, Math.min(1, ultima_lectura.temperatura / 13));
                const dashOffset = (GAUGE_CIRCUMFERENCE * (1 - gaugeRatio)).toFixed(1);
                this.tempGaugeArc.setAttribute("stroke-dashoffset", dashOffset);
            }

            const isPowerCut = ultima_lectura.estado_energia === "CORTE_220V";
            this.powerStatusDisplay.className = isPowerCut
                ? "power-indicator power-indicator--warn"
                : "power-indicator power-indicator--ok";
            this.powerStatusDisplay.textContent = isOffline
                ? "Sin comunicación con el nodo"
                : isPowerCut
                ? "Batería Respaldo (CORTE 220V)"
                : "Red Normal (220V)";
            if (this.powerBadgePill) {
                this.powerBadgePill.className = isOffline
                    ? "badge badge--offline"
                    : isPowerCut
                    ? "badge badge--warn"
                    : "badge badge--ok";
                this.powerBadgePill.textContent = isOffline ? "SIN SEÑAL" : isPowerCut ? "BATERÍA" : "220V OK";
            }
            if (this.powerSubHint) {
                this.powerSubHint.textContent = isOffline
                    ? "Verifica Wi-Fi / Hotspot o batería del Arduino"
                    : isPowerCut
                    ? "Corte 220V detectado · Respaldo activo"
                    : "Suministro eléctrico estable";
            }
        } else {
            this.currentTempDisplay.textContent = "-- °C";
            this.lastTimestamp.textContent = "Sin lecturas aún";
            if (this.tempGaugeArc) {
                this.tempGaugeArc.setAttribute("stroke-dashoffset", "140");
            }
            this.powerStatusDisplay.className = "power-indicator power-indicator--ok";
            this.powerStatusDisplay.textContent = "Esperando señal del sensor";
            if (this.powerBadgePill) {
                this.powerBadgePill.className = "badge badge--ice";
                this.powerBadgePill.textContent = "EN ESPERA";
            }
            if (this.powerSubHint) {
                this.powerSubHint.textContent = "A la espera del primer pulso";
            }
        }

        this.kpiMinTemp.textContent = stats.min_temp !== null ? `${stats.min_temp.toFixed(1)} °C` : "-- °C";
        this.kpiAvgTemp.textContent = stats.avg_temp !== null ? `${stats.avg_temp.toFixed(1)} °C` : "-- °C";
        this.kpiMaxTemp.textContent = stats.max_temp !== null ? `${stats.max_temp.toFixed(1)} °C` : "-- °C";
        this.kpiInsumosCount.textContent = `${insumos_activos_count} activos`;

        this.fullSeries = series || [];
        this.currentEquipo = equipo;
        this.currentThemeKey = themeKey;

        this.renderVisibleChartSlice();
        this.renderEmergencyBannersAndIncidents(incidentes_activos || [], conn);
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
            themeKey === "critical" ? "#f87171" : themeKey === "warn" ? "#fbbf24" : "#22d3ee";

        const pointColors = visibleSlice.map((item) => {
            if (item.evento === "CRITICO") return "#ef4444";
            if (item.evento === "PREVENTIVO") return "#f59e0b";
            return "#22d3ee";
        });

        this.chart.options.plugins.cryoSafeZone.tempMin = Number(equipo.temp_min);
        this.chart.options.plugins.cryoSafeZone.tempMax = Number(equipo.temp_max);

        this.chart.data.labels = labels;
        this.chart.data.datasets[0].data = values;
        this.chart.data.datasets[0].borderColor = lineColor;
        this.chart.data.datasets[0].pointBackgroundColor = pointColors;
        this.chart.data.datasets[1].data = maxLine;
        this.chart.data.datasets[2].data = minLine;

        const minVal = Math.min(equipo.temp_min - 2, ...(values.length ? values : [0]));
        const maxVal = Math.max(equipo.temp_max + 2, ...(values.length ? values : [12]));
        this.chart.options.scales.y.suggestedMin = Math.floor(minVal);
        this.chart.options.scales.y.suggestedMax = Math.ceil(maxVal);

        this.chart.update("none");
    }

    renderEmergencyBannersAndIncidents(incidents, conn = null) {
        clearElement(this.emergencyContainer);
        clearElement(this.incidentsList);

        const showOfflineBanner =
            conn && conn.estado === "SIN_SENAL" && !conn.sin_senal_confirmado;

        if (showOfflineBanner) {
            const tempTxt =
                conn.ultima_temperatura !== null && conn.ultima_temperatura !== undefined
                    ? `${Number(conn.ultima_temperatura).toFixed(1)} °C`
                    : "-- °C";
            this.emergencyContainer.appendChild(
                this.buildOfflineBanner(
                    "¡NODO SIN SEÑAL — SIN NUEVAS LECTURAS!",
                    `Sin nuevos registros hace ${formatElapsed(conn.segundos_sin_pulso)} (última lectura conocida: ${tempTxt} el ${formatChileDateTime(conn.ultima_comunicacion_en)}). Posible caída de Wi-Fi/Hotspot o apagado completo del Arduino.`
                )
            );
        }

        if (incidents.length === 0) {
            this.emergencyContainer.classList.toggle("is-hidden", !showOfflineBanner);
            this.incidentsSection.classList.add("is-hidden");
            return;
        }

        const latestPowerCut = incidents.find((i) => i.tipo_alerta === "CORTE_220V");
        const latestTempCrit = incidents.find((i) => i.tipo_alerta === "TEMP_CRITICA");

        if (latestPowerCut) {
            const count = Number(latestPowerCut.lecturas_en_episodio || 1);
            this.emergencyContainer.appendChild(
                this.buildEmergencyBanner(
                    latestPowerCut,
                    "power",
                    "¡CORTE DE SUMINISTRO ELÉCTRICO 220V DETECTADO!",
                    `Operando con batería de respaldo desde ${formatChileDateTime(latestPowerCut.timestamp)} (${count} lectura${count === 1 ? "" : "s"} en episodio). Notificación por correo ${latestPowerCut.notificado_smtp ? "enviada" : "en proceso"}.`
                )
            );
        }

        if (latestTempCrit) {
            const tempActual = Number(
                latestTempCrit.ultima_temperatura ?? latestTempCrit.temperatura_registrada
            ).toFixed(1);
            const tempPico = Number(
                latestTempCrit.temp_extrema ?? latestTempCrit.temperatura_registrada
            ).toFixed(1);
            const count = Number(latestTempCrit.lecturas_en_episodio || 1);
            const tituloTipo =
                latestTempCrit.direccion_termica === "BAJA"
                    ? `¡ALERTA DE CONGELAMIENTO (${tempActual} °C)!`
                    : `¡ALERTA DE RUPTURA DE CADENA DE FRÍO (${tempActual} °C)!`;
            this.emergencyContainer.appendChild(
                this.buildEmergencyBanner(
                    latestTempCrit,
                    "thermal",
                    tituloTipo,
                    `Episodio activo desde ${formatChileDateTime(latestTempCrit.timestamp)} · Pico: ${tempPico} °C · ${count} lectura${count === 1 ? "" : "s"} agrupada${count === 1 ? "" : "s"}. Correo de alerta ${latestTempCrit.notificado_smtp ? "despachado" : "en proceso"}.`
                )
            );
        }

        this.emergencyContainer.classList.remove("is-hidden");
        this.incidentsSection.classList.remove("is-hidden");
        this.incidentsBadge.textContent = `${incidents.length} episodio${incidents.length === 1 ? "" : "s"} activo${incidents.length === 1 ? "" : "s"}`;

        for (const inc of incidents) {
            const tipoTexto =
                inc.tipo_alerta === "CORTE_220V"
                    ? "Corte Eléctrico 220V (Confirmación global)"
                    : inc.direccion_termica === "BAJA"
                        ? "Desviación Térmica Baja / Congelamiento (Confirmación global)"
                        : "Ruptura de Cadena de Frío (Confirmación global)";

            const tempActual = Number(inc.ultima_temperatura ?? inc.temperatura_registrada).toFixed(1);
            const tempPico = Number(inc.temp_extrema ?? inc.temperatura_registrada).toFixed(1);
            const count = Number(inc.lecturas_en_episodio || 1);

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
                        createEl("span", { text: `Inicio: ${formatChileDateTime(inc.timestamp)}` }),
                        createEl("span", { text: `Actual: ${tempActual} °C (Pico: ${tempPico} °C)` }),
                        createEl("span", { text: `Lecturas agrupadas: ${count}` }),
                        createEl("span", {
                            text: inc.notificado_smtp ? "Correo de alerta: Enviado" : "Correo de alerta: Pendiente",
                        })
                    )
                ),
                attendBtn
            );
            this.incidentsList.appendChild(card);
        }
    }

    buildOfflineBanner(title, description) {
        const btnAck = createEl("button", {
            className: "btn btn--secondary btn--sm",
            text: "Confirmar Aviso Sin Señal",
            attrs: { type: "button" },
        });
        btnAck.addEventListener("click", async () => {
            btnAck.disabled = true;
            try {
                await apiClient.post("monitor/connectivity/ack/", {});
                showToast("Aviso de pérdida de señal confirmado.", "info");
                await this.fetchLiveSnapshot();
            } catch (err) {
                showToast(
                    err instanceof ApiError ? err.message : "No se pudo confirmar el aviso.",
                    "error"
                );
                btnAck.disabled = false;
            }
        });

        return createEl(
            "div",
            { className: "emergency-banner emergency-banner--offline", attrs: { role: "alert" } },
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
            createEl("div", { className: "emergency-banner__actions" }, btnAck)
        );
    }

    async handleToggleMaintenance() {
        if (!this.btnToggleMaintenance || !this.currentConnectivity) return;
        const nextValue = !Boolean(this.currentConnectivity.modo_mantenimiento);
        this.btnToggleMaintenance.disabled = true;
        try {
            await apiClient.put("monitor/connectivity/", { modo_mantenimiento: nextValue });
            showToast(
                nextValue
                    ? "Modo Mantenimiento activado: correos por 'Sin Señal' pausados."
                    : "Vigilancia de conectividad reactivada.",
                nextValue ? "info" : "success"
            );
            await this.fetchLiveSnapshot();
        } catch (err) {
            showToast(
                err instanceof ApiError ? err.message : "No se pudo cambiar el modo mantenimiento.",
                "error"
            );
        } finally {
            this.btnToggleMaintenance.disabled = false;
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
        hideAlertBox(this.attendError);
        document.getElementById("attendIncidentId").value = incident.id;
        document.getElementById("attendNote").value = "";
        const label =
            incident.tipo_alerta === "CORTE_220V"
                ? "Corte de Suministro Eléctrico 220V"
                : "Desviación Térmica Crítica";
        const tempActual = Number(incident.ultima_temperatura ?? incident.temperatura_registrada).toFixed(1);
        const count = Number(incident.lecturas_en_episodio || 1);
        document.getElementById("attendIncidentSummary").textContent =
            `${label} iniciado el ${formatChileDateTime(incident.timestamp)} (Actual: ${tempActual} °C · ${count} lectura${count === 1 ? "" : "s"} agrupada${count === 1 ? "" : "s"}).`;
        this.attendModal.open();
    }

    async handleAttendSubmit(event) {
        event.preventDefault();
        hideAlertBox(this.attendError);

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
            showAlertBox(
                this.attendError,
                err instanceof ApiError ? err.message : "No se pudo confirmar la atención."
            );
        } finally {
            this.btnConfirmAttend.disabled = false;
        }
    }
}

document.addEventListener("DOMContentLoaded", () => {
    new LiveMonitorController();
});
