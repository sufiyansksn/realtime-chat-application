// Small pure helpers for the message list (kept separate so they are easy to test).

export const formatTime = (isoString) =>
    new Date(isoString).toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
    });


// One row from the server -> one row for the screen.
export const toUiMessage = (message, currentUserId) => ({
    id: message.id,
    type: message.sender === currentUserId ? "sent" : "received",
    content: message.content,
    time: formatTime(message.created_at),
    delivered: message.delivered ?? false,
    read: message.read ?? false,
});


// Combine what is on screen with a fresh copy from the server, for example
// after the connection came back.
//
//  - the server's copy wins for every message it has (it is what was saved,
//    including the latest delivered/read state);
//  - a message that arrived live a moment AFTER the server took its snapshot
//    is kept, so it can never disappear;
//  - nothing appears twice, and the order is oldest first.
export function mergeMessages(onScreen, fromServer) {
    const byId = new Map();

    onScreen.forEach((message) => byId.set(message.id, message));
    fromServer.forEach((message) => byId.set(message.id, message));

    return [...byId.values()].sort((a, b) => a.id - b.id);
}