/**
 * Módulo frontend de Inventario de Medicamentos y Vacunas.
 * - Orden por defecto LIFO (último producto registrado aparece primero consecutivamente).
 * - Filtros y ordenamiento interactivos en los encabezados de las 5 columnas con indicador de color activo.
 * - Renderiza 100% con createEl/textContent (0% innerHTML — OWASP A03).
 */

import { apiClient, ApiError } from "../core/apiClient.js";
import { clearElement, createEl, formatCLP, hideAlertBox, showAlertBox } from "../core/dom.js";
import { showToast } from "../core/ui.js";

function formatIsoDateCL(isoDate) {
    if (!isoDate || !isoDate.includes("-")) return "--";
    const [y, m, d] = isoDate.split("-");
    return `${d}-${m}-${y}`;
}

const SORT_TO_COLUMN = {
    nombre_asc: "nombre",
    nombre_desc: "nombre",
    rango_asc: "rango",
    rango_desc: "rango",
    stock_desc: "stock",
    stock_asc: "stock",
    precio_desc: "precio",
    precio_asc: "precio",
    total_desc: "precio",
    total_asc: "precio",
    venc_asc: "vencimiento",
    venc_desc: "vencimiento",
};

const COLUMN_FILTER_CONFIG = {
    nombre: {
        title: "Medicamento / Vacuna",
        sorts: [
            { value: "recent", label: "Más recientes primero" },
            { value: "nombre_asc", label: "Nombre: A → Z" },
            { value: "nombre_desc", label: "Nombre: Z → A" },
        ],
        filters: [
            { value: "all", label: "Todos los productos" },
            { value: "az_am", label: "Inicial A – M" },
            { value: "az_nz", label: "Inicial N – Z" },
            { value: "con_lote", label: "Con lote registrado" },
            { value: "sin_lote", label: "Sin lote" },
        ],
    },
    rango: {
        title: "Rango Térmico",
        sorts: [
            { value: "recent", label: "Más recientes primero" },
            { value: "rango_asc", label: "Temp. mín: Menor a Mayor" },
            { value: "rango_desc", label: "Temp. máx: Mayor a Menor" },
        ],
        filters: [
            { value: "all", label: "Todos los rangos" },
            { value: "estandar_2_8", label: "Estándar (2.0 °C a 8.0 °C)" },
            { value: "compatible", label: "Compatible con refrigerador" },
            { value: "estricto", label: "Rango más estricto que equipo" },
        ],
    },
    stock: {
        title: "Stock",
        sorts: [
            { value: "recent", label: "Más recientes primero" },
            { value: "stock_desc", label: "Stock: Mayor a Menor" },
            { value: "stock_asc", label: "Stock: Menor a Mayor" },
        ],
        filters: [
            { value: "all", label: "Todo el stock" },
            { value: "normal", label: "Stock normal (> 5 unid.)" },
            { value: "bajo", label: "Stock bajo (≤ 5 unid.)" },
            { value: "agotado", label: "Sin stock (0 unid.)" },
        ],
    },
    precio: {
        title: "Precio Unit. / Total",
        sorts: [
            { value: "recent", label: "Más recientes primero" },
            { value: "precio_desc", label: "Precio unit.: Mayor a Menor" },
            { value: "precio_asc", label: "Precio unit.: Menor a Mayor" },
            { value: "total_desc", label: "Valor total: Mayor a Menor" },
            { value: "total_asc", label: "Valor total: Menor a Mayor" },
        ],
        filters: [
            { value: "all", label: "Todos los precios" },
            { value: "hasta_10k", label: "Hasta $10.000" },
            { value: "entre_10k_25k", label: "$10.001 a $25.000" },
            { value: "mas_25k", label: "Más de $25.000" },
        ],
    },
    vencimiento: {
        title: "Vencimiento",
        sorts: [
            { value: "recent", label: "Más recientes primero" },
            { value: "venc_asc", label: "Próximos a vencer primero" },
            { value: "venc_desc", label: "Vencimiento más lejano" },
        ],
        filters: [
            { value: "all", label: "Todos los estados" },
            { value: "vigente", label: "Vigentes (> 30 días)" },
            { value: "por_vencer", label: "Por vencer (≤ 30 días)" },
            { value: "vencido", label: "Vencidos" },
        ],
    },
};

