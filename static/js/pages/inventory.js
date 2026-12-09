/**
 * Módulo frontend del Mini-Inventario de Insumos Termosensibles (HU03 / RF05 / CU03).
 * Renderiza 100% con createEl/textContent (0% innerHTML — OWASP A03).
 */

import { apiClient, ApiError } from "../core/apiClient.js";
import { clearElement, createEl, formatCLP } from "../core/dom.js";
import { showToast } from "../core/ui.js";

function formatIsoDateCL(isoDate) {
    if (!isoDate || !isoDate.includes("-")) return "--";
    const [y, m, d] = isoDate.split("-");
    return `${d}-${m}-${y}`;
}

class InventoryPageController {
    constructor() {
        if (!document.getElementById("inventoryListSection")) return;

        this.items = [];
        this.includeInactive = false;
        this.searchQuery = "";

        this.formCard = document.getElementById("inventoryFormCard");
        this.formTitle = document.getElementById("invFormTitle");
        this.form = document.getElementById("formInsumo");
        this.editIdInput = document.getElementById("insumoEditId");
        this.errorBox = document.getElementById("invFormError");
        this.saveBtn = document.getElementById("btnSaveInsumo");
        this.cancelEditBtn = document.getElementById("btnCancelEditInsumo");
        this.equipRangeBadge = document.getElementById("invEquipRangeBadge");

        this.kpiActive = document.getElementById("kpiInvActive");
        this.kpiUnits = document.getElementById("kpiInvUnits");
        this.kpiValue = document.getElementById("kpiInvValue");
        this.kpiAlerts = document.getElementById("kpiInvAlerts");

        this.searchInput = document.getElementById("invSearchInput");
        this.btnFilterActive = document.getElementById("btnInvFilterActive");
        this.btnFilterAll = document.getElementById("btnInvFilterAll");
        this.tbody = document.getElementById("inventoryTableBody");

        this.bindEvents();
        this.loadInventory();
    }

    bindEvents() {
        this.form?.addEventListener("submit", (event) => this.handleSubmit(event));
        this.cancelEditBtn?.addEventListener("click", () => this.resetForm());

        this.searchInput?.addEventListener("input", () => {
            this.searchQuery = (this.searchInput.value || "").trim().toLowerCase();
            this.renderTable();
        });

        this.btnFilterActive?.addEventListener("click", () => this.setIncludeInactive(false));
        this.btnFilterAll?.addEventListener("click", () => this.setIncludeInactive(true));
    }

    setIncludeInactive(includeAll) {
        this.includeInactive = includeAll;
        if (this.btnFilterActive) {
            this.btnFilterActive.className = !includeAll
                ? "btn btn--primary btn--sm"
                : "btn btn--secondary btn--sm";
            this.btnFilterActive.setAttribute("aria-pressed", String(!includeAll));
        }
        if (this.btnFilterAll) {
            this.btnFilterAll.className = includeAll
                ? "btn btn--primary btn--sm"
                : "btn btn--secondary btn--sm";
            this.btnFilterAll.setAttribute("aria-pressed", String(includeAll));
        }
        this.loadInventory();
    }

    showError(message) {
        this.errorBox.textContent = message;
        this.errorBox.classList.remove("is-hidden");
    }

    hideError() {
        this.errorBox.textContent = "";
        this.errorBox.classList.add("is-hidden");
    }

    async loadInventory() {
        try {
            const query = this.includeInactive ? "?include_inactive=true" : "";
            const data = await apiClient.get(`insumos/${query}`);
            this.items = data.insumos || [];

            if (data.equipo && this.equipRangeBadge) {
                this.equipRangeBadge.textContent = `Refrigerador: ${data.equipo.temp_min.toFixed(1)} °C a ${data.equipo.temp_max.toFixed(1)} °C`;
            }

            if (data.resumen) {
                const r = data.resumen;
                this.kpiActive.textContent = String(r.total_activos);
                this.kpiUnits.textContent = `${r.unidades_totales} unid.`;
                this.kpiValue.textContent = formatCLP(r.valor_total_clp);
                this.kpiAlerts.textContent = String(r.alertas_vencimiento + r.alertas_stock_bajo);
            }

            this.renderTable();
        } catch (err) {
            clearElement(this.tbody);
            this.tbody.appendChild(
                createEl(
                    "tr",
                    {},
                    createEl("td", {
                        className: "table-empty",
                        attrs: { colspan: "6" },
                        text: err instanceof ApiError ? err.message : "No se pudo cargar el inventario.",
                    })
                )
            );
        }
    }

