import { http } from "./api";

export const getChatRequests = async () => {
    const response = await http.get("/chat/requests/");
    return response.data;
};

export const acceptChatRequest = async (requestId) => {
    const response = await http.post(`/chat/request/${requestId}/accept/`);
    return response.data;
};

export const declineChatRequest = async (requestId) => {
    const response = await http.post(`/chat/request/${requestId}/decline/`);
    return response.data;
};

export const sendChatRequest = async (receiverId) => {
    const response = await http.post("/chat/request/", {
        receiver: receiverId,
    });

    return response.data;
};