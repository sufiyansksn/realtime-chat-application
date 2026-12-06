import axios from "axios";
import { API_BASE } from "./config";

// Same key name you were already using, so existing logins keep working.
const ACCESS_KEY = "access_token:";
const REFRESH_KEY = "refresh_token:";

export const getAccessToken = () => localStorage.getItem(ACCESS_KEY);
export const getRefreshToken = () => localStorage.getItem(REFRESH_KEY);

export function saveTokens({ access, refresh }) {
    if (access) localStorage.setItem(ACCESS_KEY, access);
    if (refresh) localStorage.setItem(REFRESH_KEY, refresh);
}

export function clearTokens() {
    localStorage.removeItem(ACCESS_KEY);
    localStorage.removeItem(REFRESH_KEY);
    localStorage.removeItem("selected_chat");
}

// ---- refresh (shared: 5 parallel 401s trigger only ONE refresh call) ----
let refreshPromise = null;

export function refreshAccessToken() {
    const refresh = getRefreshToken();

    if (!refresh) {
        // Nothing to renew with (e.g. logged in before this update).
        clearTokens();
        window.dispatchEvent(new Event("auth:logout"));
        return Promise.reject(new Error("No refresh token"));
    }

    if (!refreshPromise) {
        refreshPromise = axios
            .post(`${API_BASE}/auth/token/refresh/`, { refresh })
            .then((response) => {
                saveTokens(response.data); // the refresh token rotates each time
                return response.data.access;
            })
            .catch((error) => {
                // Only a REJECTED token means the session is over. A network
                // error (server restarting, wifi drop) must not log you out.
                if (error.response && [400, 401].includes(error.response.status)) {
                    clearTokens();
                    window.dispatchEvent(new Event("auth:logout"));
                }
                throw error;
            })
            .finally(() => {
                refreshPromise = null;
            });
    }

    return refreshPromise;
}

function tokenExpiresSoon(token, marginSeconds = 30) {
    try {
        const payload = JSON.parse(atob(token.split(".")[1]));
        return payload.exp * 1000 - Date.now() < marginSeconds * 1000;
    } catch {
        return true;
    }
}

// Used by WebSockets, which cannot be retried like an HTTP request.
export async function getFreshAccessToken() {
    const token = getAccessToken();

    if (token && !tokenExpiresSoon(token)) {
        return token;
    }

    return refreshAccessToken();
}

// ---- axios instance used by every API call ----
export const http = axios.create({ baseURL: API_BASE });

http.interceptors.request.use((config) => {
    const token = getAccessToken();

    if (token) {
        config.headers.Authorization = `Bearer ${token}`;
    }

    return config;
});

http.interceptors.response.use(
    (response) => response,
    async (error) => {
        const original = error.config;

        if (error.response?.status === 401 && original && !original._retried) {
            original._retried = true;

            const sentWith = (original.headers?.Authorization || "").replace("Bearer ", "");
            const current = getAccessToken();

            // Another request already renewed the token while this one was in
            // flight: just retry with the new token. (Refreshing again with
            // the old, already-rotated refresh token would log the user out.)
            if (current && current !== sentWith) {
                original.headers.Authorization = `Bearer ${current}`;
                return http(original);
            }

            // Otherwise renew. With no refresh token (e.g. logged in before this
            // update) this logs the user out instead of leaving a broken screen.
            const access = await refreshAccessToken(); // throws -> caller sees the error
            original.headers.Authorization = `Bearer ${access}`;

            return http(original);
        }

        return Promise.reject(error);
    }
);

// ---- auth helpers ----
export async function loginRequest(email, password) {
    const response = await axios.post(`${API_BASE}/auth/login/`, {
        email,
        password,
    });

    saveTokens(response.data);
    return response.data;
}

export async function logoutRequest() {
    const refresh = getRefreshToken();

    // Clear local data first so the UI logs out instantly, then tell the
    // server to blacklist the refresh token.
    clearTokens();

    if (!refresh) return;

    try {
        await axios.post(`${API_BASE}/auth/logout/`, { refresh });
    } catch {
        // Offline or server down: you are still logged out locally.
    }
}

// Turn any axios error into one readable string.
export function errorMessage(error, fallback = "Something went wrong.") {
    const data = error?.response?.data;

    if (!error?.response) return "Cannot reach the server. Check your connection.";
    if (!data || typeof data === "string") return fallback;

    const first = Object.values(data).flat()[0];
    return typeof first === "string" ? first : fallback;
}