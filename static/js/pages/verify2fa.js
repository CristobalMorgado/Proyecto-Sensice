/**
 * Controlador de la pantalla de Verificación en Dos Pasos (2FA).
 * - Sanitiza el input para aceptar únicamente 6 dígitos numéricos (incluyendo pegado).
 * - Ejecuta el reloj regresivo visual de 60 segundos sincronizado con el servidor.
 */

class VerifyTwoFactorController {
    constructor() {
        this.section = document.getElementById("verify2faSection");
        if (!this.section) return;

        this.remaining = Number.parseInt(this.section.dataset.remainingSeconds || "0", 10);
        if (!Number.isFinite(this.remaining) || this.remaining < 0) {
            this.remaining = 0;
        }

        this.badge = document.getElementById("otpCountdownBadge");
        this.countdownText = document.getElementById("otpCountdownText");
        this.expiredNotice = document.getElementById("otpExpiredNotice");
        this.otpInput = document.getElementById("otpCodeInput");
        this.verifyBtn = document.getElementById("btnVerifyOtp");
        this.resendBtn = document.getElementById("btnResendOtp");
        this.timerId = null;

        this.bindInputSanitizer();
        this.renderTimer();

        if (this.remaining > 0) {
            this.otpInput?.focus();
            this.startCountdown();
        }
    }

    bindInputSanitizer() {
        if (!this.otpInput) return;
        this.otpInput.addEventListener("input", () => {
            const digitsOnly = this.otpInput.value.replace(/\D+/g, "").slice(0, 6);
            if (this.otpInput.value !== digitsOnly) {
                this.otpInput.value = digitsOnly;
            }
        });
    }

    formatSeconds(sec) {
        const mins = Math.floor(sec / 60);
        const rem = sec % 60;
        return `${String(mins).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
    }

    renderTimer() {
        if (this.countdownText) {
            this.countdownText.textContent = this.formatSeconds(this.remaining);
        }

        if (this.remaining <= 0) {
            if (this.badge) {
                this.badge.className = "badge badge--critical";
            }
            if (this.expiredNotice) {
                this.expiredNotice.classList.remove("is-hidden");
            }
            if (this.verifyBtn) {
                this.verifyBtn.disabled = true;
            }
            if (this.otpInput) {
                this.otpInput.disabled = true;
            }
            if (this.resendBtn) {
                this.resendBtn.className = "btn btn--primary btn--full";
            }
            return;
        }

        if (this.badge) {
            this.badge.className = this.remaining <= 15 ? "badge badge--warn" : "badge badge--ice";
        }
    }

    startCountdown() {
        this.timerId = window.setInterval(() => {
            this.remaining = Math.max(0, this.remaining - 1);
            this.renderTimer();
            if (this.remaining <= 0 && this.timerId) {
                window.clearInterval(this.timerId);
                this.timerId = null;
            }
        }, 1000);
    }
}

document.addEventListener("DOMContentLoaded", () => {
    new VerifyTwoFactorController();
});
