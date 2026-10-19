
export function createWebSocket(roomId) {
    const token = localStorage.getItem("access_token:");

    if (!token) {
        throw new Error("Access token not found.");
    }

    return new WebSocket(
        `ws://localhost:8000/ws/chat/${roomId}/?token=${encodeURIComponent(token)}`
    );
}

export function createPresenceWebSocket() {
    const token = localStorage.getItem("access_token:");

    if (!token) {
        throw new Error("Access token not found.");
    }

    return new WebSocket(
        `ws://localhost:8000/ws/presence/?token=${encodeURIComponent(token)}`
    );
}
