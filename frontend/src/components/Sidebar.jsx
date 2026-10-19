import "./Sidebar.css";
import { useState, useEffect } from "react";
import { searchUsers } from "../services/users";
import { getChatRequests, acceptChatRequest, declineChatRequest } from "../services/requests";
import { createPresenceWebSocket } from "../services/websocket";

function Sidebar({
    selectedChat,
    setSelectedChat,
    rooms,
    handleLogout,
    handleThemeToggle,
    loadRooms
}) {

    const [searchQuery, setSearchQuery] = useState("");
    const [searchResults, setSearchResults] = useState([]);

    const [showRequests, setShowRequests] = useState(false);
    const [chatRequests, setChatRequests] = useState([]);

    const [onlineUsers, setOnlineUsers] = useState({});


    useEffect(() => {
        const loadChatRequests = async () => {
            try {
                const requests = await getChatRequests();
                setChatRequests(requests);
            } catch (error) {
                console.error("Failed to load chat requests:", error);
            }
        };

        loadChatRequests();
    }, []);



    // Keep one presence WebSocket per logged-in Sidebar and send heartbeats.
    useEffect(() => {
        let shouldReconnect = true;
        let reconnectTimer = null;
        let heartbeatTimer = null;
        let socket = null;

        const clearHeartbeat = () => {
            if (heartbeatTimer) {
                clearInterval(heartbeatTimer);
                heartbeatTimer = null;
            }
        };

        const connectPresenceSocket = () => {
            if (!shouldReconnect) return;

            const token = localStorage.getItem("access_token:");
            if (!token) return;

            let currentSocket;
            try {
                currentSocket = createPresenceWebSocket();
            } catch (error) {
                console.error("Could not create presence WebSocket:", error);
                return;
            }

            socket = currentSocket;

            currentSocket.onopen = () => {
                if (!shouldReconnect) {
                    currentSocket.close();
                    return;
                }

                console.log("Presence WebSocket connected");

                clearHeartbeat();
                heartbeatTimer = setInterval(() => {
                    if (currentSocket.readyState === WebSocket.OPEN) {
                        currentSocket.send(JSON.stringify({ type: "heartbeat" }));
                    }
                }, 20000);
            };

            currentSocket.onmessage = (event) => {
                let data;
                try {
                    data = JSON.parse(event.data);
                } catch (error) {
                    console.error("Invalid presence message:", error);
                    return;
                }

                if (data?.user_id == null ||
                    !["online", "offline"].includes(data.status)) {
                    return;
                }

                console.log("Presence update:", data);
                setOnlineUsers((previousUsers) => ({
                    ...previousUsers,
                    [data.user_id]: data.status,
                }));
            };

            currentSocket.onerror = (error) => {
                console.error("Presence WebSocket error:", error);
            };

            currentSocket.onclose = (event) => {
                clearHeartbeat();
                console.log("Presence WebSocket closed:", event.code, event.reason);

                if (shouldReconnect && localStorage.getItem("access_token:")) {
                    reconnectTimer = setTimeout(connectPresenceSocket, 2000);
                }
            };
        };

        connectPresenceSocket();

        return () => {
            shouldReconnect = false;
            clearTimeout(reconnectTimer);
            clearHeartbeat();

            if (socket) {
                // Remove handlers so this intentional close cannot schedule a reconnect.
                socket.onclose = null;
                socket.onerror = null;
                socket.onmessage = null;
                socket.onopen = null;
                socket.close();
            }
        };
    }, []);




    const handleSearch = async () => {
        if (!searchQuery.trim()) {
            setSearchResults([]);
            return;
        }

        try {
            const users = await searchUsers(searchQuery);

            console.log("search results:", users);

            setSearchResults(users);
        } catch (error) {
            console.error("User search failed:", error);
            setSearchResults([]);
        }
    };

    const handleRequests = () => {
        setShowRequests((previous) => !previous);
    };

    const handleAccept = async (requestId) => {
        try{
            const response = await acceptChatRequest(requestId);
            console.log("Chat request accepted:", response);

            setChatRequests((previousRequests) =>
                previousRequests.filter((request) => request.id !== requestId
                )
            );

            loadRooms();
        }catch(error){
            console.log("Failed to accept the request:", error);
        }
    };


    const handleDecline = async (requestId) => {
        try{
            const response = await declineChatRequest(requestId);
            console.log("Chat request declined:", response)

            setChatRequests((previousRequests) => 
                previousRequests.filter((request) => request.id != requestId)
            );
        
        }catch(error) {
            console.log("Failed to decline the request:", error)
        }
    }


    return (
        <div className="sidebar-content">

            {/* Profile */}
            <div className="profile">

                <div className="profile-avatar">
                    S
                </div>

                <div className="profile-info">
                    <h3>Sufiyan</h3>
                    <span>Online</span>
                </div>

                <button
                    className="settings-button"
                    onClick={handleThemeToggle}
                >
                    ⛭
                </button>

                <button onClick={handleLogout}>
                    Logout
                </button>

            </div>


            {/* Search + Requests */}
            <div className="search-actions">

                {/* Search */}
                <div className="search-box">

                    <span>🔎</span>

                    <input
                        type="text"
                        placeholder="Search chats..."
                        value={searchQuery}
                        onChange={(event) =>
                            setSearchQuery(event.target.value)
                        }
                        onKeyDown={(event) => {
                            if (event.key === "Enter") {
                                handleSearch();
                            }
                        }}
                    />

                </div>


                {/* Requests */}
                <button
                    className="requests-icon-button"
                    onClick={handleRequests}
                >

                    <span className="requests-icon">
                        👥
                    </span>

                    {chatRequests.length > 0 && (
                        <span className="requests-badge">
                            {chatRequests.length}
                        </span>
                    )}

                </button>

            </div>


            {/* Search Results */}
            {searchResults.length > 0 && (
                <div className="search-results">

                    {searchResults.map((user) => (

                        <div
                            className="search-result-item"
                            key={user.id}
                        >

                            <div className="chat-avatar">
                                {user.username
                                    .charAt(0)
                                    .toUpperCase()}
                            </div>

                            <div className="chat-info">

                                <h4>
                                    {user.username}
                                </h4>

                            </div>

                        </div>

                    ))}

                </div>
            )}


            {/* Requests Panel */}
            {showRequests && (
                <div className="requests-panel">

                    <div className="requests-panel-header">

                        <h3>
                            Chat Requests
                        </h3>

                        <button
                            className="close-requests-button"
                            onClick={() =>
                                setShowRequests(false)
                            }
                        >
                            ×
                        </button>

                    </div>


                    {chatRequests.length === 0 ? (

                        <p className="no-requests">
                            No pending requests
                        </p>

                    ) : (

                        chatRequests.map((request) => (

                            <div
                                className="request-item"
                                key={request.id}
                            >

                                <div className="chat-avatar">
                                    {request.sender.username
                                        .charAt(0)
                                        .toUpperCase()}
                                </div>

                                <div className="request-info">

                                    <h4>
                                        {request.sender.username}
                                    </h4>

                                    <p>
                                        Wants to chat with you
                                    </p>

                                    <div className="request-actions">

                                        <button className="accept-button"
                                            onClick={() => handleAccept(request.id)}
                                        >
                                            Accept
                                        </button>

                                        <button className="decline-button"
                                            onClick={() => handleDecline(request.id)}
                                        >
                                            Decline
                                        </button>

                                    </div>

                                </div>

                            </div>

                        ))

                    )}

                </div>
            )}

            {/* Chats List */}
            <div className="chat-list">

                {rooms.map((room) => {

                    const displayName =
                        `${room.other_user.first_name} ${room.other_user.last_name}`.trim()
                        || room.other_user.username;

                    return (
                        <div
                            key={room.id}
                            className={`chat-item ${selectedChat === room.id ? "active-chat": "" }`}
                            onClick={() => setSelectedChat(room.id)}
                        >

                            <div className="chat-avatar">
                                {displayName.charAt(0).toUpperCase()}
                            </div>

                            <div className="chat-info">

                                <h4>{displayName}</h4>
                                <p>@{room.other_user.username}</p>

                                <span className={`presence-status ${
                                    onlineUsers[room.other_user.id] === "online"? "online":"offline"
                                }`}>
                                    {onlineUsers[room.other_user.id] === "online"?"online":"offline"}

                                </span>

                            </div>

                        </div>
                    );
                })}

            </div>
        </div>
    );
}



export default Sidebar;