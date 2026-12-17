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
        resetPasswordToggles(this.modal);
        this.modal.classList.add("is-hidden");
    }
}

function applyPasswordVisibility(button, input, showPlainText) {
    input.type = showPlainText ? "text" : "password";
    button.classList.toggle("is-visible", showPlainText);
    button.setAttribute("aria-pressed", String(showPlainText));

    const holdLabel =
        button.getAttribute("data-label-show") || "Mantén presionado para ver la contraseña";
    const activeLabel = button.getAttribute("data-label-hide") || "Mostrando contraseña";
    const nextLabel = showPlainText ? activeLabel : holdLabel;
    button.setAttribute("aria-label", nextLabel);
    button.setAttribute("title", holdLabel);
}

export function resetPasswordToggles(root = document) {
    if (!root || typeof root.querySelectorAll !== "function") return;
    root.querySelectorAll("[data-toggle-password]").forEach((button) => {
        const targetId = button.getAttribute("data-toggle-password");
        const input = targetId ? document.getElementById(targetId) : null;
        if (!input) return;
        applyPasswordVisibility(button, input, false);
    });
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
        document.body.classList.add("is-drawer-open");
        toggleBtn.setAttribute("aria-expanded", "true");
    };

    const closeDrawer = () => {
        drawer.classList.add("is-hidden");
        backdrop.classList.add("is-hidden");
        document.body.classList.remove("is-drawer-open");
        toggleBtn.setAttribute("aria-expanded", "false");
    };

    toggleBtn.addEventListener("click", openDrawer);
    if (closeBtn) closeBtn.addEventListener("click", closeDrawer);
    backdrop.addEventListener("click", closeDrawer);

    window.addEventListener("resize", () => {
        if (window.innerWidth >= 960 && !drawer.classList.contains("is-hidden")) {
            closeDrawer();
        }
    });

    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && !drawer.classList.contains("is-hidden")) {
            closeDrawer();
        }
    });
}

function initPasswordToggles() {
    resetPasswordToggles(document);

    // Modo seguro "Mantener presionado para ver" (anti shoulder-surfing):
    // la contraseña solo es visible mientras se mantiene presionado el botón del ojo.
    let activeReveal = null;

    const hideActiveReveal = () => {
        if (!activeReveal) return;
        const { button, input } = activeReveal;
        activeReveal = null;
        applyPasswordVisibility(button, input, false);
    };

    const startRevealForButton = (button) => {
        const targetId = button.getAttribute("data-toggle-password");
        const input = targetId ? document.getElementById(targetId) : null;
        if (!input) return;
        if (activeReveal && activeReveal.button !== button) {
            hideActiveReveal();
        }
        activeReveal = { button, input };
        applyPasswordVisibility(button, input, true);
    };

    document.addEventListener("pointerdown", (event) => {
        if (event.pointerType === "mouse" && event.button !== 0) return;
        const button =
            event.target instanceof Element
                ? event.target.closest("[data-toggle-password]")
                : null;
        if (!button) return;

        event.preventDefault();
        startRevealForButton(button);
    });

    document.addEventListener("pointerout", (event) => {
        if (!activeReveal) return;
        const { button } = activeReveal;
        if (
            event.target instanceof Element &&
            button.contains(event.target) &&
            (!event.relatedTarget || !button.contains(event.relatedTarget))
        ) {
            hideActiveReveal();
        }
    });

    document.addEventListener("keydown", (event) => {
        if (event.key !== " " && event.key !== "Enter") return;
        const button =
            event.target instanceof Element
                ? event.target.closest("[data-toggle-password]")
                : null;
        if (!button) return;

        event.preventDefault();
        if (!event.repeat) {
            startRevealForButton(button);
        }
    });

    document.addEventListener("keyup", (event) => {
        if (event.key === " " || event.key === "Enter" || event.key === "Escape") {
            hideActiveReveal();
        }
    });

    document.addEventListener("contextmenu", (event) => {
        const button =
            event.target instanceof Element
                ? event.target.closest("[data-toggle-password]")
                : null;
        if (button) {
            event.preventDefault();
        }
    });

    document.addEventListener("focusout", (event) => {
        if (activeReveal && event.target === activeReveal.button) {
            hideActiveReveal();
        }
    });

    window.addEventListener("pointerup", hideActiveReveal);
    window.addEventListener("pointercancel", hideActiveReveal);
    window.addEventListener("blur", hideActiveReveal);
    document.addEventListener("visibilitychange", () => {
        if (document.visibilityState !== "visible") {
            hideActiveReveal();
        }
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

function initSingleSubmitForms() {
    const forms = document.querySelectorAll("form[data-single-submit]");
    if (!forms.length) return;

    forms.forEach((form) => {
        const submitBtn = form.querySelector("button[type='submit']");
        if (submitBtn && !submitBtn.dataset.originalLabel) {
            submitBtn.dataset.originalLabel = submitBtn.textContent.trim();
        }

        form.addEventListener("submit", (event) => {
            if (form.dataset.submitting === "1") {
                event.preventDefault();
                return;
            }
            form.dataset.submitting = "1";
            const busyLabel = form.getAttribute("data-single-submit") || "";
            if (submitBtn) {
                if (busyLabel) {
                    submitBtn.textContent = busyLabel;
                }
                window.setTimeout(() => {
                    submitBtn.disabled = true;
                }, 0);
            }
        });
    });

    window.addEventListener("pageshow", () => {
        forms.forEach((form) => {
            delete form.dataset.submitting;
            const submitBtn = form.querySelector("button[type='submit']");
            if (submitBtn) {
                submitBtn.disabled = false;
                if (submitBtn.dataset.originalLabel) {
                    submitBtn.textContent = submitBtn.dataset.originalLabel;
                }
            }
        });
    });
}

function initGlobalUiOnce() {
    // Guarda idempotente: evita listeners duplicados cuando ui.js se carga por <script> y por import ES6
    if (document.documentElement.dataset.sensiceUiReady === "1") {
        return;
    }
    document.documentElement.dataset.sensiceUiReady = "1";

    initMobileDrawer();
    initPasswordToggles();
    initSingleSubmitForms();
    initColdStartSafeLogout();
    initActiveTabKeepAlive();
}

if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initGlobalUiOnce, { once: true });
} else {
    initGlobalUiOnce();
}
