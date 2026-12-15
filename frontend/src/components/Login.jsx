import { useState } from "react";
import "./Login.css"
import { loginRequest, errorMessage } from "../services/api";

function Login({ setIsLoggedIn, setShowRegister, onForgotPassword, notice }) {

    const [email, setEmail] = useState("");
    const [password, setPassword] = useState("");
    const [error, setError] = useState("");

    const handleSubmit = async (event) => {
        event.preventDefault();

        {/* it clears any previous erros if we have */}
        setError("");

        try {
            // saves the access AND refresh token
            await loginRequest(email.trim(), password);
            setIsLoggedIn(true);
        } catch (err) {
            setError(errorMessage(err, "Login failed"));
        }
    };

    return (
        <div className="login-page">

            <div className="login-container">

                <div className="login-heading">
                    <h1>Welcome back!</h1>
                    <p>Sign in to your account to continue</p>
                </div>

                {notice && (
                    <p className="login-success">
                        {notice}
                    </p>
                )}

                {error && (
                    <p className="login-error">
                        {error}
                    </p>
                )}

                <form
                    className="login-form"
                    onSubmit={handleSubmit}
                >

                    <div className="login-input-group">

                        <input
                            type="email"
                            placeholder="Email Address"
                            value={email}
                            onChange={(event) =>
                                setEmail(event.target.value)
                            }
                        />

                    </div>

                    <div className="login-input-group">

                        <input
                            type="password"
                            placeholder="Password"
                            value={password}
                            onChange={(event) =>
                                setPassword(event.target.value)
                            }
                        />

                    </div>

                    <div className="forgot-password">

                        <button type="button" onClick={onForgotPassword}>
                            Forgot password?
                        </button>

                    </div>

                    <button
                        type="submit"
                        className="login-button"
                    >
                        Sign In
                    </button>

                </form>

                <div className="login-register-link">

                    <span>
                        Don't have an account?{" "}
                    </span>

                    <button type="button"
                        onClick={() => setShowRegister(true)}
                    >
                        Sign Up
                    </button>

                </div>

            </div>

        </div>
    );
}

export default Login;