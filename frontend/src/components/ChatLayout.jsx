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
        } finally {
            isLoadingRef.current = false;
        }
    }, []);

    useEffect(() => {
        loadRooms();
    }, [loadRooms]);

    useEffect(() => {
        if (selectedChat) {
            localStorage.setItem("selected_chat", selectedChat);
        }
    }, [selectedChat]);

    return (
        <div className="chat-layout">

        {/* Left side */}
        <aside className="sidebar">
            <Sidebar 
                selectedChat = {selectedChat}
                setSelectedChat = {setSelectedChat}
                rooms = {rooms}
                loadRooms = {loadRooms}
                handleLogout = {handleLogout}
                handleThemeToggle = {handleThemeToggle}
            />
        </aside>

        {/* Right side */}
        <main className="chat-window">
            <ChatWindow selectedChat={selectedChat} rooms={rooms} onMessageActivity={loadRooms}/>

        </main>

        </div>
    );
}

export default ChatLayout;
