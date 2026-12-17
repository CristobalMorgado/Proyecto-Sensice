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

const POLL_INTERVAL_MS = 3000;
const LIVE_TICK_INTERVAL_MS = 1000;
const LIVE_STRIP_CAPACITY = 90;
const MIN_VISIBLE_POINTS = 5;
const GAUGE_CIRCUMFERENCE = 163.36;

/**
 * Plugin Chart.js para pintar la franja sombreada de Zona Segura (temp_min a temp_max)
 * sobre el fondo más claro del Dashboard Cryo-Aurora.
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

        if (bandHeight >= 20) {
            const plotWidth = chartArea.right - chartArea.left;
            const isNarrowPlot = plotWidth < 250;
            const zoneText = isNarrowPlot
                ? "Zona Segura"
                : `Zona Segura (${pluginOptions.tempMin.toFixed(1)} °C – ${pluginOptions.tempMax.toFixed(1)} °C)`;
            ctx.fillStyle = "rgba(167, 243, 208, 0.85)";
            ctx.font = isNarrowPlot
                ? "600 10.5px 'Segoe UI', system-ui, sans-serif"
                : "600 11.5px 'Segoe UI', system-ui, sans-serif";
            ctx.textAlign = "left";
            ctx.fillText(zoneText, chartArea.left + 8, yTop + 14);
        }
        ctx.restore();
    },
};

/**
 * Plugin Chart.js estilo MSI Afterburner:
 * Dibuja la punta luminosa viva y la pastilla flotante de temperatura anclada al borde derecho,
 * siguiendo la altura exacta del último punto de la línea en tiempo real.
 */
const cryoAfterburnerTagPlugin = {
    id: "cryoAfterburnerTag",
    afterDatasetsDraw(chart, _args, pluginOptions) {
        if (!pluginOptions || pluginOptions.value === null || pluginOptions.value === undefined) {
            return;
        }
        const meta = chart.getDatasetMeta(0);
        if (!meta || !meta.data || meta.data.length === 0) return;

        const lastPoint = meta.data[meta.data.length - 1];
        if (!lastPoint || !Number.isFinite(lastPoint.x) || !Number.isFinite(lastPoint.y)) return;

        const { ctx, chartArea } = chart;
        if (!chartArea) return;

        const isOffline = Boolean(pluginOptions.isOffline);
        const accentColor = pluginOptions.color || "#22d3ee";
        const labelTxt = isOffline ? "SIN SEÑAL" : `${Number(pluginOptions.value).toFixed(1)} °C`;
        const tipX = lastPoint.x;
        const tipY = Math.max(chartArea.top + 2, Math.min(chartArea.bottom - 2, lastPoint.y));

        const isCompactCanvas = chart.width < 460;
        const boxGap = isCompactCanvas ? 6 : 8;
        const boxW = isCompactCanvas ? (isOffline ? 62 : 56) : 74;
        const boxH = isCompactCanvas ? 22 : 24;
        const boxX = chartArea.right + boxGap;
        const boxY = Math.max(chartArea.top, Math.min(chartArea.bottom - boxH, tipY - boxH / 2));

        ctx.save();

        // Línea guía punteada horizontal hasta la etiqueta flotante derecha
        ctx.setLineDash([2, 3]);
        ctx.strokeStyle = "rgba(241, 245, 249, 0.42)";
        ctx.lineWidth = 1;
        ctx.beginPath();
        ctx.moveTo(tipX, tipY);
        ctx.lineTo(boxX, tipY);
        ctx.stroke();
        ctx.setLineDash([]);

        // Halo y punto luminoso en la punta viva
        ctx.beginPath();
        ctx.arc(tipX, tipY, isCompactCanvas ? 6.5 : 7.5, 0, Math.PI * 2);
        ctx.fillStyle = isOffline ? "rgba(167, 139, 250, 0.28)" : "rgba(56, 189, 248, 0.25)";
        ctx.fill();

        ctx.beginPath();
        ctx.arc(tipX, tipY, isCompactCanvas ? 3.8 : 4.3, 0, Math.PI * 2);
        ctx.fillStyle = accentColor;
        ctx.fill();
        ctx.lineWidth = 1.8;
        ctx.strokeStyle = "#0b172a";
        ctx.stroke();

        // Pastilla numérica flotante (borde derecho)
        ctx.fillStyle = accentColor;
        ctx.beginPath();
        if (typeof ctx.roundRect === "function") {
            ctx.roundRect(boxX, boxY, boxW, boxH, 6);
        } else {
            ctx.rect(boxX, boxY, boxW, boxH);
        }
        ctx.fill();

        ctx.fillStyle = "#07111f";
        ctx.font = isCompactCanvas
            ? "700 10.5px Consolas, 'Cascadia Mono', monospace"
            : "700 11.5px Consolas, 'Cascadia Mono', monospace";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(labelTxt, boxX + boxW / 2, boxY + boxH / 2 + 0.5);

        ctx.restore();
    },
};

