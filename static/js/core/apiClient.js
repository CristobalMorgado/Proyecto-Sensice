/**
 * Cliente HTTP reutilizable para todas las vistas de SensIce.
 * Adjunta automáticamente credenciales del mismo origen y cabecera X-CSRFToken.
 */

export class ApiError extends Error {
    constructor(message, status, payload = null) {
        super(message);
        this.name = "ApiError";
        this.status = status;
        this.payload = payload;
    }
}

export class ApiClient {
    constructor(baseUrl = "/api/v1") {
        this.baseUrl = baseUrl.replace(/\/+$/, "");
    }

    static getCsrfToken() {
        const cookiePrefix = "sensice_csrftoken=";
        const parts = document.cookie ? document.cookie.split(";") : [];
        for (const rawPart of parts) {
            const part = rawPart.trim();
            if (part.startsWith(cookiePrefix)) {
                return decodeURIComponent(part.slice(cookiePrefix.length));
            }
        }
        return "";
    }

    async request(endpoint, { method = "GET", body = null, signal = null } = {}) {
        const url = endpoint.startsWith("http")
            ? endpoint
            : `${this.baseUrl}/${endpoint.replace(/^\/+/, "")}`;

        const headers = {
            Accept: "application/json",
        };

        const upperMethod = method.toUpperCase();
        if (!["GET", "HEAD", "OPTIONS"].includes(upperMethod)) {
            headers["X-CSRFToken"] = ApiClient.getCsrfToken();
        }

        const fetchOptions = {
            method: upperMethod,
            credentials: "same-origin",
            headers,
            signal,
        };

        if (body !== null) {
            headers["Content-Type"] = "application/json";
            fetchOptions.body = JSON.stringify(body);
        }

        const response = await fetch(url, fetchOptions);
        const contentType = response.headers.get("content-type") || "";
        const payload = contentType.includes("application/json")
            ? await response.json()
            : await response.text();

        if (!response.ok) {
            const detail =
                typeof payload === "object" && payload && payload.detail
                    ? payload.detail
                    : "Error al comunicarse con el servidor.";
            throw new ApiError(detail, response.status, payload);
        }

        return payload;
    }

    get(endpoint, options = {}) {
        return this.request(endpoint, { ...options, method: "GET" });
    }

    post(endpoint, body, options = {}) {
        return this.request(endpoint, { ...options, method: "POST", body });
    }

    put(endpoint, body, options = {}) {
        return this.request(endpoint, { ...options, method: "PUT", body });
    }

    patch(endpoint, body, options = {}) {
        return this.request(endpoint, { ...options, method: "PATCH", body });
    }

    delete(endpoint, options = {}) {
        return this.request(endpoint, { ...options, method: "DELETE" });
    }
}

export const apiClient = new ApiClient();
