import "./ChatLayout.css";
import Sidebar from "./Sidebar";
import ChatWindow from "./ChatWindow";
import { useState, useEffect } from "react";

import { getChatRooms } from "../services/auth";

function ChatLayout({ handleLogout, handleThemeToggle }) {

    const [selectedChat, setSelectedChat] = useState(() => {
        return localStorage.getItem("selected_chat") || "";
    });
    const [rooms, setRooms] = useState([]);

    const loadRooms = async () => {
        try {
            const loadedRooms = await getChatRooms();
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
        } catch (error) {
            console.error("getChatRooms error:", error);
        }
    };
    
    useEffect(() => {
        loadRooms();
    }, []);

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
            <ChatWindow 
                selectedChat={selectedChat}
                rooms={rooms}
            />

        </main>

        </div>
    );
}

export default ChatLayout;