function formatClockOnly(dateObj) {
    return dateObj.toLocaleTimeString("es-CL", {
        timeZone: "America/Santiago",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
    });
}

function formatShortTime(isoString, includeDate = false) {
    const date = parseUtcIso(isoString);
    if (!date) return "";
    const options = includeDate
        ? {
              timeZone: "America/Santiago",
              day: "2-digit",
              month: "2-digit",
              hour: "2-digit",
              minute: "2-digit",
              hour12: false,
          }
        : {
              timeZone: "America/Santiago",
              hour: "2-digit",
              minute: "2-digit",
              second: "2-digit",
              hour12: false,
          };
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
        this.liveTickTimer = null;

        // Estado interactivo del visor del gráfico (osciloscopio en vivo + pan/zoom histórico)
        this.fullSeries = [];
        this.liveStripPoints = [];
        this.latestReading = null;
        this.lastPulseDate = null;
        this.currentEquipo = null;
        this.currentThemeKey = "ok";
        this.currentTempThemeKey = "ok";
        this.zoomPercent = 100; // 100 = vista completa; menor = más zoom de detalle
        this.panPercent = 100;  // 100 = anclado al presente ("En vivo")
        this.isChartExpanded = false;
        this.isCompactViewport = null;
        this.pending24hFetch = false;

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
        this.preventiveNotice = document.getElementById("preventiveNotice");
        this.tempReadoutCard = document.getElementById("tempReadoutCard");
        this.powerReadoutCard = document.getElementById("powerReadoutCard");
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
        this.chartScrollbar = document.getElementById("chartScrollbar");
        this.zoomSlider = document.getElementById("chartZoomSlider");
        this.btnZoomIn = document.getElementById("btnZoomIn");
        this.btnZoomOut = document.getElementById("btnZoomOut");
        this.btnResetChartView = document.getElementById("btnResetChartView");
        this.chartRangeLabel = document.getElementById("chartRangeLabel");
        this.chartZoomLabel = document.getElementById("chartZoomLabel");
        this.stripModeTag = document.getElementById("stripModeTag");
        this.stripPulseAge = document.getElementById("stripPulseAge");

        this.attendModal = new ModalController("attendIncidentModal");
        this.attendForm = document.getElementById("formAttendIncident");
        this.attendError = document.getElementById("attendIncidentError");
        this.btnConfirmAttend = document.getElementById("btnConfirmAttend");

        this.initChart();
        this.bindEvents();
        this.syncScrollbarPosition(100);
        this.fetchLiveSnapshot();
        this.startPolling();
        this.startLiveStripTicker();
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

        this.chartScrollbar?.addEventListener("input", () => {
            if (!this.chartScrollbar) return;
            const nextPan = Math.max(
                0,
                Math.min(100, Math.round(Number(this.chartScrollbar.value)))
            );
            this.panPercent = nextPan;

            // Al desplazar la barra hacia atrás, activa exploración horaria del día
            if (nextPan < 98) {
                if (this.zoomPercent >= 100) {
                    this.zoomPercent = 35;
                    if (this.zoomSlider) this.zoomSlider.value = "35";
                }
                if (this.currentWindow === "recent" && !this.pending24hFetch) {
                    this.currentWindow = "24h";
                    this.updateWindowButtons("24h");
                    this.pending24hFetch = true;
                    this.fetchLiveSnapshot().finally(() => {
                        this.pending24hFetch = false;
                    });
                }
            }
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
            this.currentWindow = "recent";
            this.liveStripPoints = [];
            this.updateWindowButtons("recent");
            this.zoomPercent = 100;
            this.panPercent = 100;
            if (this.zoomSlider) this.zoomSlider.value = "100";
            this.syncScrollbarPosition(100);
            this.fetchLiveSnapshot();
        });

        this.attendForm?.addEventListener("submit", (event) => this.handleAttendSubmit(event));
        this.btnToggleMaintenance?.addEventListener("click", () => this.handleToggleMaintenance());

        window.addEventListener("resize", () => {
            if (this.applyResponsiveChartLayout()) {
                this.chart?.update("none");
            }
        });

        document.addEventListener("visibilitychange", () => {
            if (document.visibilityState === "visible") {
                this.fetchLiveSnapshot();
            }
        });
    }

    applyResponsiveChartLayout() {
        if (!this.chart) return false;
        const isCompact = window.innerWidth < 640;
        if (this.isCompactViewport === isCompact) return false;
        this.isCompactViewport = isCompact;

        const opts = this.chart.options;
        opts.layout.padding.right = isCompact ? 68 : 88;
        opts.plugins.legend.labels.boxWidth = isCompact ? 7 : 8;
        opts.plugins.legend.labels.boxHeight = isCompact ? 7 : 8;
        opts.plugins.legend.labels.padding = isCompact ? 8 : 14;
        opts.plugins.legend.labels.font = { size: isCompact ? 10.5 : 12 };

        opts.scales.x.ticks.maxTicksLimit = isCompact ? 4 : 7;
        opts.scales.x.ticks.maxRotation = 0;
        opts.scales.x.ticks.font = { size: isCompact ? 10 : 11.5 };
        opts.scales.y.ticks.font = { size: isCompact ? 10.5 : 11.5 };
        return true;
    }

    updateWindowButtons(windowKey) {
        document.querySelectorAll("[data-window]").forEach((btn) => {
            const active = btn.getAttribute("data-window") === windowKey;
            btn.className = active ? "btn btn--primary btn--sm" : "btn btn--secondary btn--sm";
            btn.setAttribute("aria-pressed", String(active));
        });
    }

    syncScrollbarPosition(percent) {
        if (!this.chartScrollbar) return;
        const clamped = Math.max(0, Math.min(100, Math.round(Number(percent))));
        this.chartScrollbar.value = String(clamped);
    }

    setWindow(windowKey) {
        this.currentWindow = windowKey;
        if (windowKey === "recent") {
            this.liveStripPoints = [];
        }
        this.panPercent = 100;
        this.zoomPercent = 100;
        if (this.zoomSlider) this.zoomSlider.value = "100";
        this.syncScrollbarPosition(100);
        this.updateWindowButtons(windowKey);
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

    isLiveOscilloscopeActive() {
        return (
            this.currentWindow === "recent" &&
            this.panPercent >= 100 &&
            this.zoomPercent >= 100 &&
            this.latestReading !== null
        );
    }

    startLiveStripTicker() {
        if (this.liveTickTimer) window.clearInterval(this.liveTickTimer);
        this.liveTickTimer = window.setInterval(() => {
            if (document.visibilityState !== "visible") return;
            this.updateStripAgeIndicator();
            if (this.isLiveOscilloscopeActive()) {
                this.pushLiveStripTick();
                this.renderVisibleChartSlice();
            }
        }, LIVE_TICK_INTERVAL_MS);
    }

    seedLiveStripIfNeeded() {
        if (!this.latestReading || this.liveStripPoints.length > 0) return;

        const nowMs = Date.now();
        const isOffline = this.currentConnectivity?.estado === "SIN_SENAL";
        const seedPoints = [];

        // Construye los últimos LIVE_STRIP_CAPACITY segundos mapeando lecturas reales recientes
        const recentReadings = (this.fullSeries || [])
            .map((item) => ({
                tsMs: parseUtcIso(item.timestamp)?.getTime() || 0,
                temp: Number(item.temperatura),
                evento: item.evento || "NORMAL",
            }))
            .filter((item) => item.tsMs > 0)
            .sort((a, b) => a.tsMs - b.tsMs);

        const lastKnownTemp = Number(this.latestReading.temperatura);
        const lastKnownEvento = this.latestReading.evento || "NORMAL";
        const timeoutMs =
            Number(
                this.currentConnectivity?.timeout_efectivo_segundos ||
                    this.currentConnectivity?.timeout_segundos ||
                    60
            ) * 1000;

        for (let offset = LIVE_STRIP_CAPACITY - 1; offset >= 0; offset--) {
            const slotMs = nowMs - offset * 1000;
            let chosenTemp = lastKnownTemp;
            let chosenEvento = lastKnownEvento;
            let slotOffline = isOffline && offset === 0;

            if (recentReadings.length > 0) {
                let matched = recentReadings[0];
                for (const r of recentReadings) {
                    if (r.tsMs <= slotMs) {
                        matched = r;
                    } else {
                        break;
                    }
                }
                chosenTemp = matched.temp;
                chosenEvento = matched.evento;
                if (slotMs - matched.tsMs >= timeoutMs) {
                    slotOffline = true;
                }
            }

            seedPoints.push({
                label: formatClockOnly(new Date(slotMs)),
                temp: chosenTemp,
                evento: chosenEvento,
                offline: slotOffline,
            });
        }
        this.liveStripPoints = seedPoints;
    }

    pushLiveStripTick() {
        if (!this.latestReading) return;
        this.seedLiveStripIfNeeded();

        const isOffline = this.currentConnectivity?.estado === "SIN_SENAL";
        this.liveStripPoints.push({
            label: formatClockOnly(new Date()),
            temp: Number(this.latestReading.temperatura),
            evento: this.latestReading.evento || "NORMAL",
            offline: isOffline,
        });
        while (this.liveStripPoints.length > LIVE_STRIP_CAPACITY) {
            this.liveStripPoints.shift();
        }
    }

    updateStripAgeIndicator() {
        if (!this.stripPulseAge) return;
        const conn = this.currentConnectivity;
        if (!this.lastPulseDate && (!conn || conn.segundos_sin_pulso === null)) {
            this.stripPulseAge.className = "afterburner-stat afterburner-stat--age";
            this.stripPulseAge.textContent = "Último pulso: esperando...";
            return;
        }

        const elapsedSec = this.lastPulseDate
            ? Math.max(0, Math.floor((Date.now() - this.lastPulseDate.getTime()) / 1000))
            : Number(conn?.segundos_sin_pulso || 0);
        const isOffline = conn?.estado === "SIN_SENAL";

        if (isOffline) {
            this.stripPulseAge.className = "afterburner-stat afterburner-stat--offline";
            this.stripPulseAge.textContent = `Sin pulsos hace ${formatElapsed(elapsedSec)}`;
        } else {
            this.stripPulseAge.className = "afterburner-stat afterburner-stat--age";
            this.stripPulseAge.textContent = `Último pulso: hace ${formatElapsed(elapsedSec)}`;
        }
    }

    getTempColor(temp, evento, isOffline, equipo) {
        if (isOffline) return "#a78bfa";
        const outOfRange = equipo && (temp > equipo.temp_max || temp < equipo.temp_min);
        if (outOfRange) {
            return evento === "PREVENTIVO" ? "#f59e0b" : "#ef4444";
        }
        return "#22d3ee";
    }

    initChart() {
        const canvas = document.getElementById("liveTemperatureChart");
        if (!canvas || typeof window.Chart === "undefined") return;

        const ctx = canvas.getContext("2d");
        this.chart = new window.Chart(ctx, {
            type: "line",
            plugins: [cryoSafeZonePlugin, cryoAfterburnerTagPlugin],
            data: {
                labels: [],
                datasets: [
                    {
                        label: "Temperatura (°C)",
                        data: [],
                        borderColor: "#22d3ee",
                        segment: {
                            borderColor: (segCtx) => {
                                const pts = this.activeSegmentMeta;
                                const idx = segCtx.p1DataIndex;
                                if (!pts || !pts[idx]) return "#22d3ee";
                                return pts[idx].color;
                            },
                            borderDash: (segCtx) => {
                                const pts = this.activeSegmentMeta;
                                const idx = segCtx.p1DataIndex;
                                return pts && pts[idx] && pts[idx].offline ? [5, 4] : undefined;
                            },
                        },
                        backgroundColor: (context) => {
                            const { chart } = context;
                            const { ctx: c, chartArea } = chart;
                            if (!chartArea) return "rgba(34, 211, 238, 0.22)";
                            const gradient = c.createLinearGradient(0, chartArea.top, 0, chartArea.bottom);
                            if (this.currentConnectivity?.estado === "SIN_SENAL") {
                                gradient.addColorStop(0, "rgba(167, 139, 250, 0.26)");
                                gradient.addColorStop(1, "rgba(167, 139, 250, 0.02)");
                            } else if (this.currentTempThemeKey === "critical") {
                                gradient.addColorStop(0, "rgba(248, 113, 113, 0.36)");
                                gradient.addColorStop(1, "rgba(239, 68, 68, 0.02)");
                            } else if (this.currentTempThemeKey === "warn") {
                                gradient.addColorStop(0, "rgba(251, 191, 36, 0.32)");
                                gradient.addColorStop(1, "rgba(245, 158, 11, 0.02)");
                            } else {
                                gradient.addColorStop(0, "rgba(34, 211, 238, 0.36)");
                                gradient.addColorStop(1, "rgba(6, 214, 160, 0.03)");
                            }
                            return gradient;
                        },
                        borderWidth: 2.6,
                        pointRadius: 0,
                        pointBorderWidth: 1.5,
                        pointBorderColor: "#0f223b",
                        pointHoverRadius: 6,
                        fill: true,
                        tension: 0.22,
                    },
                    {
                        label: "Umbral Máx (°C)",
                        data: [],
                        borderColor: "rgba(248, 113, 113, 0.85)",
                        borderWidth: 1.5,
                        borderDash: [6, 5],
                        pointRadius: 0,
                        fill: false,
                    },
                    {
                        label: "Umbral Mín (°C)",
                        data: [],
                        borderColor: "rgba(125, 211, 252, 0.82)",
                        borderWidth: 1.5,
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
                layout: {
                    padding: {
                        right: 88,
                    },
                },
                interaction: { mode: "index", intersect: false },
                plugins: {
                    cryoSafeZone: {
                        tempMin: 2.0,
                        tempMax: 8.0,
                    },
                    cryoAfterburnerTag: {
                        value: null,
                        color: "#22d3ee",
                        isOffline: false,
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
                        ticks: { color: "#cbd5e1", maxTicksLimit: 7, maxRotation: 0 },
                        grid: { color: "rgba(148, 197, 255, 0.13)" },
                    },
                    y: {
                        suggestedMin: 0,
                        suggestedMax: 12,
                        ticks: {
                            color: "#cbd5e1",
                            callback: (val) => `${val} °C`,
                        },
                        grid: { color: "rgba(148, 197, 255, 0.15)" },
                    },
                },
            },
        });
        this.applyResponsiveChartLayout();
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

        this.equipmentTitle.textContent = equipo.nombre;
        this.equipmentLocation.textContent = equipo.ubicacion || "";
        this.activeRangeText.textContent = `${equipo.temp_min.toFixed(1)} °C a ${equipo.temp_max.toFixed(1)} °C`;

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

        // Aísla el estado visual de Temperatura para que un corte eléctrico con batería activa no tiña de rojo la temperatura segura
        let tempThemeKey = "ok";
        if (ultima_lectura) {
            const tempVal = Number(ultima_lectura.temperatura);
            const outOfRange = tempVal > equipo.temp_max || tempVal < equipo.temp_min;
            if (outOfRange) {
                tempThemeKey =
                    ultima_lectura.evento === "PREVENTIVO" || estado === "PREVENTIVO"
                        ? "warn"
                        : "critical";
            }
        }

        this.heroCard.className = `card monitor-hero card--${themeKey}`;
        this.statusDot.className = `status-dot status-dot--${themeKey}`;
        this.statusBadge.className = `badge badge--${themeKey}`;
        this.statusBadge.textContent = labelMap[estado] || estado;
        if (this.tempReadoutCard) {
            this.tempReadoutCard.className = `monitor-readout__card monitor-readout__card--temp monitor-readout__card--temp-${tempThemeKey}`;
        }
        this.currentTempDisplay.className = `monitor-temp monitor-temp--${tempThemeKey}`;
        if (this.tempGaugeArc) {
            this.tempGaugeArc.setAttribute("class", `temp-gauge__arc temp-gauge__arc--${tempThemeKey}`);
        }
        if (this.tempZoneHint) {
            if (isOffline) {
                this.tempZoneHint.className = "monitor-readout__hint monitor-readout__hint--offline";
                this.tempZoneHint.textContent = "Sin señal · última lectura conocida (no es actual)";
            } else {
                this.tempZoneHint.className = `monitor-readout__hint monitor-readout__hint--${tempThemeKey}`;
                this.tempZoneHint.textContent =
                    tempThemeKey === "critical"
                        ? "Desviación crítica activa"
                        : tempThemeKey === "warn"
                        ? "1ra lectura fuera de umbral"
                        : "Zona segura";
            }
        }
        this.preventiveNotice.classList.toggle("is-hidden", estado !== "PREVENTIVO");

        if (ultima_lectura) {
            this.currentTempDisplay.textContent = `${ultima_lectura.temperatura.toFixed(1)}\u00A0°C`;
            this.lastTimestamp.textContent = formatChileDateTime(ultima_lectura.timestamp);

            if (this.tempGaugeArc) {
                const gaugeRatio = Math.max(0.08, Math.min(1, ultima_lectura.temperatura / 13));
                const dashOffset = (GAUGE_CIRCUMFERENCE * (1 - gaugeRatio)).toFixed(1);
                this.tempGaugeArc.setAttribute("stroke-dashoffset", dashOffset);
            }

            const isPowerCut = ultima_lectura.estado_energia === "CORTE_220V";
            if (this.powerReadoutCard) {
                this.powerReadoutCard.className =
                    isPowerCut && !isOffline
                        ? "monitor-readout__card monitor-readout__card--power monitor-readout__card--power-warn"
                        : "monitor-readout__card monitor-readout__card--power";
            }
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
            this.currentTempDisplay.textContent = "--\u00A0°C";
            this.lastTimestamp.textContent = "Sin lecturas aún";
            if (this.powerReadoutCard) {
                this.powerReadoutCard.className = "monitor-readout__card monitor-readout__card--power";
            }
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
        this.latestReading = ultima_lectura || null;
        this.lastPulseDate = ultima_lectura ? parseUtcIso(ultima_lectura.timestamp) : null;
        this.currentEquipo = equipo;
        this.currentThemeKey = themeKey;
        this.currentTempThemeKey = tempThemeKey;

        this.seedLiveStripIfNeeded();
        this.updateStripAgeIndicator();
        this.renderVisibleChartSlice();
        this.renderEmergencyBanners(incidentes_activos || [], conn);
    }

    renderVisibleChartSlice() {
        if (!this.chart || !this.currentEquipo) return;
        const total = this.fullSeries.length;
        const equipo = this.currentEquipo;
        const conn = this.currentConnectivity;
        const isOfflineNow = conn?.estado === "SIN_SENAL";

        const canZoomOrPan = total > 2;
        if (this.chartScrollbar) {
            this.chartScrollbar.disabled = this.currentWindow !== "recent" && !canZoomOrPan;
        }
        if (this.zoomSlider) this.zoomSlider.disabled = !canZoomOrPan;
        if (this.btnZoomIn) this.btnZoomIn.disabled = !canZoomOrPan || this.zoomPercent <= 10;
        if (this.btnZoomOut) this.btnZoomOut.disabled = !canZoomOrPan || this.zoomPercent >= 100;

        if (this.chartZoomLabel) {
            const detailFactor = Math.round(10000 / Math.max(10, this.zoomPercent)) / 100;
            this.chartZoomLabel.textContent =
                this.zoomPercent >= 100 ? "Vista 100%" : `Zoom ${detailFactor.toFixed(1)}x`;
        }

        // MODO 1: Osciloscopio en vivo estilo MSI Afterburner (Recientes + 100% presente)
        if (this.isLiveOscilloscopeActive() && this.liveStripPoints.length > 0) {
            if (this.stripModeTag) {
                this.stripModeTag.className = isOfflineNow ? "badge badge--offline" : "badge badge--ok";
                this.stripModeTag.textContent = isOfflineNow ? "SIN SEÑAL" : "EN VIVO · 1 Hz";
            }

            const strip = this.liveStripPoints;
            const labels = strip.map((p) => p.label);
            const values = strip.map((p) => p.temp);
            const maxLine = strip.map(() => equipo.temp_max);
            const minLine = strip.map(() => equipo.temp_min);

            this.activeSegmentMeta = strip.map((p) => ({
                offline: p.offline,
                color: this.getTempColor(p.temp, p.evento, p.offline, equipo),
            }));

            const lastPt = strip[strip.length - 1];
            const tipColor = this.getTempColor(lastPt.temp, lastPt.evento, lastPt.offline, equipo);

            if (this.chartRangeLabel) {
                this.chartRangeLabel.textContent = `${labels[0]} → ${labels[labels.length - 1]}`;
            }

            this.chart.options.plugins.cryoSafeZone.tempMin = Number(equipo.temp_min);
            this.chart.options.plugins.cryoSafeZone.tempMax = Number(equipo.temp_max);
            this.chart.options.plugins.cryoAfterburnerTag = {
                value: lastPt.temp,
                color: tipColor,
                isOffline: lastPt.offline,
            };

            this.chart.data.labels = labels;
            this.chart.data.datasets[0].data = values;
            this.chart.data.datasets[0].borderColor = tipColor;
            this.chart.data.datasets[0].pointRadius = 0;
            this.chart.data.datasets[0].pointBackgroundColor = tipColor;
            this.chart.data.datasets[1].data = maxLine;
            this.chart.data.datasets[2].data = minLine;

            const minVal = Math.min(equipo.temp_min - 2, ...values);
            const maxVal = Math.max(equipo.temp_max + 2, ...values);
            this.chart.options.scales.y.suggestedMin = Math.floor(minVal);
            this.chart.options.scales.y.suggestedMax = Math.ceil(maxVal);

            this.chart.update("none");
            return;
        }

        // MODO 2: Explorador histórico (24h, 7d, o desplazamiento con scroll lateral)
        if (this.stripModeTag) {
            this.stripModeTag.className = "badge badge--ice";
            this.stripModeTag.textContent =
                this.currentWindow === "24h"
                    ? "HISTORIAL 24 H"
                    : this.currentWindow === "7d"
                    ? "HISTORIAL 7 DÍAS"
                    : "EXPLORANDO HISTORIAL";
        }

        let visibleSlice = this.fullSeries;
        if (canZoomOrPan) {
            const minSlice = Math.min(total, MIN_VISIBLE_POINTS);
            const rawCount = Math.round((total * this.zoomPercent) / 100);
            const maxZoomedCount = this.zoomPercent < 100 ? Math.max(2, total - 1) : total;
            const visibleCount = Math.max(
                Math.min(2, minSlice),
                Math.min(maxZoomedCount, Math.max(minSlice > maxZoomedCount ? 2 : minSlice, rawCount))
            );
            const maxStart = total - visibleCount;
            const startIndex = maxStart > 0 ? Math.round((maxStart * this.panPercent) / 100) : 0;
            visibleSlice = this.fullSeries.slice(startIndex, startIndex + visibleCount);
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
                this.chartRangeLabel.textContent = `${firstTs} → ${lastTs} (${visibleSlice.length} de ${total})`;
            }
        }

        const includeDate = this.currentWindow === "7d";
        const labels = visibleSlice.map((item) => formatShortTime(item.timestamp, includeDate));
        const values = visibleSlice.map((item) => item.temperatura);
        const maxLine = visibleSlice.map(() => equipo.temp_max);
        const minLine = visibleSlice.map(() => equipo.temp_min);

        this.activeSegmentMeta = visibleSlice.map((item) => ({
            offline: false,
            color: this.getTempColor(item.temperatura, item.evento, false, equipo),
        }));

        const pointColors = this.activeSegmentMeta.map((m) => m.color);
        const lastItem = visibleSlice.length ? visibleSlice[visibleSlice.length - 1] : null;
        const lastColor = lastItem
            ? this.getTempColor(lastItem.temperatura, lastItem.evento, false, equipo)
            : "#22d3ee";

        this.chart.options.plugins.cryoSafeZone.tempMin = Number(equipo.temp_min);
        this.chart.options.plugins.cryoSafeZone.tempMax = Number(equipo.temp_max);
        this.chart.options.plugins.cryoAfterburnerTag = {
            value: lastItem ? lastItem.temperatura : null,
            color: lastColor,
            isOffline: false,
        };

        this.chart.data.labels = labels;
        this.chart.data.datasets[0].data = values;
        this.chart.data.datasets[0].borderColor = lastColor;
        this.chart.data.datasets[0].pointRadius = visibleSlice.length > 60 ? 2 : 3.5;
        this.chart.data.datasets[0].pointBackgroundColor = pointColors;
        this.chart.data.datasets[1].data = maxLine;
        this.chart.data.datasets[2].data = minLine;

        const minVal = Math.min(equipo.temp_min - 2, ...(values.length ? values : [0]));
        const maxVal = Math.max(equipo.temp_max + 2, ...(values.length ? values : [12]));
        this.chart.options.scales.y.suggestedMin = Math.floor(minVal);
        this.chart.options.scales.y.suggestedMax = Math.ceil(maxVal);

        this.chart.update("none");
    }

    renderEmergencyBanners(incidents, conn = null) {
        clearElement(this.emergencyContainer);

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
