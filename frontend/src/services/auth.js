import { http } from "./api";

export async function getCurrentUser() {
    const response = await http.get("/auth/me/");
    return response.data;
}

export async function getChatRooms() {
    const response = await http.get("/chat/rooms/");
    return response.data;
}

// peek: load the history WITHOUT marking it read. The chat screen marks
// messages read itself, over the WebSocket, only while they are on screen.
export async function getMessages(roomId, { peek = false } = {}) {
    const response = await http.get(`/chat/rooms/${roomId}/messages/`, {
        params: peek ? { peek: 1 } : {},
    });
    return response.data;
}