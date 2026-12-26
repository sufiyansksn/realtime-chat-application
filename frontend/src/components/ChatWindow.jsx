import "./ChatWindow.css";
import { useState, useEffect, useRef } from "react";
import { createWebSocket } from "../services/websocket";
import { getCurrentUser, getMessages } from "../services/auth";
import { createBackoff } from "../services/reconnect";
import { toUiMessage, mergeMessages, formatTime } from "../services/messages";


// Must match CHAT_MAX_MESSAGE_LENGTH on the server (backend/chat/consumer.py).
const MAX_MESSAGE_LENGTH = 4000;

// Keeps proxies and load balancers from closing a quiet connection.
const PING_EVERY_MS = 25000;


function ChatWindow({ selectedChat, rooms, roomsStatus, onMessageActivity, onBack }) {

    const selectedRoom = rooms.find((room) => String(room.id) === String(selectedChat));

    const roomId = selectedRoom?.id;

    const otherUser = selectedRoom?.other_user;

    const displayName = 
    `${otherUser?.first_name || ""} ${otherUser?.last_name || ""}`.trim()
    || otherUser?.username || "";

    const [messageText, setMessageText] = useState("");
    const [messages, setMessages] = useState([]);
    const [currentUser, setCurrentUser] = useState(null);

    // "connecting" | "connected" | "disconnected"
    const [connection, setConnection] = useState("connecting");
    // The banner is only for a connection we LOST, not for the first connect.
    const [wasConnected, setWasConnected] = useState(false);

    // "loading" | "ready" | "error"
    const [historyStatus, setHistoryStatus] = useState("loading");
    // Raising this number retries loading the user and the history.
    const [attempt, setAttempt] = useState(0);

    const [sendError, setSendError] = useState("");

    const messagesEndRef = useRef(null);
    const socketRef = useRef(null);

    // A delivery tick can arrive a few milliseconds before the message it is
    // about. Those ids wait here and are applied when the message shows up.
    const pendingDeliveredRef = useRef(new Set());

    // Always the latest callback, without re-running the socket effect.
    const onActivityRef = useRef(onMessageActivity);

    useEffect(() => {
        onActivityRef.current = onMessageActivity;
    }, [onMessageActivity]);


    // Who am I? (needed to tell sent messages from received ones)
    useEffect(() => {
        let cancelled = false;

        getCurrentUser()
            .then((user) => {
                if (!cancelled) setCurrentUser(user);
            })
            .catch((error) => {
                console.error("getCurrentUser ERROR:", error);
                if (!cancelled) setHistoryStatus("error");
            });

        return () => {
            cancelled = true;
        };
    }, [attempt]);


    // Loads the history. "peek" means the server does NOT mark anything read
    // here: that happens over the WebSocket, and only while the chat is on screen.
    useEffect(() => {
        // Wait for the current user, otherwise every message would be labelled
        // "received" and the first (wrong) answer could overwrite the right one.
        if (!roomId || !currentUser) {
            return;
        }

        let cancelled = false;

        pendingDeliveredRef.current = new Set();

        getMessages(roomId, { peek: true })
            .then((data) => {
                if (cancelled) return;

                setMessages(data.map((message) => toUiMessage(message, currentUser.id)));
                setHistoryStatus("ready");

                onActivityRef.current?.();
            })
            .catch((error) => {
                console.error("Failed to load message history:", error);

                if (!cancelled) setHistoryStatus("error");
            });

        return () => {
            cancelled = true;

            // Never show the previous chat while the next one loads.
            setMessages([]);
            setHistoryStatus("loading");
        };

    }, [roomId, currentUser, attempt]);


    // After the connection came back: fetch what we missed while it was down.
    // Kept in a ref so the socket below always calls the latest version.
    const refreshHistoryRef = useRef(null);

    useEffect(() => {
        refreshHistoryRef.current = async () => {
            if (!roomId || !currentUser) return;

            try {
                const data = await getMessages(roomId, { peek: true });

                setMessages((onScreen) =>
                    mergeMessages(onScreen, data.map((message) => toUiMessage(message, currentUser.id)))
                );

                onActivityRef.current?.();
            } catch (error) {
                console.error("Could not catch up on missed messages:", error);
            }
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


    // The live connection for this chat.
    useEffect(() => {
        if (!currentUser || !roomId) {
            return;
        }

        let shouldReconnect = true;
        let socket = null;
        let isConnecting = false;
        let hasOpenedBefore = false;
        let reconnectTimer = null;
        let pingTimer = null;

        // 1s, 2s, 4s ... 30s between attempts, instead of hammering the server.
        const backoff = createBackoff();

        const stopPing = () => {
            clearInterval(pingTimer);
            pingTimer = null;
        };

        const scheduleReconnect = () => {
            if (!shouldReconnect) return;

            clearTimeout(reconnectTimer);
            reconnectTimer = setTimeout(connectSocket, backoff.nextDelay());
        };

        const connectSocket = async () => {
            if (!shouldReconnect || isConnecting) return;

            isConnecting = true;
            setConnection("connecting");

            let created;
            try {
                // Renews the access token first if it is about to expire. If the
                // session is over this triggers the logout and we stop here.
                created = await createWebSocket(roomId);
            } catch (error) {
                console.error("Could not open chat socket:", error);
                isConnecting = false;
                setConnection("disconnected");

                // Network problem: try again. (A dead session logs out instead.)
                if (localStorage.getItem("access_token:")) scheduleReconnect();
                return;
            }

            isConnecting = false;

            // The user switched chats or logged out while we were waiting.
            if (!shouldReconnect) {
                created.close();
                return;
            }

            socket = created;
            socketRef.current = created;

            created.onopen = () => {
                backoff.reset();
                setConnection("connected");
                setWasConnected(true);

                sendMarkRead();

                // Second and later connections: fetch what we missed meanwhile.
                if (hasOpenedBefore) {
                    refreshHistoryRef.current?.();
                }
                hasOpenedBefore = true;

                stopPing();
                pingTimer = setInterval(() => {
                    if (created.readyState === WebSocket.OPEN) {
                        created.send(JSON.stringify({ type: "ping" }));
                    }
                }, PING_EVERY_MS);
            };

            created.onmessage = (event) => {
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

                // The server refused our message (too long, too fast, ...).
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
                        : mergeMessages(previousMessages, [formattedMessage])
                );

                // Acknowledge delivery, and mark read if this chat is on screen.
                if (!isSent) {
                    created.send(JSON.stringify({
                        type: "delivered",
                        message_id: data.id,
                    }));

                    sendMarkRead();
                }
            };

            created.onclose = () => {
                stopPing();
                setConnection("disconnected");
                scheduleReconnect();
            };

            created.onerror = () => {
                // The browser always follows an error with a close, which
                // handles the reconnect.
                setConnection("disconnected");
            };
        };

        // Try again right away instead of waiting out the pause, when the
        // network comes back or the user returns to this tab.
        const reconnectNow = () => {
            if (!shouldReconnect || isConnecting) return;

            const isAlive =
                socket &&
                (socket.readyState === WebSocket.OPEN ||
                    socket.readyState === WebSocket.CONNECTING);

            if (isAlive) return;

            clearTimeout(reconnectTimer);
            backoff.reset();
            connectSocket();
        };

        const onVisible = () => {
            if (document.visibilityState === "visible") {
                sendMarkRead(); // coming back to the tab counts as reading
                reconnectNow();
            }
        };

        connectSocket();

        window.addEventListener("online", reconnectNow);
        document.addEventListener("visibilitychange", onVisible);

        return () => {
            // Preventing reconnecting after switching chats or unmounting.
            shouldReconnect = false;

            clearTimeout(reconnectTimer);
            stopPing();

            window.removeEventListener("online", reconnectNow);
            document.removeEventListener("visibilitychange", onVisible);

            // Handlers are removed first so this intentional close can never
            // schedule a reconnect.
            if (socket) {
                socket.onopen = null;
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


    const isConnected = connection === "connected";

    const handleSend = () => {
        const text = messageText.trim();

        if (!text) {
            return;
        }

        if (text.length > MAX_MESSAGE_LENGTH) {
            setSendError(`Message is too long (maximum ${MAX_MESSAGE_LENGTH} characters).`);
            return;
        }

        setSendError("");

        //Checking the websocket exists and is connected.
        if (!socketRef.current || socketRef.current.readyState !== WebSocket.OPEN){
            setSendError("Not connected. Reconnecting, then try again.");
            return;
        }

        socketRef.current.send(JSON.stringify({
            type : "chat_message",
            content : text,
        }));

        //Clearing the input after sending.
        setMessageText("");
    };


    // One tick = sent, two = delivered, two blue = read.
    const tickFor = (message) => {
        if (message.read) return { symbol: "✓✓", className: "read", title: "Read" };
        if (message.delivered) return { symbol: "✓✓", className: "delivered", title: "Delivered" };
        return { symbol: "✓", className: "", title: "Sent" };
    };


    // ---- nothing selected ----
    if (!selectedRoom) {
        return (
            <div className="chat-window-content">
                <div className="empty-chat-state">
                    <div className="empty-chat-icon">💬</div>

                    {roomsStatus === "loading" && <h2>Loading your chats...</h2>}

                    {roomsStatus === "error" && (
                        <>
                            <h2>Could not load your chats</h2>
                            <p>Check your connection, then use Retry in the chat list.</p>
                        </>
                    )}

                    {roomsStatus !== "loading" && roomsStatus !== "error" && (
                        <>
                            <h2>Welcome to ChatSphere</h2>
                            <p>
                                Select a conversation from the sidebar to start chatting.
                            </p>
                            {rooms.length === 0 && (
                                <p>Search for people and send a chat request to get started.</p>
                            )}
                        </>
                    )}
                </div>
            </div>
        );
    }


    const showBanner =
        connection === "disconnected" || (connection === "connecting" && wasConnected);

    return (
        <div className="chat-window-content">

            {/* Header */}
            <header className="chat-header">
                <div className="chat-user">
                    <button
                        type="button"
                        className="chat-back-button"
                        onClick={onBack}
                        aria-label="Back to chats"
                    >
                        ←
                    </button>

                    <div className="chat-user-avatar">
                        {displayName.charAt(0).toUpperCase()}
                    </div>
                    <div>
                        <h3>{displayName}</h3>
                        <span>@{otherUser?.username}</span>
                    </div>
                </div>
            </header>

            {showBanner && (
                <div className="connection-banner" role="status">
                    {connection === "connecting"
                        ? "Reconnecting..."
                        : "Connection lost. Reconnecting..."}
                </div>
            )}

            {/* Messages */}
            <div className="message-list" role="log" aria-live="polite">

                {historyStatus === "loading" && messages.length === 0 && (
                    <div className="chat-state">Loading messages...</div>
                )}

                {historyStatus === "error" && (
                    <div className="chat-state chat-state-error" role="alert">
                        <span>Could not load the messages.</span>
                        <button type="button" onClick={() => setAttempt((n) => n + 1)}>
                            Retry
                        </button>
                    </div>
                )}

                {historyStatus === "ready" && messages.length === 0 && (
                    <div className="chat-state">
                        No messages yet. Say hello to {displayName || "them"}!
                    </div>
                )}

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
                <input
                    type="text"
                    placeholder={isConnected ? "Type a message..." : "Waiting for connection..."}
                    value={messageText}
                    maxLength={MAX_MESSAGE_LENGTH}
                    onChange={(event) => {
                        setMessageText(event.target.value);
                        setSendError("");
                    }}
                    onKeyDown={(event) => {
                        // Enter that only confirms an IME word (Japanese,
                        // Chinese, ...) must not send the message.
                        if (event.key === "Enter" && !event.nativeEvent?.isComposing) {
                            handleSend();
                        }
                    }}
                />
                <button
                    type="button"
                    className="send-button"
                    onClick={handleSend}
                    disabled={!isConnected || !messageText.trim()}
                    aria-label="Send message"
                >
                    ➤
                </button>
            </div>
        </div>
    );
}
export default ChatWindow;
