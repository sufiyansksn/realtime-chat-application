import "./ChatLayout.css";
import Sidebar from "./Sidebar";
import ChatWindow from "./ChatWindow";
import { useState, useEffect, useRef, useCallback } from "react";

import { getChatRooms } from "../services/auth";

function ChatLayout({ handleLogout, handleThemeToggle }) {

    const [selectedChat, setSelectedChat] = useState(() => {
        return localStorage.getItem("selected_chat") || "";
    });
    const [rooms, setRooms] = useState([]);

    // "loading" until the first answer, "error" if that first try failed.
    // A later refresh that fails keeps showing the chats we already have.
    const [roomsStatus, setRoomsStatus] = useState("loading");
    const hasLoadedRef = useRef(false);

    // On a phone only one pane fits: the chat list OR the open chat.
    // (On a wide screen both are always visible and this has no effect.)
    const [showChatOnMobile, setShowChatOnMobile] = useState(false);

    // loadRooms is called from many places at once: after a message, after a
    // push event, after history loads, after a reconnect. Instead of firing
    // one request per call, a call that arrives while a request is running just
    // asks for ONE more run when that request finishes.
    const isLoadingRef = useRef(false);
    const loadAgainRef = useRef(false);

    const loadRooms = useCallback(async () => {
        if (isLoadingRef.current) {
            loadAgainRef.current = true;
            return;
        }

        isLoadingRef.current = true;

        try {
            do {
                loadAgainRef.current = false;

                const loadedRooms = await getChatRooms();

                // Never put anything but a list into state: the screen
                // would crash on rooms.find(...).
                if (!Array.isArray(loadedRooms)) {
                    throw new Error("The server did not return a list of chats.");
                }

                setRooms(loadedRooms);
                hasLoadedRef.current = true;
                setRoomsStatus("ready");

                setSelectedChat((currentChat) => {
                    const savedChat =
                        currentChat || localStorage.getItem("selected_chat");

                    const matchingRoom = loadedRooms.find(
                        (room) => String(room.id) === String(savedChat)
                    );

                    const nextRoom = matchingRoom || loadedRooms[0] || null;

                    if (nextRoom) {
                        localStorage.setItem("selected_chat", String(nextRoom.id));
                        return nextRoom.id;
                    }

                    localStorage.removeItem("selected_chat");
                    return "";
                });
            } while (loadAgainRef.current);
        } catch (error) {
            console.error("getChatRooms error:", error);

            if (!hasLoadedRef.current) {
                setRoomsStatus("error");
            }
        } finally {
            isLoadingRef.current = false;
        }
    }, []);

    // "Retry" on the error screen.
    const retryRooms = () => {
        setRoomsStatus("loading");
        loadRooms();
    };

    // Choosing a chat also switches to the chat pane on a phone.
    const openChat = useCallback((roomId) => {
        setSelectedChat(roomId);
        setShowChatOnMobile(true);
    }, []);

    // First load. (Started one tick later, so the effect itself never sets
    // state while React is still rendering.)
    useEffect(() => {
        Promise.resolve().then(loadRooms);
    }, [loadRooms]);

    useEffect(() => {
        if (selectedChat) {
            localStorage.setItem("selected_chat", selectedChat);
        }
    }, [selectedChat]);

    return (
        <div className={`chat-layout ${showChatOnMobile ? "chat-open" : ""}`}>

        {/* Left side */}
        <aside className="sidebar">
            <Sidebar 
                selectedChat = {selectedChat}
                setSelectedChat = {openChat}
                rooms = {rooms}
                roomsStatus = {roomsStatus}
                loadRooms = {loadRooms}
                retryRooms = {retryRooms}
                handleLogout = {handleLogout}
                handleThemeToggle = {handleThemeToggle}
            />
        </aside>

        {/* Right side */}
        <main className="chat-window">
            <ChatWindow
                selectedChat={selectedChat}
                rooms={rooms}
                roomsStatus={roomsStatus}
                onMessageActivity={loadRooms}
                onBack={() => setShowChatOnMobile(false)}
            />

        </main>

        </div>
    );
}

export default ChatLayout;