    renderTable() {
        clearElement(this.tbody);
        const filtered = this.items.filter((item) => {
            if (!this.searchQuery) return true;
            const hay = `${item.nombre} ${item.lote || ""}`.toLowerCase();
            return hay.includes(this.searchQuery);
        });

        if (filtered.length === 0) {
            this.tbody.appendChild(
                createEl(
                    "tr",
                    {},
                    createEl("td", {
                        className: "table-empty",
                        attrs: { colspan: "6" },
                        text: this.searchQuery
                            ? "No se encontraron productos que coincidan con tu búsqueda."
                            : "No hay insumos registrados en esta vista.",
                    })
                )
            );
            return;
        }

        for (const item of filtered) {
            const nameCellChildren = [createEl("strong", { text: item.nombre })];
            if (item.lote) {
                nameCellChildren.push(createEl("div", { className: "form-hint", text: `Lote: ${item.lote}` }));
            }
            if (!item.activo) {
                nameCellChildren.push(createEl("span", { className: "badge badge--critical", text: "Dado de baja" }));
            } else if (!item.compatible_equipo) {
                nameCellChildren.push(
                    createEl("span", {
                        className: "badge badge--warn",
                        text: "Rango más estricto que equipo",
                    })
                );
            }

            const stockBadge = createEl("span", {
                className: item.stock_bajo && item.activo ? "badge badge--warn" : "badge badge--secondary",
                text: `${item.stock} unid.`,
            });

            const expiryMeta = {
                VENCIDO: { cls: "badge badge--critical", label: "Vencido" },
                POR_VENCER: { cls: "badge badge--warn", label: `Vence en ${item.dias_para_vencer}d` },
                VIGENTE: { cls: "badge badge--ok", label: "Vigente" },
            }[item.estado_vencimiento] || { cls: "badge badge--secondary", label: item.estado_vencimiento };

            const expiryCell = createEl(
                "div",
                { className: "stack-sm" },
                createEl("span", { text: formatIsoDateCL(item.fecha_vencimiento) }),
                createEl("span", { className: expiryMeta.cls, text: expiryMeta.label })
            );

            const priceCell = createEl(
                "div",
                { className: "stack-sm" },
                createEl("strong", { text: formatCLP(item.precio_unitario) }),
                createEl("span", { className: "form-hint", text: `Total: ${formatCLP(item.valor_total)}` })
            );

            const actionsGroup = createEl("div", { className: "btn-group" });
            if (item.activo) {
                const editBtn = createEl("button", {
                    className: "btn btn--secondary btn--sm",
                    text: "Editar",
                    attrs: { type: "button" },
                });
                editBtn.addEventListener("click", () => this.startEdit(item));

                const bajaBtn = createEl("button", {
                    className: "btn btn--danger btn--sm",
                    text: "Dar de Baja",
                    attrs: { type: "button" },
                });
                bajaBtn.addEventListener("click", () => this.handleDarDeBaja(item, bajaBtn));

                actionsGroup.appendChild(editBtn);
                actionsGroup.appendChild(bajaBtn);
            } else {
                actionsGroup.appendChild(
                    createEl("span", { className: "form-hint", text: "Histórico (baja lógica)" })
                );
            }

            const tr = createEl(
                "tr",
                {},
                createEl("td", { attrs: { "data-label": "Medicamento / Vacuna" } }, createEl("div", { className: "stack-sm" }, ...nameCellChildren)),
                createEl(
                    "td",
                    { className: "cell-center", attrs: { "data-label": "Rango Térmico" } },
                    createEl("span", {
                        className: "badge badge--ice",
                        text: `${item.temp_min.toFixed(1)} °C a ${item.temp_max.toFixed(1)} °C`,
                    })
                ),
                createEl("td", { className: "cell-center", attrs: { "data-label": "Stock" } }, stockBadge),
                createEl("td", { className: "cell-right", attrs: { "data-label": "Precio / Total" } }, priceCell),
                createEl("td", { className: "cell-center", attrs: { "data-label": "Vencimiento" } }, expiryCell),
                createEl("td", { className: "cell-right", attrs: { "data-label": "Acciones" } }, actionsGroup)
            );
            this.tbody.appendChild(tr);
        }
    }

