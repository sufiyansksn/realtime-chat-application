import "./Sidebar.css";
import { useState, useEffect, useRef, useCallback } from "react";
import { searchUsers } from "../services/users";
import { getChatRequests, acceptChatRequest, declineChatRequest, sendChatRequest } from "../services/requests";
import { createPresenceWebSocket } from "../services/websocket";
import { getCurrentUser } from "../services/auth";
import { createBackoff } from "../services/reconnect";

function Sidebar({
    selectedChat,
    setSelectedChat,
    rooms,
    handleLogout,
    handleThemeToggle,
    loadRooms,
    roomsStatus,
    retryRooms
}) {

    const [searchQuery, setSearchQuery] = useState("");
    const [searchResults, setSearchResults] = useState([]);
    // "idle" | "short" | "loading" | "done" | "error"
    const [searchStatus, setSearchStatus] = useState("idle");
    const [searchedFor, setSearchedFor] = useState("");

    // A short message at the top (instead of a blocking browser pop-up).
    const [notice, setNotice] = useState("");

    // What is being sent / accepted / declined right now, so a second click
    // cannot send the same thing twice.
    const [busy, setBusy] = useState([]);

    const [showRequests, setShowRequests] = useState(false);
    const [chatRequests, setChatRequests] = useState([]);

    const [onlineUsers, setOnlineUsers] = useState({});

    const [currentUser, setCurrentUser] = useState(null);

    useEffect(() => {
        getCurrentUser()
            .then((user) => setCurrentUser(user))
            .catch((error) => {
                console.error("Failed to load profile:", error);
            });
    }, []);

    const profileName =
        `${currentUser?.first_name || ""} ${currentUser?.last_name || ""}`.trim()
        || currentUser?.username
        || "User";


    // ---------------------------------------------------------------------
    // Live data. The server pushes a small event over the presence socket
    // whenever something changes, so nothing is polled every few seconds.
    // ---------------------------------------------------------------------
    const loadChatRequests = useCallback(async () => {
        try {
            const requests = await getChatRequests();

            if (Array.isArray(requests)) {
                setChatRequests(requests);
            }
        } catch (error) {
            console.error("Failed to load chat requests:", error);
        }
    }, []);

    // Always the latest values, so the long-lived socket below never works
    // with stale ones.
    const loadRoomsRef = useRef(loadRooms);
    const searchQueryRef = useRef(searchQuery);

    useEffect(() => {
        loadRoomsRef.current = loadRooms;
    }, [loadRooms]);

    useEffect(() => {
        searchQueryRef.current = searchQuery;
    }, [searchQuery]);

    // Re-runs the current search, so a result that said "Request Sent" turns
    // into "Chat" as soon as the other person accepts.
    const refreshSearch = useCallback(async () => {
        const query = searchQueryRef.current.trim();

        if (!query) return;

        try {
            const users = await searchUsers(query);

            if (searchQueryRef.current.trim() === query) {
                setSearchResults(users);
            }
        } catch (error) {
            console.error("User search refresh failed:", error);
        }
    }, []);

    // First load only. After this the server pushes "requests_changed".
    useEffect(() => {
        let isActive = true;

        getChatRequests()
            .then((requests) => {
                if (isActive && Array.isArray(requests)) {
                    setChatRequests(requests);
                }
            })
            .catch((error) => {
                console.error("Failed to load chat requests:", error);
            });

        return () => {
            isActive = false;
        };
    }, []);


    useEffect(() => {
        if (!notice) return;

        const timer = setTimeout(() => setNotice(""), 6000);

        return () => clearTimeout(timer);
    }, [notice]);

    const isBusy = (key) => busy.includes(key);

    // Runs `action` unless the same one is already running. The ref is updated
    // immediately, so even two clicks in the same instant (before React has
    // re-rendered the disabled button) start it only once.
    const inFlightRef = useRef(new Set());

    const runOnce = async (key, action) => {
        if (inFlightRef.current.has(key)) return;

        inFlightRef.current.add(key);
        setBusy((previous) => [...previous, key]);

        try {
            await action();
        } finally {
            inFlightRef.current.delete(key);
            setBusy((previous) => previous.filter((item) => item !== key));
        }
    };


    // Keep one presence WebSocket per logged-in Sidebar and send heartbeats.
    useEffect(() => {
        let shouldReconnect = true;
        let reconnectTimer = null;
        let heartbeatTimer = null;
        let refreshTimer = null;
        let socket = null;
        let hasConnectedBefore = false;
        let isConnecting = false;

        // 1s, 2s, 4s ... 30s between attempts, instead of hammering the server.
        const backoff = createBackoff();

        const scheduleReconnect = () => {
            if (!shouldReconnect || !localStorage.getItem("access_token:")) return;

            clearTimeout(reconnectTimer);
            reconnectTimer = setTimeout(connectPresenceSocket, backoff.nextDelay());
        };

        // Several events can arrive together (a message, a read, a new order).
        // One refresh after a short pause is enough.
        const scheduleRoomsRefresh = () => {
            clearTimeout(refreshTimer);
            refreshTimer = setTimeout(() => loadRoomsRef.current?.(), 150);
        };

        const clearHeartbeat = () => {
            if (heartbeatTimer) {
                clearInterval(heartbeatTimer);
                heartbeatTimer = null;
            }
        };

        const connectPresenceSocket = async () => {
            if (!shouldReconnect || isConnecting) return;

            isConnecting = true;

            let currentSocket;
            try {
                // Renews the access token first if it is about to expire. If the
                // session is over this triggers the logout and we stop here.
                currentSocket = await createPresenceWebSocket();
            } catch (error) {
                console.error("Could not create presence WebSocket:", error);
                isConnecting = false;

                // Network problem: try again. (A dead session logs out instead.)
                scheduleReconnect();
                return;
            }

            isConnecting = false;

            // Logged out or switched page while we were waiting for the token.
            if (!shouldReconnect) {
                currentSocket.close();
                return;
            }

            socket = currentSocket;

            currentSocket.onopen = () => {
                if (!shouldReconnect) {
                    currentSocket.close();
                    return;
                }

                backoff.reset();

                // Events are not replayed. After a reconnect, anything that
                // happened while we were offline is fetched again from the
                // server (the first connection already loaded everything).
                if (hasConnectedBefore) {
                    loadChatRequests();
                    scheduleRoomsRefresh();
                    refreshSearch();
                }

                hasConnectedBefore = true;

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

                switch (data?.type) {
                    case "chat_notification": // a message arrived, in ANY chat
                        scheduleRoomsRefresh();
                        return;

                    case "rooms_changed": // chat list, order or unread counts changed
                        scheduleRoomsRefresh();
                        refreshSearch();
                        return;

                    case "requests_changed": // incoming chat requests changed
                        loadChatRequests();
                        refreshSearch();
                        return;

                    default:
                        break;
                }

                if (data?.user_id == null ||
                    !["online", "offline"].includes(data.status)) {
                    return;
                }

                setOnlineUsers((previousUsers) => ({
                    ...previousUsers,
                    [data.user_id]: data.status,
                }));
            };

            // (The browser always follows an error with a close, which
            // handles the reconnect.)
            currentSocket.onclose = () => {
                clearHeartbeat();
                scheduleReconnect();
            };
        };

        // Try again right away, instead of waiting out the pause, when the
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
            connectPresenceSocket();
        };

        const onVisible = () => {
            if (document.visibilityState === "visible") reconnectNow();
        };

        connectPresenceSocket();

        window.addEventListener("online", reconnectNow);
        document.addEventListener("visibilitychange", onVisible);

        return () => {
            shouldReconnect = false;
            clearTimeout(reconnectTimer);
            clearTimeout(refreshTimer);
            clearHeartbeat();

            window.removeEventListener("online", reconnectNow);
            document.removeEventListener("visibilitychange", onVisible);

            if (socket) {
                // Remove handlers so this intentional close cannot schedule a reconnect.
                socket.onclose = null;
                socket.onerror = null;
                socket.onmessage = null;
                socket.onopen = null;
                socket.close();
            }
        };
    }, [loadChatRequests, refreshSearch]);


    
    const handleSearch = async () => {
        const query = searchQuery.trim();

        if (!query) {
            setSearchResults([]);
            setSearchStatus("idle");
            return;
        }

        // The server needs at least 2 characters (so nobody can list all users).
        if (query.length < 2) {
            setSearchResults([]);
            setSearchStatus("short");
            return;
        }

        setSearchStatus("loading");
        setSearchedFor(query);

        try {
            const users = await searchUsers(query);

            // Ignore the answer if the search box changed while we waited.
            if (searchQueryRef.current.trim() !== query) {
                return;
            }

            setSearchResults(users);
            setSearchStatus("done");
        } catch (error) {
            console.error("User search failed:", error);

            if (searchQueryRef.current.trim() === query) {
                setSearchResults([]);
                setSearchStatus("error");
            }
        }
    };


    const handleSendRequest = (receiverId) =>
        runOnce(`send-${receiverId}`, async () => {
            try {
                await sendChatRequest(receiverId);

                await refreshSearch();
            } catch (error) {
                setNotice(
                    error.response?.data?.details ||
                    error.response?.data?.detail ||
                    "Failed to send the chat request."
                );
            }
        });


    const handleRequests = () => {
        setShowRequests((previous) => !previous);
    };

    
    const handleAccept = (requestId) =>
        runOnce(`request-${requestId}`, async () => {
            try {
                await acceptChatRequest(requestId);

                setChatRequests((previous) =>
                    previous.filter((request) => request.id !== requestId)
                );

                await loadRooms();
            } catch (error) {
                console.error("Failed to accept the request:", error);

                setNotice(
                    error.response?.data?.detail ||
                    "Failed to accept the chat request."
                );

                // It may already have been handled (another tab): show the truth.
                loadChatRequests();
            }
        });

    const handleDecline = (requestId) =>
        runOnce(`request-${requestId}`, async () => {
            try {
                await declineChatRequest(requestId);

                setChatRequests((previous) =>
                    previous.filter((request) => request.id !== requestId)
                );
            } catch (error) {
                console.error("Failed to decline the request:", error);

                setNotice(
                    error.response?.data?.detail ||
                    "Failed to decline the chat request."
                );

                loadChatRequests();
            }
        });


    return (
        <div className="sidebar-content">

            {/* Profile */}
            <div className="profile">

                <div className="profile-avatar">
                    {profileName.charAt(0).toUpperCase()}
                </div>

                <div className="profile-info">
                    <h3>{profileName}</h3>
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
                        placeholder="Search people, press Enter"
                        value={searchQuery}
                        onChange={(event) => {
                            const value = event.target.value;
                            setSearchQuery(value);

                            if (!value.trim()) {
                                setSearchResults([]);
                                setSearchStatus("idle");
                            }
                        }}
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


            {notice && (
                <div className="sidebar-note sidebar-note-error" role="alert">
                    <span>{notice}</span>
                    <button type="button" onClick={() => setNotice("")} aria-label="Dismiss">
                        ×
                    </button>
                </div>
            )}

            {/* Search feedback */}
            {searchStatus === "loading" && (
                <div className="sidebar-note" role="status">Searching...</div>
            )}
            {searchStatus === "short" && (
                <div className="sidebar-note">Type at least 2 characters.</div>
            )}
            {searchStatus === "error" && (
                <div className="sidebar-note sidebar-note-error" role="alert">
                    Search failed. Please try again.
                </div>
            )}
            {searchStatus === "done" && searchResults.length === 0 && (
                <div className="sidebar-note">No people found for "{searchedFor}".</div>
            )}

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
                                <h4>{user.username}</h4>
                            </div>                     
                                                        
                            <button
                                type="button"
                                disabled={
                                    user.relationship_status === "PENDING_SENT" ||
                                    user.relationship_status === "PENDING_RECEIVED" ||
                                    isBusy(`send-${user.id}`)
                                }
                                onClick={() => {
                                    if (user.relationship_status === "ACCEPTED") {
                                        const existingRoom = rooms.find(
                                            (room) =>
                                                String(room.other_user?.id) === String(user.id)
                                        );

                                        if (existingRoom) {
                                            setSelectedChat(existingRoom.id);
                                        } else {
                                            loadRooms();
                                        }
                                    } else if (user.relationship_status === "NONE") {
                                        handleSendRequest(user.id);
                                    }
                                }}
                            >
                                {user.relationship_status === "ACCEPTED"
                                    ? "Chat"
                                    : user.relationship_status === "PENDING_SENT"
                                    ? "Request Sent"
                                    : user.relationship_status === "PENDING_RECEIVED"
                                    ? "Request Received"
                                    : "Send Request"}
                            </button>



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
                                            disabled={isBusy(`request-${request.id}`)}
                                            onClick={() => handleAccept(request.id)}
                                        >
                                            Accept
                                        </button>

                                        <button className="decline-button"
                                            disabled={isBusy(`request-${request.id}`)}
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

                {roomsStatus === "loading" && rooms.length === 0 && (
                    <div className="sidebar-note" role="status">Loading chats...</div>
                )}

                {roomsStatus === "error" && rooms.length === 0 && (
                    <div className="sidebar-note sidebar-note-error" role="alert">
                        <span>Could not load your chats.</span>
                        <button type="button" onClick={retryRooms}>Retry</button>
                    </div>
                )}

                {roomsStatus === "ready" && rooms.length === 0 && (
                    <div className="sidebar-note">
                        No chats yet. Search for someone above and send a request.
                    </div>
                )}

                {rooms.map((room) => {

                    const other = room.other_user;

                    const displayName =
                        `${other?.first_name || ""} ${other?.last_name || ""}`.trim()
                        || other?.username
                        || "Unknown";

                    // selectedChat comes from localStorage as a string, room.id
                    // is a number, so compare them as text.
                    const isSelected = String(selectedChat) === String(room.id);

                    // The open chat is being read right now, so no badge for it.
                    const unread = isSelected ? 0 : (room.unread_count || 0);

                    const isOnline = onlineUsers[other?.id] === "online";

                    return (
                        <div
                            key={room.id}
                            className={`chat-item ${isSelected ? "active-chat": "" } ${unread > 0 ? "has-unread" : ""}`}
                            onClick={() => setSelectedChat(room.id)}
                        >

                            <div className="chat-avatar">
                                {displayName.charAt(0).toUpperCase()}
                            </div>

                            <div className="chat-info">

                                <h4>{displayName}</h4>

                                <p className="chat-last-message">
                                    {room.last_message
                                        ? `${room.last_message_is_mine ? "You: " : ""}${room.last_message}`
                                        : `@${other?.username || ""}`}
                                </p>

                                <span className={`presence-status ${
                                    isOnline ? "online":"offline"
                                }`}>
                                    {isOnline ? "online":"offline"}

                                </span>

                            </div>

                            {unread > 0 && (
                                <span
                                    className="unread-badge"
                                    aria-label={`${unread} unread messages`}
                                >
                                    {unread > 99 ? "99+" : unread}
                                </span>
                            )}

                        </div>
                    );
                })}

            </div>
        </div>
    );
}



export default Sidebar;