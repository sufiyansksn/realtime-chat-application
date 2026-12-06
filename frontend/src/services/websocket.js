import { WS_BASE } from "./config";
import { getFreshAccessToken } from "./api";

// Both functions are async now: the access token is renewed first if it is
// about to expire. Before, a reconnect after 30 minutes used the dead token
// and failed forever.

export async function createWebSocket(roomId) {
    const token = await getFreshAccessToken();

    return new WebSocket(
        `${WS_BASE}/ws/chat/${roomId}/?token=${encodeURIComponent(token)}`
    );
}

export async function createPresenceWebSocket() {
    const token = await getFreshAccessToken();

    return new WebSocket(
        `${WS_BASE}/ws/presence/?token=${encodeURIComponent(token)}`
    );
}