    startEdit(item) {
        this.hideError();
        this.editIdInput.value = item.id;
        document.getElementById("invNombre").value = item.nombre;
        document.getElementById("invLote").value = item.lote || "";
        document.getElementById("invTempMin").value = item.temp_min.toFixed(1);
        document.getElementById("invTempMax").value = item.temp_max.toFixed(1);
        document.getElementById("invStock").value = String(item.stock);
        document.getElementById("invPrecio").value = String(item.precio_unitario);
        document.getElementById("invVencimiento").value = item.fecha_vencimiento;

        this.formTitle.textContent = `Editando: ${item.nombre}`;
        this.saveBtn.textContent = "Guardar Cambios";
        this.cancelEditBtn.classList.remove("is-hidden");
        this.formCard?.scrollIntoView({ behavior: "smooth", block: "start" });
    }

    resetForm() {
        this.hideError();
        this.form.reset();
        this.editIdInput.value = "";
        document.getElementById("invTempMin").value = "2.0";
        document.getElementById("invTempMax").value = "8.0";
        this.formTitle.textContent = "Inventario de Medicamentos y Vacunas (HU03)";
        this.saveBtn.textContent = "Registrar Medicamento";
        this.cancelEditBtn.classList.add("is-hidden");
    }

    async handleSubmit(event) {
        event.preventDefault();
        this.hideError();

        const editId = this.editIdInput.value.trim();
        const nombre = document.getElementById("invNombre").value.trim();
        const lote = document.getElementById("invLote").value.trim();
        const tempMin = Number.parseFloat(document.getElementById("invTempMin").value);
        const tempMax = Number.parseFloat(document.getElementById("invTempMax").value);
        const stock = Number.parseInt(document.getElementById("invStock").value, 10);
        const precioUnitario = Number.parseInt(document.getElementById("invPrecio").value, 10);
        const fechaVencimiento = document.getElementById("invVencimiento").value;

        if (!nombre || !fechaVencimiento || !Number.isFinite(tempMin) || !Number.isFinite(tempMax) || Number.isNaN(stock) || Number.isNaN(precioUnitario)) {
            this.showError("Completa todos los campos obligatorios con valores válidos.");
            return;
        }
        if (tempMin >= tempMax) {
            this.showError("La temperatura mínima debe ser estrictamente menor que la máxima.");
            return;
        }
        if ((!editId && stock <= 0) || stock < 0 || precioUnitario < 0) {
            this.showError("El stock inicial debe ser mayor a 0 y no se permiten valores negativos.");
            return;
        }

        const payload = {
            nombre,
            lote,
            temp_min: tempMin,
            temp_max: tempMax,
            stock,
            precio_unitario: precioUnitario,
            fecha_vencimiento: fechaVencimiento,
        };

        this.saveBtn.disabled = true;
        try {
            if (editId) {
                await apiClient.put(`insumos/${encodeURIComponent(editId)}/`, payload);
                showToast("Medicamento actualizado correctamente.", "success");
            } else {
                await apiClient.post("insumos/", payload);
                showToast("Medicamento registrado en inventario.", "success");
            }
            this.resetForm();
            await this.loadInventory();
        } catch (err) {
            this.showError(
                err instanceof ApiError ? err.message : "No se pudo guardar el medicamento."
            );
        } finally {
            this.saveBtn.disabled = false;
        }
    }

    async handleDarDeBaja(item, button) {
        if (!window.confirm(`¿Confirmas dar de baja lógica "${item.nombre}" del inventario activo?`)) {
            return;
        }
        button.disabled = true;
        try {
            await apiClient.delete(`insumos/${encodeURIComponent(item.id)}/`);
            showToast(`"${item.nombre}" dado de baja lógica (respaldo histórico conservado).`, "info");
            if (this.editIdInput.value === item.id) {
                this.resetForm();
            }
            await this.loadInventory();
        } catch (err) {
            showToast(err instanceof ApiError ? err.message : "Error al dar de baja el insumo.", "error");
            button.disabled = false;
        }
    }
}

document.addEventListener("DOMContentLoaded", () => {
    new InventoryPageController();
});