class InventoryPageController {
    constructor() {
        if (!document.getElementById("inventoryListSection")) return;

        this.items = [];
        this.includeInactive = false;
        this.searchQuery = "";
        this.sortKey = "recent";
        this.colFilters = {
            nombre: "all",
            rango: "all",
            stock: "all",
            precio: "all",
            vencimiento: "all",
        };
        this.openPopoverCol = null;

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
        this.btnClearFilters = document.getElementById("btnInvClearFilters");
        this.btnFilterActive = document.getElementById("btnInvFilterActive");
        this.btnFilterAll = document.getElementById("btnInvFilterAll");
        this.tbody = document.getElementById("inventoryTableBody");

        this.colButtons = new Map();
        this.colPopovers = new Map();
        document.querySelectorAll("[data-inv-col-btn]").forEach((btn) => {
            const col = btn.getAttribute("data-inv-col-btn");
            if (col) this.colButtons.set(col, btn);
        });
        document.querySelectorAll("[data-inv-popover]").forEach((pop) => {
            const col = pop.getAttribute("data-inv-popover");
            if (col) this.colPopovers.set(col, pop);
        });

        this.bindEvents();
        this.refreshAllColumnFilterUIs();
        this.loadInventory();
    }

    bindEvents() {
        this.form?.addEventListener("submit", (event) => this.handleSubmit(event));
        this.cancelEditBtn?.addEventListener("click", () => this.resetForm());

        this.searchInput?.addEventListener("input", () => {
            this.searchQuery = (this.searchInput.value || "").trim().toLowerCase();
            this.renderTable();
        });

        this.btnClearFilters?.addEventListener("click", () => this.clearAllColumnFilters());
        this.btnFilterActive?.addEventListener("click", () => this.setIncludeInactive(false));
        this.btnFilterAll?.addEventListener("click", () => this.setIncludeInactive(true));

        for (const [col, btn] of this.colButtons.entries()) {
            btn.addEventListener("click", (event) => {
                event.stopPropagation();
                if (this.openPopoverCol === col) {
                    this.closeAllPopovers();
                } else {
                    this.openColumnPopover(col);
                }
            });
        }

        document.addEventListener("click", (event) => {
            if (!this.openPopoverCol) return;
            const target = event.target instanceof Element ? event.target : null;
            if (target && (target.closest("[data-inv-popover]") || target.closest("[data-inv-col-btn]"))) {
                return;
            }
            this.closeAllPopovers();
        });

        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && this.openPopoverCol) {
                this.closeAllPopovers();
            }
        });
    }

    isColumnActive(col) {
        return this.colFilters[col] !== "all" || SORT_TO_COLUMN[this.sortKey] === col;
    }

    hasAnyColumnFilterOrSort() {
        return (
            this.sortKey !== "recent" ||
            Object.values(this.colFilters).some((val) => val !== "all")
        );
    }

    openColumnPopover(col) {
        this.closeAllPopovers();
        const popover = this.colPopovers.get(col);
        const btn = this.colButtons.get(col);
        if (!popover || !btn) return;

        this.renderPopoverContent(col, popover);
        popover.classList.remove("is-hidden");
        btn.classList.add("th-filter-btn--open");
        btn.setAttribute("aria-expanded", "true");
        this.openPopoverCol = col;
    }

    closeAllPopovers() {
        for (const [col, pop] of this.colPopovers.entries()) {
            pop.classList.add("is-hidden");
            const btn = this.colButtons.get(col);
            if (btn) {
                btn.classList.remove("th-filter-btn--open");
                btn.setAttribute("aria-expanded", "false");
            }
        }
        this.openPopoverCol = null;
    }

    renderPopoverContent(col, popover) {
        clearElement(popover);
        const cfg = COLUMN_FILTER_CONFIG[col];
        if (!cfg) return;

        const sortGroup = createEl(
            "div",
            { className: "th-popover-section" },
            createEl("span", { className: "th-popover-heading", text: "Ordenar" })
        );

        for (const opt of cfg.sorts) {
            const isSelected =
                opt.value === "recent"
                    ? SORT_TO_COLUMN[this.sortKey] !== col
                    : this.sortKey === opt.value;
            const optBtn = createEl(
                "button",
                {
                    className: isSelected
                        ? "th-popover-option th-popover-option--selected"
                        : "th-popover-option",
                    attrs: { type: "button" },
                },
                createEl("span", { text: opt.label }),
                createEl("span", { className: "th-popover-check", text: isSelected ? "✓" : "" })
            );
            optBtn.addEventListener("click", () => {
                this.sortKey = opt.value;
                this.refreshAllColumnFilterUIs();
                this.renderTable();
                this.closeAllPopovers();
            });
            sortGroup.appendChild(optBtn);
        }

        const filterGroup = createEl(
            "div",
            { className: "th-popover-section" },
            createEl("span", { className: "th-popover-heading", text: "Filtrar" })
        );

        for (const opt of cfg.filters) {
            const isSelected = this.colFilters[col] === opt.value;
            const optBtn = createEl(
                "button",
                {
                    className: isSelected
                        ? "th-popover-option th-popover-option--selected"
                        : "th-popover-option",
                    attrs: { type: "button" },
                },
                createEl("span", { text: opt.label }),
                createEl("span", { className: "th-popover-check", text: isSelected ? "✓" : "" })
            );
            optBtn.addEventListener("click", () => {
                this.colFilters[col] = opt.value;
                this.refreshAllColumnFilterUIs();
                this.renderTable();
                this.closeAllPopovers();
            });
            filterGroup.appendChild(optBtn);
        }

        popover.appendChild(sortGroup);
        popover.appendChild(filterGroup);

        if (this.isColumnActive(col)) {
            const resetColBtn = createEl("button", {
                className: "btn btn--ghost btn--sm btn--full th-popover-reset",
                text: "Quitar filtro de esta columna",
                attrs: { type: "button" },
            });
            resetColBtn.addEventListener("click", () => {
                this.colFilters[col] = "all";
                if (SORT_TO_COLUMN[this.sortKey] === col) {
                    this.sortKey = "recent";
                }
                this.refreshAllColumnFilterUIs();
                this.renderTable();
                this.closeAllPopovers();
            });
            popover.appendChild(resetColBtn);
        }
    }

    refreshAllColumnFilterUIs() {
        for (const [col, btn] of this.colButtons.entries()) {
            const active = this.isColumnActive(col);
            btn.classList.toggle("th-filter-btn--active", active);
        }
        if (this.btnClearFilters) {
            this.btnClearFilters.classList.toggle("is-hidden", !this.hasAnyColumnFilterOrSort());
        }
    }

    clearAllColumnFilters() {
        this.sortKey = "recent";
        for (const key of Object.keys(this.colFilters)) {
            this.colFilters[key] = "all";
        }
        this.closeAllPopovers();
        this.refreshAllColumnFilterUIs();
        this.renderTable();
    }

    matchesColumnFilters(item) {
        const nameNorm = (item.nombre || "").trim();
        const firstChar = nameNorm
            .normalize("NFD")
            .replace(/[\u0300-\u036f]/g, "")
            .charAt(0)
            .toUpperCase();
        const hasLote = Boolean((item.lote || "").trim());

        switch (this.colFilters.nombre) {
            case "az_am":
                if (!firstChar || firstChar < "A" || firstChar > "M") return false;
                break;
            case "az_nz":
                if (!firstChar || firstChar < "N" || firstChar > "Z") return false;
                break;
            case "con_lote":
                if (!hasLote) return false;
                break;
            case "sin_lote":
                if (hasLote) return false;
                break;
            default:
                break;
        }

        switch (this.colFilters.rango) {
            case "estandar_2_8":
                if (Math.abs(item.temp_min - 2.0) > 0.01 || Math.abs(item.temp_max - 8.0) > 0.01) {
                    return false;
                }
                break;
            case "compatible":
                if (!item.compatible_equipo) return false;
                break;
            case "estricto":
                if (item.compatible_equipo) return false;
                break;
            default:
                break;
        }

        switch (this.colFilters.stock) {
            case "normal":
                if (item.stock <= 5) return false;
                break;
            case "bajo":
                if (item.stock <= 0 || item.stock > 5) return false;
                break;
            case "agotado":
                if (item.stock !== 0) return false;
                break;
            default:
                break;
        }

        switch (this.colFilters.precio) {
            case "hasta_10k":
                if (item.precio_unitario > 10000) return false;
                break;
            case "entre_10k_25k":
                if (item.precio_unitario <= 10000 || item.precio_unitario > 25000) return false;
                break;
            case "mas_25k":
                if (item.precio_unitario <= 25000) return false;
                break;
            default:
                break;
        }

        switch (this.colFilters.vencimiento) {
            case "vigente":
                if (item.estado_vencimiento !== "VIGENTE") return false;
                break;
            case "por_vencer":
                if (item.estado_vencimiento !== "POR_VENCER") return false;
                break;
            case "vencido":
                if (item.estado_vencimiento !== "VENCIDO") return false;
                break;
            default:
                break;
        }

        return true;
    }

    applySorting(list) {
        if (this.sortKey === "recent") {
            // Mantiene el orden LIFO entregado por el backend (último agregado aparece primero)
            return list;
        }

        const collator = new Intl.Collator("es-CL", { sensitivity: "base", numeric: true });
        const copy = [...list];
        copy.sort((a, b) => {
            switch (this.sortKey) {
                case "nombre_asc":
                    return collator.compare(a.nombre || "", b.nombre || "");
                case "nombre_desc":
                    return collator.compare(b.nombre || "", a.nombre || "");
                case "rango_asc":
                    return a.temp_min - b.temp_min || a.temp_max - b.temp_max;
                case "rango_desc":
                    return b.temp_max - a.temp_max || b.temp_min - a.temp_min;
                case "stock_desc":
                    return b.stock - a.stock;
                case "stock_asc":
                    return a.stock - b.stock;
                case "precio_desc":
                    return b.precio_unitario - a.precio_unitario;
                case "precio_asc":
                    return a.precio_unitario - b.precio_unitario;
                case "total_desc":
                    return b.valor_total - a.valor_total;
                case "total_asc":
                    return a.valor_total - b.valor_total;
                case "venc_asc":
                    return String(a.fecha_vencimiento).localeCompare(String(b.fecha_vencimiento));
                case "venc_desc":
                    return String(b.fecha_vencimiento).localeCompare(String(a.fecha_vencimiento));
                default:
                    return 0;
            }
        });
        return copy;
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
        showAlertBox(this.errorBox, message);
    }

    hideError() {
        hideAlertBox(this.errorBox);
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
        const filtered = this.applySorting(
            this.items.filter((item) => {
                if (this.searchQuery) {
                    const hay = `${item.nombre} ${item.lote || ""}`.toLowerCase();
                    if (!hay.includes(this.searchQuery)) return false;
                }
                return this.matchesColumnFilters(item);
            })
        );

        if (filtered.length === 0) {
            this.tbody.appendChild(
                createEl(
                    "tr",
                    {},
                    createEl("td", {
                        className: "table-empty",
                        attrs: { colspan: "6" },
                        text:
                            this.searchQuery || this.hasAnyColumnFilterOrSort()
                                ? "No se encontraron productos que coincidan con los filtros aplicados."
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
                { className: "inv-cell-stack inv-cell-stack--center" },
                createEl("span", { text: formatIsoDateCL(item.fecha_vencimiento) }),
                createEl("span", { className: expiryMeta.cls, text: expiryMeta.label })
            );

            const priceCell = createEl(
                "div",
                { className: "inv-cell-stack inv-cell-stack--end" },
                createEl("strong", { text: formatCLP(item.precio_unitario) }),
                createEl("span", { className: "form-hint", text: `Total: ${formatCLP(item.valor_total)}` })
            );

            const actionsGroup = createEl("div", { className: "btn-group inv-actions-group" });
            if (item.activo) {
                const editBtn = createEl("button", {
                    className: "btn btn--secondary btn--sm inv-action-btn",
                    text: "Editar",
                    attrs: { type: "button" },
                });
                editBtn.addEventListener("click", () => this.startEdit(item));

                const bajaBtn = createEl("button", {
                    className: "btn btn--danger btn--sm inv-action-btn",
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
                createEl(
                    "td",
                    { className: "td-primary-col", attrs: { "data-label": "Medicamento / Vacuna" } },
                    createEl("div", { className: "inv-cell-stack inv-cell-stack--start" }, ...nameCellChildren)
                ),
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
                createEl("td", { className: "td-actions-col", attrs: { "data-label": "Acciones" } }, actionsGroup)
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
        this.formTitle.textContent = "Inventario de Medicamentos y Vacunas";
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
                if (this.sortKey !== "recent") {
                    this.sortKey = "recent";
                    this.refreshAllColumnFilterUIs();
                }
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
