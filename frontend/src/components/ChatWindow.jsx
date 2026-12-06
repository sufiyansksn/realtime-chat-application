import "./ChatWindow.css";
import { useState, useEffect, useRef } from "react";
import { createWebSocket } from "../services/websocket";
import { getCurrentUser, getMessages } from "../services/auth";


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

    const connectionTimeRef = useRef(null);


    useEffect(() => {
        getCurrentUser()
            .then((user) => {
                setCurrentUser(user);
            })
            .catch((error) => {
                console.error("getCurrentUser ERROR:", error);
            });
    }, []);


    useEffect(() => {
        if (!roomId) {
            return;
        }

        getMessages(roomId)
            .then((data) => {

                const formattedMessages = data.map((message) => ({
                    id: message.id,
                    type: message.sender === currentUser?.id ? "sent" : "received",
                    content: message.content,
                    time: new Date(message.created_at).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit",}),
                    delivered: message.delivered ?? false,
                }));

                setMessages(formattedMessages);
            })
            .catch((error) => {
                console.error(
                    "Failed to load message history:",
                    error
                );
            });

    }, [roomId, currentUser]);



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
                console.log("WebSocket Connected!");
                setConnectionStatus("connected");
            };

            socket.onmessage = (event) => {
                const data = JSON.parse(event.data); //converting string into javascript object

                //handling the delivery status updatea
                 if (data.type === "delivery_update") {
                    setMessages((previousMessages) =>
                        previousMessages.map((message) =>
                            message.id === data.message_id
                                ? { ...message, delivered: true }
                                : message
                        )
                    );
                    return;
                }

                if (data.type !== "chat_message"){
                    return;
                }

                onMessageActivity?.();


                const formattedMessage = {
                    id: data.id,
                    type: data.sender === currentUser.id ? "sent" : "received",
                    content: data.content,
                    time: new Date(data.created_at).toLocaleTimeString([], {
                        hour: "2-digit",
                        minute: "2-digit",
                    }),
                    delivered: false,
                };

                setMessages((previousMessages) => [
                    ...previousMessages,
                    formattedMessage,
                ]);

                //Acknowledging delivvery when another user sends a message.
                if (data.sender !== currentUser.id) {
                    socket.send(JSON.stringify({
                        type: "delivered",
                        message_id: data.id,
                    }));
                    }

            };

                
            socket.onclose = () => {
                console.log("WebSocket Disconnected!");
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

        return () => {
            // Preventing reconnecting after switching chats or unmounting.
            shouldReconnect = false;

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


    const handleSend = () => {
        if (!messageText.trim()) {
            return;
        }

        //Checking the websocket exists and disconencted.
        if (!socketRef.current || socketRef.current.readyState !== WebSocket.OPEN){
            console.log("Websocket is not connected. Message not sent.");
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
                        {messages.map((message) => (
                            <div
                                key={message.id}
                                className={`message ${message.type}`}
                            >
                                <p>{message.content}</p>
                                <span className="message-meta">
                                    {message.time}
                                    {message.type === "sent" && (
                                        <span
                                            className={`delivery-tick ${
                                                message.delivered ? "delivered" : ""
                                            }`}
                                            title={
                                                message.delivered
                                                    ? "Delivered"
                                                    : "Sent"
                                            }
                                        >
                                            {message.delivered ? "✓✓" : "✓"}
                                        </span>
                                    )}
                                </span>
                            </div>
                        ))}
                        <div ref={messagesEndRef}></div>
                    </div>

                    {/* Message Input */}
                    <div className="message-input-container">
                        <button className="input-action">😊</button>
                        <button className="input-action">📎</button>
                        <input
                            type="text"
                            placeholder="Type a message..."
                            value={messageText}
                            onChange={(event) => setMessageText(event.target.value)}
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