// One place for backend URLs. Override in frontend/.env (see .env.example).
export const API_BASE =
    import.meta.env.VITE_API_URL || "http://127.0.0.1:8000/api";

export const WS_BASE =
    import.meta.env.VITE_WS_URL || "ws://localhost:8000";