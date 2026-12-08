/**
 * Módulo frontend de Gestión de Cuentas de Operadores (HU01 / CU01).
 * Construye toda la tabla mediante createEl/textContent (cero innerHTML — OWASP A03).
 */

import { apiClient, ApiError } from "../core/apiClient.js";
import { clearElement, createEl } from "../core/dom.js";
import { ModalController, showToast } from "../core/ui.js";

class OperatorsPageController {
    constructor() {
        this.section = document.getElementById("operatorsSection");
        this.currentUserId = this.section?.dataset.currentUserId || "";
        this.tbody = document.getElementById("operatorsTableBody");
        this.countBadge = document.getElementById("operatorsCountBadge");

        this.createForm = document.getElementById("formCreateOperator");
        this.createError = document.getElementById("createOperatorError");
        this.createBtn = document.getElementById("btnCreateOperator");

        this.editModal = new ModalController("editOperatorModal");
        this.editForm = document.getElementById("formEditOperator");
        this.editError = document.getElementById("editOperatorError");
        this.saveBtn = document.getElementById("btnSaveOperator");

        this.operators = [];
        this.filterMode = "active"; // "active" | "all"
        this.btnFilterActive = document.getElementById("btnFilterActive");
        this.btnFilterAll = document.getElementById("btnFilterAll");

        this.bindEvents();
        this.loadOperators();
    }

    bindEvents() {
        this.createForm?.addEventListener("submit", (event) => this.handleCreate(event));
        this.editForm?.addEventListener("submit", (event) => this.handleUpdate(event));
        this.btnFilterActive?.addEventListener("click", () => this.setFilterMode("active"));
        this.btnFilterAll?.addEventListener("click", () => this.setFilterMode("all"));
    }

    setFilterMode(mode) {
        this.filterMode = mode;
        const onlyActive = mode === "active";
        if (this.btnFilterActive) {
            this.btnFilterActive.className = onlyActive
                ? "btn btn--primary btn--sm"
                : "btn btn--secondary btn--sm";
            this.btnFilterActive.setAttribute("aria-pressed", String(onlyActive));
        }
        if (this.btnFilterAll) {
            this.btnFilterAll.className = !onlyActive
                ? "btn btn--primary btn--sm"
                : "btn btn--secondary btn--sm";
            this.btnFilterAll.setAttribute("aria-pressed", String(!onlyActive));
        }
        this.renderTable();
    }

    showError(box, message) {
        if (!box) return;
        box.textContent = message;
        box.classList.remove("is-hidden");
    }

    hideError(box) {
        if (!box) return;
        box.textContent = "";
        box.classList.add("is-hidden");
    }

    async loadOperators() {
        try {
            const data = await apiClient.get("operadores/");
            this.operators = data.operadores || [];
            this.renderTable();
        } catch (err) {
            clearElement(this.tbody);
            const row = createEl(
                "tr",
                {},
                createEl("td", {
                    className: "table-empty",
                    attrs: { colspan: "5" },
                    text: err instanceof ApiError ? err.message : "No se pudieron cargar las cuentas.",
                })
            );
            this.tbody.appendChild(row);
        }
    }

