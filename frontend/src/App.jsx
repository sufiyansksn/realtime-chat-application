import Register from "./components/Register";
import Login from "./components/Login";
import ForgotPassword from "./components/ForgotPassword";
import ChatLayout from "./components/ChatLayout";
import { useState, useEffect } from "react";
import { getCurrentUser } from "./services/auth";
import { getAccessToken, logoutRequest } from "./services/api";

function App() {

  const [isLoggedIn, setIsLoggedIn] = useState(false);
  // Only "checking" when there is a saved login to check.
  const [isLoading, setIsLoading] = useState(() => Boolean(getAccessToken()));
  const [isDarkMode, setIsDarkMode] = useState(false);

  const [showRegister, setShowRegister] = useState(false);
  const [showForgot, setShowForgot] = useState(false);
  const [notice, setNotice] = useState("");


  const handleThemeToggle = () => {
    setIsDarkMode((current) => !current);
  }

  useEffect(() => {
    if (isDarkMode){
      document.documentElement.setAttribute("data-theme", "dark");
    }else{
      document.documentElement.removeAttribute("data-theme");
    }
  }, [isDarkMode]);

  

  // Logging out unmounts <ChatLayout>, and the cleanup code in Sidebar and
  // ChatWindow closes every open WebSocket.
  const handleLogout = async () => {
    setIsLoggedIn(false);
    setShowRegister(false);
    await logoutRequest(); // clears tokens, then blacklists the refresh token
  }

  // services/api.js fires this when the session cannot be renewed any more
  // (refresh token expired, blacklisted, or the account was disabled).
  useEffect(() => {
    const onSessionEnded = () => {
      setIsLoggedIn(false);
      setShowRegister(false);
    };

    window.addEventListener("auth:logout", onSessionEnded);

    return () => window.removeEventListener("auth:logout", onSessionEnded);
  }, []);

  // On page load: is the saved login still valid? (renews it if needed)
  useEffect(() => {
    if (!getAccessToken()) {
        return;
    }

    getCurrentUser()
        .then(() => setIsLoggedIn(true))
        .catch(() => setIsLoggedIn(false))
        .finally(() => setIsLoading(false));
  }, []);


  if (isLoading){
    return <p>Checking Authentication....</p>
  }

  if (isLoggedIn){
    return <ChatLayout 
      handleLogout={handleLogout} 
      handleThemeToggle={handleThemeToggle}
    />
  }
  
  if (showForgot){
    return <ForgotPassword
      onBack={() => setShowForgot(false)}
      onSuccess={() => {
        setNotice("Password reset successfully. Please sign in.");
        setShowForgot(false);
      }}
    />
  }

  {/* This is Ternary operatopr. this is for remmebering heading for me. */}
  return showRegister ? (
    <Register setShowRegister={setShowRegister} />
  ) : (
    <Login
      setShowRegister={setShowRegister}
      setIsLoggedIn={setIsLoggedIn}
      onForgotPassword={() => {
        setNotice("");
        setShowForgot(true);
      }}
      notice={notice}
    />
  );
  
}

export default App;