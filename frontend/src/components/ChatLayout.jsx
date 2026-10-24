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

    const loadRooms = () => {
        getChatRooms()
            .then((loadedRooms) => {
                setRooms(loadedRooms);

                setSelectedChat((currentChat) => {
                    const savedChat = currentChat || localStorage.getItem("selected_chat");

                    const chatExists = loadedRooms.some(
                        (room) => String(room.id) === String(savedChat)
                    );

                    if (chatExists) {
                        return loadedRooms.find(
                            (room) => String(room.id) === String(savedChat)
                        ).id;
                    }

                    return loadedRooms.length > 0
                        ? loadedRooms[0].id
                        : "";
                });
            })
            .catch((error) => {
                console.error("getChatRooms error:", error);
            });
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