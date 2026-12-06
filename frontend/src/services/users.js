import { http } from "./api";

export async function searchUsers(query) {
    const response = await http.get("/users/search/", {
        params: { username: query },
    });

    return response.data;
}