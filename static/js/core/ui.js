/**
 * Utilidades de interfaz reutilizables (Drawer móvil, Modales accesibles, Toasts, Toggle de clave).
 * 100% libre de inline JS/HTML (compatible con CSP estricta).
 */

import { createEl } from "./dom.js";

export function showToast(message, variant = "info", durationMs = 4000) {
    const stack = document.getElementById("toastStack");
    if (!stack) return;

    const toast = createEl("div", {
        className: `toast toast--${variant}`,
        text: message,
        attrs: { role: "status" },
    });

    stack.appendChild(toast);
    window.setTimeout(() => {
        toast.remove();
    }, durationMs);
}

export class ModalController {
    constructor(modalId) {
        this.modal = document.getElementById(modalId);
        if (!this.modal) return;

        this.modal.addEventListener("click", (event) => {
            if (event.target === this.modal || event.target.closest("[data-modal-close]")) {
                this.close();
            }
        });

        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && !this.modal.classList.contains("is-hidden")) {
                this.close();
            }
        });
    }

    open() {
        if (!this.modal) return;
        this.modal.classList.remove("is-hidden");
        const firstInput = this.modal.querySelector("input:not([type='hidden']), button");
        if (firstInput) firstInput.focus();
    }

    close() {
        if (!this.modal) return;
        this.modal.classList.add("is-hidden");
    }
}

function initMobileDrawer() {
    const toggleBtn = document.getElementById("mobileMenuToggle");
    const closeBtn = document.getElementById("mobileMenuClose");
    const drawer = document.getElementById("mobileDrawer");
    const backdrop = document.getElementById("mobileDrawerBackdrop");

    if (!toggleBtn || !drawer || !backdrop) return;

    const openDrawer = () => {
        drawer.classList.remove("is-hidden");
        backdrop.classList.remove("is-hidden");
        toggleBtn.setAttribute("aria-expanded", "true");
    };

    const closeDrawer = () => {
        drawer.classList.add("is-hidden");
        backdrop.classList.add("is-hidden");
        toggleBtn.setAttribute("aria-expanded", "false");
    };

    toggleBtn.addEventListener("click", openDrawer);
    if (closeBtn) closeBtn.addEventListener("click", closeDrawer);
    backdrop.addEventListener("click", closeDrawer);

    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && !drawer.classList.contains("is-hidden")) {
            closeDrawer();
        }
    });
}

function initPasswordToggles() {
    document.querySelectorAll("[data-toggle-password]").forEach((button) => {
        button.addEventListener("click", () => {
            const targetId = button.getAttribute("data-toggle-password");
            const input = targetId ? document.getElementById(targetId) : null;
            if (!input) return;
            input.type = input.type === "password" ? "text" : "password";
        });
    });
}

async function pingServerHealth(timeoutMs = 55000) {
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), timeoutMs);
    try {
        await fetch("/api/v1/health/", {
            method: "GET",
            cache: "no-store",
            credentials: "same-origin",
            signal: controller.signal,
        });
    } catch {
        // Si falla la red, el submit posterior mostrará el estado real del navegador.
    } finally {
        window.clearTimeout(timer);
    }
}

function initColdStartSafeLogout() {
    const forms = document.querySelectorAll("form[data-logout-form]");
    if (!forms.length) return;

    forms.forEach((form) => {
        form.addEventListener("submit", async (event) => {
            if (form.dataset.serverAwake === "1") return;
            event.preventDefault();

            const submitBtn = form.querySelector("button[type='submit']");
            if (submitBtn) {
                submitBtn.disabled = true;
                submitBtn.textContent = "Saliendo...";
            }

            // Despierta silenciosamente a Render si llevaba >15 min inactivo antes de enviar POST /logout/
            await pingServerHealth();
            form.dataset.serverAwake = "1";
            form.submit();
        });
    });
}

function initActiveTabKeepAlive() {
    if (!document.querySelector("form[data-logout-form]")) return;

    const KEEP_ALIVE_INTERVAL_MS = 10 * 60 * 1000; // 10 min (menor a los 15 min de suspensión de Render Free)
    let lastPingAt = Date.now();

    const maybePing = () => {
        if (document.visibilityState !== "visible") return;
        const now = Date.now();
        if (now - lastPingAt >= KEEP_ALIVE_INTERVAL_MS) {
            lastPingAt = now;
            pingServerHealth(25000);
        }
    };

    window.setInterval(maybePing, 60 * 1000);
    document.addEventListener("visibilitychange", () => {
        if (document.visibilityState === "visible" && Date.now() - lastPingAt >= KEEP_ALIVE_INTERVAL_MS) {
            lastPingAt = Date.now();
            pingServerHealth(45000);
        }
    });
}

document.addEventListener("DOMContentLoaded", () => {
    initMobileDrawer();
    initPasswordToggles();
    initColdStartSafeLogout();
    initActiveTabKeepAlive();
});
