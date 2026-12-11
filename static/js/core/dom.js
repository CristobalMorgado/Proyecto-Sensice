/**
 * Helpers seguros de manipulación del DOM (OWASP A03 — Prevención de XSS).
 * Reemplaza completamente el uso inseguro de innerHTML con datos dinámicos.
 */

export function clearElement(element) {
    while (element && element.firstChild) {
        element.removeChild(element.firstChild);
    }
}

export function createEl(tag, options = {}, ...children) {
    const el = document.createElement(tag);

    if (options.className) {
        el.className = options.className;
    }
    if (options.text !== undefined) {
        el.textContent = String(options.text);
    }
    if (options.attrs) {
        for (const [key, value] of Object.entries(options.attrs)) {
            if (value !== null && value !== undefined) {
                el.setAttribute(key, String(value));
            }
        }
    }
    if (options.dataset) {
        for (const [key, value] of Object.entries(options.dataset)) {
            if (value !== null && value !== undefined) {
                el.dataset[key] = String(value);
            }
        }
    }

    for (const child of children) {
        if (child === null || child === undefined) continue;
        if (typeof child === "string" || typeof child === "number") {
            el.appendChild(document.createTextNode(String(child)));
        } else {
            el.appendChild(child);
        }
    }
    return el;
}

export function parseUtcIso(isoString) {
    if (!isoString) return null;
    const raw = String(isoString).trim();
    if (!raw) return null;
    // Defensivo: si llega un ISO datetime sin zona horaria (naive UTC), añadir "Z" explícita
    const normalized =
        raw.includes("T") && !/(?:Z|[+-]\d{2}:?\d{2})$/i.test(raw) ? `${raw}Z` : raw;
    const date = new Date(normalized);
    return Number.isNaN(date.getTime()) ? null : date;
}

export function formatChileDateTime(isoString) {
    const date = parseUtcIso(isoString);
    if (!date) return "--";
    return date.toLocaleString("es-CL", {
        timeZone: "America/Santiago",
        day: "2-digit",
        month: "2-digit",
        year: "numeric",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
    });
}

export function formatCLP(amount) {
    const numeric = Number(amount);
    if (!Number.isFinite(numeric)) return "$0";
    return new Intl.NumberFormat("es-CL", {
        style: "currency",
        currency: "CLP",
        maximumFractionDigits: 0,
    }).format(numeric);
}

export function showAlertBox(element, message) {
    if (!element) return;
    element.textContent = String(message || "");
    element.classList.remove("is-hidden");
}

export function hideAlertBox(element) {
    if (!element) return;
    element.textContent = "";
    element.classList.add("is-hidden");
}
