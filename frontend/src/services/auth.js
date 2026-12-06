import { http } from "./api";

export async function getCurrentUser() {
    const response = await http.get("/auth/me/");
    return response.data;
}

export async function getChatRooms() {
    const response = await http.get("/chat/rooms/");
    return response.data;
}

export async function getMessages(roomId) {
    const response = await http.get(`/chat/rooms/${roomId}/messages/`);
    return response.data;
}