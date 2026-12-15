import "./ChatWindow.css";
import { useState, useEffect, useRef } from "react";
import { createWebSocket } from "../services/websocket";
import { getCurrentUser, getMessages } from "../services/auth";


// Must match CHAT_MAX_MESSAGE_LENGTH on the server (backend/chat/consumer.py).
const MAX_MESSAGE_LENGTH = 4000;

const formatTime = (isoString) =>
    new Date(isoString).toLocaleTimeString([], {
        hour: "2-digit",
        minute: "2-digit",
    });


function ChatWindow({ selectedChat, rooms, onMessageActivity }) {

    const selectedRoom = rooms.find((room) => String(room.id) === String(selectedChat));

    const roomId = selectedRoom?.id;

    const otherUser = selectedRoom?.other_user;

    const displayName = 
    `${otherUser?.first_name || ""} ${otherUser?.last_name || ""}`.trim()
    || otherUser?.username || "";

    const [messageText, setMessageText] = useState("");
    const [messages, setMessages] = useState([]);
    const [currentUser, setCurrentUser] = useState(null);

    const [connectionStatus, setConnectionStatus] = useState(null);

    const messagesEndRef = useRef(null);
    const socketRef = useRef(null);
    const reconnectTimerRef = useRef(null);

    // A delivery tick can arrive a few milliseconds before the message it is
    // about. Those ids wait here and are applied when the message shows up.
    const pendingDeliveredRef = useRef(new Set());

    // Always the latest callback, without re-running the socket effect.
    const onActivityRef = useRef(onMessageActivity);

    const [sendError, setSendError] = useState("");

    useEffect(() => {
        onActivityRef.current = onMessageActivity;
    }, [onMessageActivity]);


    useEffect(() => {
        getCurrentUser()
            .then((user) => {
                setCurrentUser(user);
            })
            .catch((error) => {
                console.error("getCurrentUser ERROR:", error);
            });
    }, []);


    // Loads the history. The server marks received messages as read during this
    // call, so the sidebar is refreshed afterwards.
    useEffect(() => {
        // Wait for the current user, otherwise every message would be labelled
        // "received" and the first (wrong) answer could overwrite the right one.
        if (!roomId || !currentUser) {
            return;
        }

        let cancelled = false;

        pendingDeliveredRef.current = new Set();

        getMessages(roomId)
            .then((data) => {
                if (cancelled) return;

                setMessages(data.map((message) => ({
                    id: message.id,
                    type: message.sender === currentUser.id ? "sent" : "received",
                    content: message.content,
                    time: formatTime(message.created_at),
                    delivered: message.delivered ?? false,
                    read: message.read ?? false,
                })));

                onActivityRef.current?.();
            })
            .catch((error) => {
                console.error("Failed to load message history:", error);
            });

        return () => {
            cancelled = true;
            setMessages([]); // never show the previous chat while the next one loads
        };

    }, [roomId, currentUser]);


    // Tells the server "I am looking at this chat", which marks messages read.
    const sendMarkRead = () => {
        const socket = socketRef.current;

        if (
            socket &&
            socket.readyState === WebSocket.OPEN &&
            document.visibilityState === "visible"
        ) {
            socket.send(JSON.stringify({ type: "mark_read" }));
        }
    };


    //websocket useEffect
    useEffect(() => {
        if (!currentUser || !roomId) {
            return;
        }

        let shouldReconnect = true;

        const connectSocket = async () => {
            setConnectionStatus("connecting");

            let socket;
            try {
                // Renews the access token first if it is about to expire. If the
                // session is over this triggers the logout and we stop here.
                socket = await createWebSocket(roomId);
            } catch (error) {
                console.error("Could not open chat socket:", error);
                setConnectionStatus("disconnected");

                // Network problem: try again. (A dead session logs out instead.)
                if (shouldReconnect && localStorage.getItem("access_token:")) {
                    reconnectTimerRef.current = setTimeout(connectSocket, 2000);
                }
                return;
            }

            // User switched chats or logged out while we were waiting.
            if (!shouldReconnect) {
                socket.close();
                return;
            }

            socketRef.current = socket;

            socket.onopen = () => {
                setConnectionStatus("connected");
                sendMarkRead();
            };

            socket.onmessage = (event) => {
                let data;
                try {
                    data = JSON.parse(event.data); // string -> object
                } catch {
                    return;
                }

                // Someone received our message: single tick becomes double tick.
                if (data.type === "delivery_update") {
                    pendingDeliveredRef.current.add(data.message_id);

                    setMessages((previousMessages) =>
                        previousMessages.map((message) =>
                            message.id === data.message_id
                                ? { ...message, delivered: true }
                                : message
                        )
                    );
                    return;
                }

                // The other person opened the chat: everything we sent is read.
                if (data.type === "read_update") {
                    if (data.reader_id !== currentUser.id) {
                        setMessages((previousMessages) =>
                            previousMessages.map((message) =>
                                message.type === "sent"
                                    ? { ...message, delivered: true, read: true }
                                    : message
                            )
                        );
                    }
                    return;
                }

                // The server refused our message (for example, too long).
                if (data.type === "error") {
                    setSendError(data.detail || "Message could not be sent.");
                    return;
                }

                if (data.type !== "chat_message"){
                    return;
                }

                onActivityRef.current?.();

                const isSent = data.sender === currentUser.id;

                const formattedMessage = {
                    id: data.id,
                    type: isSent ? "sent" : "received",
                    content: data.content,
                    time: formatTime(data.created_at),
                    delivered: pendingDeliveredRef.current.has(data.id),
                    read: false,
                };

                setMessages((previousMessages) =>
                    // The history request and the live socket can overlap.
                    previousMessages.some((message) => message.id === data.id)
                        ? previousMessages
                        : [...previousMessages, formattedMessage]
                );

                // Acknowledge delivery, and mark read if this chat is on screen.
                if (!isSent) {
                    socket.send(JSON.stringify({
                        type: "delivered",
                        message_id: data.id,
                    }));

                    sendMarkRead();
                }
            };

                
            socket.onclose = () => {
                setConnectionStatus("disconnected");

                if (shouldReconnect) {
                    reconnectTimerRef.current = setTimeout(() => {
                        connectSocket();
                    }, 2000);
                }
            };

            socket.onerror = (error) => {
                console.error("WebSocket Error:", error);
                setConnectionStatus("disconnected");
            };
        };

        connectSocket();

        // Coming back to this browser tab counts as reading new messages.
        const onVisible = () => {
            if (document.visibilityState === "visible") {
                sendMarkRead();
            }
        };

        document.addEventListener("visibilitychange", onVisible);

        return () => {
            // Preventing reconnecting after switching chats or unmounting.
            shouldReconnect = false;

            document.removeEventListener("visibilitychange", onVisible);

            // Canceling a pending reconnect timer.
            clearTimeout(reconnectTimerRef.current);

            // Closing the current connection. Handlers are removed first so this
            // intentional close can never schedule a reconnect.
            const socket = socketRef.current;
            if (socket) {
                socket.onclose = null;
                socket.onerror = null;
                socket.onmessage = null;
                socket.close();
            }

            socketRef.current = null;
        };
    }, [roomId, currentUser]);



    useEffect(() => {
        messagesEndRef.current?.scrollIntoView({
            behavior: "instant",
        });
    }, [messages]);


    // One tick = sent, two = delivered, two blue = read.
    const tickFor = (message) => {
        if (message.read) return { symbol: "✓✓", className: "read", title: "Read" };
        if (message.delivered) return { symbol: "✓✓", className: "delivered", title: "Delivered" };
        return { symbol: "✓", className: "", title: "Sent" };
    };


    const handleSend = () => {
        if (!messageText.trim()) {
            return;
        }

        if (messageText.trim().length > MAX_MESSAGE_LENGTH) {
            setSendError(`Message is too long (maximum ${MAX_MESSAGE_LENGTH} characters).`);
            return;
        }

        setSendError("");

        //Checking the websocket exists and disconencted.
        if (!socketRef.current || socketRef.current.readyState !== WebSocket.OPEN){
            setSendError("Not connected. Reconnecting, then try again.");
            return;
        }

        // //in this line iam sending Message through the websocket.
        // socketRef.current.send(messageText);

        const payload = {
            type : "chat_message",
            content : messageText.trim(),
        };

        socketRef.current.send(JSON.stringify(payload));

        //Clearing the input after sending.
        setMessageText("");
    };


    
    return (
        <div className="chat-window-content">
            {!selectedRoom ? (
                <div className="empty-chat-state">
                    <div className="empty-chat-icon">💬</div>
                    <h2>Welcome to ChatSphere</h2>
                    <p>
                        Select a conversation from the sidebar to start chatting.
                    </p>
                    {rooms.length === 0 && (
                        <p>Search for people and send a chat request to get started.</p>
                    )}
                </div>
            ) : (
                <>
                    {/* Header */}
                    <header className="chat-header">
                        <div className="chat-user">
                            <div className="chat-user-avatar">
                                {displayName.charAt(0).toUpperCase()}
                            </div>
                            <div>
                                <h3>{displayName}</h3>
                                <span>@{otherUser?.username}</span>
                            </div>
                        </div>

                        <div className="chat-actions">
                            <button>📞</button>
                            <button>🎥</button>
                            <button>⋮</button>
                        </div>
                    </header>

                    {/* Messages */}
                    <div className="message-list">
                        {messages.map((message) => {
                            const tick = tickFor(message);

                            return (
                                <div
                                    key={message.id}
                                    className={`message ${message.type}`}
                                >
                                    <p>{message.content}</p>
                                    <span className="message-meta">
                                        {message.time}
                                        {message.type === "sent" && (
                                            <span
                                                className={`delivery-tick ${tick.className}`}
                                                title={tick.title}
                                            >
                                                {tick.symbol}
                                            </span>
                                        )}
                                    </span>
                                </div>
                            );
                        })}
                        <div ref={messagesEndRef}></div>
                    </div>

                    {sendError && (
                        <div className="send-error" role="alert">
                            {sendError}
                        </div>
                    )}

                    {/* Message Input */}
                    <div className="message-input-container">
                        <button className="input-action">😊</button>
                        <button className="input-action">📎</button>
                        <input
                            type="text"
                            placeholder="Type a message..."
                            value={messageText}
                            maxLength={MAX_MESSAGE_LENGTH}
                            onChange={(event) => {
                                setMessageText(event.target.value);
                                setSendError("");
                            }}
                            onKeyDown={(event) => {
                                if (event.key === "Enter") handleSend();
                            }}
                        />
                        <button className="send-button" onClick={handleSend}>
                            ➤
                        </button>
                    </div>
                </>
            )}
        </div>
    );
}
export default ChatWindow;