    renderTable() {
        clearElement(this.tbody);
        const total = this.operators.length;
        const activeCount = this.operators.filter((op) => op.activo).length;
        if (this.countBadge) {
            this.countBadge.textContent = `${activeCount} activos de ${total}`;
        }

        const visibleOperators =
            this.filterMode === "active"
                ? this.operators.filter((op) => op.activo)
                : this.operators;

        if (visibleOperators.length === 0) {
            const emptyRow = createEl(
                "tr",
                {},
                createEl("td", {
                    className: "table-empty",
                    attrs: { colspan: "5" },
                    text:
                        this.filterMode === "active"
                            ? "No hay cuentas activas en este momento."
                            : "No hay cuentas registradas.",
                })
            );
            this.tbody.appendChild(emptyRow);
            return;
        }

        for (const op of visibleOperators) {
            const isSelf = op.id === this.currentUserId;

            const rolBadge = createEl("span", {
                className: op.rol === "ADMIN" ? "badge badge--ice" : "badge badge--secondary",
                text: op.rol,
            });

            const statusBadge = createEl("span", {
                className: op.activo ? "badge badge--ok" : "badge badge--critical",
                text: op.activo ? "Activo" : "Inactivo",
            });

            const editButton = createEl("button", {
                className: "btn btn--secondary btn--sm",
                text: "Editar",
                attrs: { type: "button" },
            });
            editButton.addEventListener("click", () => this.openEditModal(op));

            const actionsGroup = createEl("div", { className: "btn-group" }, editButton);

            if (!isSelf) {
                const toggleBtn = createEl("button", {
                    className: op.activo ? "btn btn--danger btn--sm" : "btn btn--ok btn--sm",
                    text: op.activo ? "Desactivar" : "Activar",
                    attrs: { type: "button" },
                });
                toggleBtn.addEventListener("click", () => this.handleToggleStatus(op, toggleBtn));
                actionsGroup.appendChild(toggleBtn);
            }

            const tr = createEl(
                "tr",
                {},
                createEl("td", { attrs: { "data-label": "Nombre" } }, createEl("strong", { text: op.nombre })),
                createEl("td", { attrs: { "data-label": "Correo (Alertas)" }, text: op.email }),
                createEl("td", { className: "cell-center", attrs: { "data-label": "Rol" } }, rolBadge),
                createEl("td", { className: "cell-center", attrs: { "data-label": "Estado" } }, statusBadge),
                createEl("td", { className: "cell-right", attrs: { "data-label": "Acciones" } }, actionsGroup)
            );

            this.tbody.appendChild(tr);
        }
    }

    async handleCreate(event) {
        event.preventDefault();
        this.hideError(this.createError);

        const nombre = document.getElementById("opNombre").value.trim();
        const email = document.getElementById("opEmail").value.trim();
        const password = document.getElementById("opPassword").value;

        if (!nombre || !email || !password) {
            this.showError(this.createError, "Completa todos los campos obligatorios.");
            return;
        }

        this.createBtn.disabled = true;
        try {
            await apiClient.post("operadores/", { nombre, email, password });
            this.createForm.reset();
            showToast("Operador creado correctamente.", "success");
            await this.loadOperators();
        } catch (err) {
            this.showError(
                this.createError,
                err instanceof ApiError ? err.message : "Error al crear operador."
            );
        } finally {
            this.createBtn.disabled = false;
        }
    }

    openEditModal(op) {
        this.hideError(this.editError);
        document.getElementById("editOpId").value = op.id;
        document.getElementById("editOpNombre").value = op.nombre;
        document.getElementById("editOpEmail").value = op.email;
        document.getElementById("editOpPassword").value = "";
        this.editModal.open();
    }

    async handleUpdate(event) {
        event.preventDefault();
        this.hideError(this.editError);

        const id = document.getElementById("editOpId").value;
        const nombre = document.getElementById("editOpNombre").value.trim();
        const email = document.getElementById("editOpEmail").value.trim();
        const newPassword = document.getElementById("editOpPassword").value;

        const payload = { nombre, email };
        if (newPassword) {
            payload.new_password = newPassword;
        }

        this.saveBtn.disabled = true;
        try {
            await apiClient.patch(`operadores/${encodeURIComponent(id)}/`, payload);
            this.editModal.close();
            showToast("Datos de cuenta actualizados.", "success");
            await this.loadOperators();
        } catch (err) {
            this.showError(
                this.editError,
                err instanceof ApiError ? err.message : "Error al actualizar cuenta."
            );
        } finally {
            this.saveBtn.disabled = false;
        }
    }

    async handleToggleStatus(op, button) {
        const actionLabel = op.activo ? "desactivar" : "reactivar";
        if (!window.confirm(`¿Confirmas ${actionLabel} la cuenta de ${op.nombre}?`)) {
            return;
        }

        button.disabled = true;
        try {
            const res = await apiClient.post(`operadores/${encodeURIComponent(op.id)}/toggle-status/`, {});
            const updated = res.operador;
            showToast(
                updated.activo
                    ? `Cuenta de ${updated.nombre} activada.`
                    : `Cuenta de ${updated.nombre} desactivada (sesiones cerradas).`,
                "info"
            );
            await this.loadOperators();
        } catch (err) {
            showToast(err instanceof ApiError ? err.message : "Error al cambiar estado.", "error");
            button.disabled = false;
        }
    }
}

document.addEventListener("DOMContentLoaded", () => {
    if (document.getElementById("operatorsSection")) {
        new OperatorsPageController();
    }
});
